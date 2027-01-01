package top.focess.veto.agent.intercept;

import com.fasterxml.jackson.annotation.JsonInclude;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.atomic.AtomicLong;
import org.jspecify.annotations.NonNull;
import org.springframework.stereotype.Component;
import top.focess.veto.agent.AgentService;
import top.focess.veto.agent.screening.Screening;
import top.focess.veto.agent.screening.ScreeningMode;
import top.focess.veto.agent.screening.ScreeningOutcome;
import top.focess.veto.agent.tool.AgentToolDefinition;
import top.focess.veto.agent.tool.ToolDefinition;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.screening.Relevance;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.agent.tool.ToolPreparation;
import top.focess.veto.api.event.BeforeToolEvent;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.bus.SessionActions;
import top.focess.veto.i18n.Msg;

/**
 * The single human-in-the-loop registry. It owns four responsibilities:
 *
 * <ol>
 *   <li>{@link #decide} — resolve the {@link GatewayResult} (via the {@link ScreeningMode} matrix)
 *       + permission grants into an {@link ApprovalDecision}. NotScreened → AutoApprove; {@link
 *       ScreeningOutcome#APPROVE} → AutoApprove; {@link ScreeningOutcome#REFUSED} → {@link
 *       ApprovalDecision.Refused} (CRITICAL only, grant-immune); {@link ScreeningOutcome#ASK} →
 *       AutoApprove on a matching grant, else a {@link ApprovalDecision.Prompt} carrying the
 *       tool-declared option set.
 *   <li>{@link #register} / {@link #await} — park the agent's virtual thread on a {@link
 *       CompletableFuture} keyed by {@code (agentId, callId)} (the Loom yield).
 *   <li>{@link #resolve} — complete the future with the user's {@link InterceptResolution}; on
 *       {@code _LIKE_THIS} options, cache a {@link PermissionGrant} (read / write / command) with
 *       the appropriate match key.
 *   <li>Tool-declared option sets — {@link #scenarioFor} maps tool family + danger to a {@link
 *       VetoScenario}; {@link #optionsFor} returns that scenario's option list.
 * </ol>
 *
 * <p>HITL owns authorization independently from observation interceptors. A workflow hook may
 * require explicit approval or reject a call, but cannot relax the host's screening decision.
 * {@code agentId} is passed explicitly so grants are scoped per-agent.
 */
@Component
public class HitlRegistry {
    private final @NonNull SessionActions invalidations;
    private final HitlHistory durableHistory;

    /**
     * Creates the registry with invalidation delivery and optional durable approval history.
     * Isolated ephemeral executions omit history so their grants remain private to the child.
     *
     * @param history durable decisions and grants, or null for an isolated ephemeral execution
     * @param invalidations session resource notifications
     */
    public HitlRegistry(HitlHistory history, @NonNull SessionActions invalidations) {
        this.durableHistory = history;
        this.invalidations = invalidations;
    }

    /**
     * The runtime-tunable screening matrix ({@link ScreeningMode#cell}). Defaults to {@link
     * ScreeningMode#STRICT}; {@link AgentService} sets it from {@code
     * veto.security.screening-mode}.
     */
    private volatile @NonNull ScreeningMode screeningMode = ScreeningMode.STRICT;

    /**
     * Per-agent workspaces (needed to canonicalize path args for grant matching). Registered by
     * {@link AgentService} under the agent's {@code persona.id()} when the agent is created, so
     * each session's grants match against its own workspace - not a process-global one. Cleared by
     * {@link #clear}.
     */
    private final @NonNull ConcurrentHashMap<@NonNull String, @NonNull Workspace> workspaces =
            new ConcurrentHashMap<>();

    /**
     * The fallback workspace for agents without a registered entry (e.g. a legacy call path that
     * did not flow through {@code AgentService.createAgent}. Set by {@link AgentService} from the
     * process-wide {@code veto.workspace.path-mode} + the JVM working dir.
     */
    private volatile Workspace defaultWorkspace;

    private final @NonNull AtomicLong sequences = new AtomicLong();

    /** Pending approvals are scoped to the requesting agent. */
    private final @NonNull ConcurrentHashMap<@NonNull ApprovalKey, @NonNull PendingToolApproval>
            pending = new ConcurrentHashMap<>();

    private final @NonNull ConcurrentHashMap<@NonNull String, @NonNull UUID> sessions =
            new ConcurrentHashMap<>();

    /**
     * Binds the agent to its session and, on a session change, restores that session's durable
     * grants as the agent's live grant set.
     */
    public void setSession(@NonNull String agentId, @NonNull UUID sessionId) {
        UUID previous = sessions.put(agentId, sessionId);
        HitlHistory history = durableHistory;
        if (history != null && !sessionId.equals(previous)) {
            Set<PermissionGrant> restored = ConcurrentHashMap.newKeySet();
            restored.addAll(history.grants(sessionId, agentId));
            grants.put(agentId, restored);
            grantLog.put(agentId, new CopyOnWriteArrayList<>(restored));
        }
    }

    /** The agent's durable decision history; empty for isolated ephemeral executions. */
    public @NonNull List<HitlHistory.Decision> decisions(@NonNull String agent) {
        HitlHistory history = durableHistory;
        return history == null ? List.of() : history.decisions(agent);
    }

    /** Records an automatic approval of an internal (agent-capability) tool call. */
    public void recordInternalApproval(@NonNull String agent, @NonNull ToolCall call) {
        record(agent, call.callId(), "AUTO", "APPROVE", "AGENT_TOOL_CAPABILITY", null);
    }

    private void record(
            @NonNull String agent,
            @NonNull String call,
            @NonNull String event,
            @NonNull String decision,
            @NonNull String source,
            PermissionGrant grant) {
        HitlHistory history = durableHistory;
        if (history == null) return; // Isolated ephemeral executions keep approvals private.
        UUID session = sessions.get(agent);
        if (session == null) throw new IllegalStateException("Approval session is unavailable");
        history.append(session, agent, call, event, decision, source, grant);
    }

    /** Approval routing uses the live binding without acquiring the agent lifecycle monitor. */
    public boolean belongsToSession(@NonNull String agentId, @NonNull UUID sessionId) {
        return sessionId.equals(sessions.get(agentId));
    }

    /** Runtime members of the already-authorized primary agent's session. */
    public @NonNull List<@NonNull String> sessionAgents(@NonNull String primaryAgentId) {
        UUID sessionId = sessions.get(primaryAgentId);
        if (sessionId == null) return List.of(primaryAgentId);
        List<@NonNull String> members = new ArrayList<>();
        sessions.forEach(
                (id, session) -> {
                    if (sessionId.equals(session)) members.add(id);
                });
        return List.copyOf(members);
    }

    /** Permission grants per agent (session-scoped; cleared on terminate). */
    private final @NonNull
            ConcurrentHashMap<@NonNull String, @NonNull Set<@NonNull PermissionGrant>>
            grants = new ConcurrentHashMap<>();

    /** Audit log of every grant created (read grants, write grants, command grants) per agent. */
    private final @NonNull
            ConcurrentHashMap<@NonNull String, @NonNull List<@NonNull PermissionGrant>>
            grantLog = new ConcurrentHashMap<>();

    /**
     * Per-agent message locale for user-facing refusal reasons (decide runs on the agent's virtual
     * thread, off the request thread). Stamped by {@code AgentRunner.setLocale}; English default.
     * Cleared by {@link #clear}.
     */
    private final @NonNull ConcurrentHashMap<@NonNull String, @NonNull Locale> locales =
            new ConcurrentHashMap<>();

    // ── Decide ──────────────────────────────────────────────────────────────

    /**
     * Decides an outcome from the {@link GatewayResult}, applying the {@link ScreeningMode} matrix
     * + permission grants for the given agent. NotScreened (agent tools) → AutoApprove; a {@link
     * GatewayResult.DriftResult} → a {@code WRITE_DRIFT} Prompt; a {@link GatewayResult.Screened}
     * result is resolved via {@code screeningMode.cell(relevance, danger)} — APPROVE → AutoApprove,
     * REFUSED → {@link ApprovalDecision.Refused} (CRITICAL only, no approval path), ASK →
     * AutoApprove on a matching grant, else {@link ApprovalDecision.Prompt} with the tool-declared
     * option set.
     */
    public @NonNull ApprovalDecision decide(
            @NonNull String agentId,
            @NonNull ToolCall call,
            ToolDefinition def,
            @NonNull GatewayResult result) {
        return decide(agentId, call, def, result, BeforeToolEvent.Decision.CONTINUE);
    }

    /**
     * Hook requirements can only tighten host policy; explicit approval is required even when a
     * saved grant exists.
     */
    public @NonNull ApprovalDecision decide(
            @NonNull String agentId,
            @NonNull ToolCall call,
            ToolDefinition def,
            @NonNull GatewayResult result,
            BeforeToolEvent.@NonNull Decision requirement) {
        if (requirement == BeforeToolEvent.Decision.REJECT)
            return new ApprovalDecision.Refused("Blocked by workflow hook");
        boolean approval =
                requirement == BeforeToolEvent.Decision.REQUIRE_APPROVAL
                        || result.executionPermit().credential() != null;
        if (result instanceof GatewayResult.NotScreened) {
            if (approval) return hookApproval(null, null);
            record(agentId, call.callId(), "AUTO", "APPROVE", "NOT_SCREENED", null);
            return ApprovalDecision.AUTO_APPROVE;
        }
        if (result instanceof GatewayResult.DriftResult) {
            return new ApprovalDecision.Prompt(VetoScenario.WRITE_DRIFT, DRIFT_OPTIONS, null, null);
        }
        GatewayResult.Screened s = (GatewayResult.Screened) result;
        Screening screening = s.screening();
        ScreeningOutcome outcome = screeningMode.cell(screening.relevance(), screening.danger());
        var prepared = result.executionPermit().preparation();
        if (prepared != null
                && prepared.intent() instanceof ToolPreparation.CredentialIntent effect) {
            if (outcome == ScreeningOutcome.REFUSED || screening.danger() == Danger.CRITICAL)
                return new ApprovalDecision.Refused("Credential operation blocked by policy");
            if (effect instanceof ToolPreparation.CredentialRead)
                return hookApproval(screening.danger(), screening.relevance());
            return new ApprovalDecision.Prompt(
                    VetoScenario.CREDENTIAL_IMPORT,
                    IMPORT_OPTIONS,
                    screening.danger(),
                    screening.relevance());
        }
        return switch (outcome) {
            case APPROVE -> {
                if (approval) yield hookApproval(screening.danger(), screening.relevance());
                record(agentId, call.callId(), "AUTO", "APPROVE", "SCREENING_POLICY", null);
                yield ApprovalDecision.AUTO_APPROVE;
            }
            case REFUSED ->
                    new ApprovalDecision.Refused(
                            Msg.get(
                                    localeFor(agentId),
                                    "error.hitl.refusedCritical",
                                    call.toolName(),
                                    !call.args().isEmpty() ? " " + call.args() : ""));
            case ASK -> {
                if (approval) yield hookApproval(screening.danger(), screening.relevance());
                VetoScenario scenario = scenarioFor(def, screening.danger());
                if (grantCovers(agentId, call, def, screening)) {
                    yield ApprovalDecision.AUTO_APPROVE;
                }
                yield new ApprovalDecision.Prompt(
                        scenario, optionsFor(scenario), screening.danger(), screening.relevance());
            }
        };
    }

    private static ApprovalDecision.@NonNull Prompt hookApproval(
            Danger danger, Relevance relevance) {
        return new ApprovalDecision.Prompt(
                VetoScenario.GENERIC,
                List.of(VetoOption.ACCEPT_GENERIC, VetoOption.GENERIC_DECLINE),
                danger,
                relevance);
    }

    /** Sets the screening matrix (called by {@link AgentService}). */
    public void setScreeningMode(@NonNull ScreeningMode screeningMode) {
        this.screeningMode = screeningMode;
    }

    /** Stamps the agent's message locale (called by {@code AgentRunner.setLocale}). */
    public void setLocale(@NonNull String agentId, @NonNull Locale locale) {
        locales.put(agentId, locale);
    }

    /** The agent's message locale, defaulting to English when none was stamped. */
    private @NonNull Locale localeFor(@NonNull String agentId) {
        return locales.getOrDefault(agentId, Locale.ENGLISH);
    }

    /**
     * Registers the workspace for an agent (called by {@link AgentService} under the agent's {@code
     * persona.id()} when the agent is created).
     */
    public void setWorkspace(@NonNull String agentId, @NonNull Workspace workspace) {
        workspaces.put(agentId, workspace);
    }

    /**
     * Sets the fallback workspace for agents without a registered entry (called by {@link
     * AgentService}).
     */
    public void setDefaultWorkspace(@NonNull Workspace workspace) {
        this.defaultWorkspace = workspace;
    }

    /**
     * The workspace registered for the agent, or the fallback default if none. Never null in
     * production ({@link AgentService} sets the default at startup); tests must set it via {@link
     * #setWorkspace(String, Workspace)} or {@link #setDefaultWorkspace}.
     */
    public @NonNull Workspace workspace(@NonNull String agentId) {
        Workspace ws = workspaces.get(agentId);
        if (ws != null) {
            return ws;
        }
        Workspace fallback = defaultWorkspace;
        if (fallback == null) {
            throw new IllegalStateException("No workspace registered for agent " + agentId);
        }
        return fallback;
    }

    // ── Tool-declared scenarios and option sets ─────────────────────────────

    /**
     * Maps a tool and its effective danger → {@link VetoScenario}. Read tools → READ; write tools →
     * WRITE (or WRITE_DRIFT handled earlier); shell-exec/network → EXEC_DETERMINISTIC /
     * EXEC_SEMANTIC / EXEC_FIRST_TIME based on danger.
     */
    static @NonNull VetoScenario scenarioFor(ToolDefinition def, @NonNull Danger danger) {
        if (def == null) {
            return VetoScenario.GENERIC;
        }
        if (def instanceof AgentToolDefinition) {
            return VetoScenario.GENERIC;
        }
        ToolCapability capability = def.capability();
        if (capability == ToolCapability.WORKSPACE_READ) {
            return VetoScenario.READ;
        }
        if (capability == ToolCapability.WORKSPACE_WRITE) {
            return VetoScenario.WRITE;
        }
        if (capability == ToolCapability.PROCESS_EXECUTION
                || capability == ToolCapability.NETWORK_EGRESS
                || capability == ToolCapability.REMOTE_UNKNOWN) {
            if (danger == Danger.CRITICAL) {
                return VetoScenario.EXEC_DETERMINISTIC;
            }
            if (danger == Danger.DANGEROUS) {
                return VetoScenario.EXEC_SEMANTIC;
            }
            return VetoScenario.EXEC_FIRST_TIME;
        }
        return VetoScenario.GENERIC;
    }

    /** Returns the fixed resolution options offered for a scenario. */
    public @NonNull List<@NonNull VetoOption> optionsFor(@NonNull VetoScenario scenario) {
        return switch (scenario) {
            case READ -> R_OPTIONS;
            case WRITE -> W_OPTIONS;
            case WRITE_DRIFT -> DRIFT_OPTIONS;
            case EXEC_DETERMINISTIC -> E1_OPTIONS;
            case EXEC_SEMANTIC -> E2_OPTIONS;
            case EXEC_FIRST_TIME -> E3_OPTIONS;
            case CREDENTIAL_IMPORT -> IMPORT_OPTIONS;
            case GENERIC -> GENERIC_OPTIONS;
        };
    }

    private static final @NonNull List<@NonNull VetoOption> IMPORT_OPTIONS =
            List.of(
                    VetoOption.SAVE_TEMPORARY,
                    VetoOption.SAVE_PERMANENT,
                    VetoOption.DECLINE_IMPORT);

    // Per-scenario option sets. Constants avoid per-call allocation.
    static final @NonNull List<@NonNull VetoOption> R_OPTIONS =
            List.of(
                    VetoOption.ACCEPT_AND_MASK_READ,
                    VetoOption.ACCEPT_AND_MASK_READ_LIKE_THIS,
                    VetoOption.ACCEPT_READ,
                    VetoOption.ACCEPT_READ_LIKE_THIS,
                    VetoOption.READ_DECLINE);
    // Write offers no mask variants: masking protects content the agent READS back (secrets
    // entering the model's context); a write's observation carries no user content worth
    // scrubbing, so the choice is just accept / accept-like-this / decline.
    static final @NonNull List<@NonNull VetoOption> W_OPTIONS =
            List.of(
                    VetoOption.ACCEPT_WRITE,
                    VetoOption.ACCEPT_WRITE_LIKE_THIS,
                    VetoOption.EXEC_DECLINE);
    static final @NonNull List<@NonNull VetoOption> DRIFT_OPTIONS =
            List.of(VetoOption.ABORT_WRITE, VetoOption.REREAD, VetoOption.FORCE_OVERWRITE);
    static final @NonNull List<@NonNull VetoOption> E1_OPTIONS =
            List.of(VetoOption.BLOCK, VetoOption.OVERRIDE);
    // Exec observations use the ingress mask policy rather than a per-veto masking option.
    static final @NonNull List<@NonNull VetoOption> E2_OPTIONS =
            List.of(
                    VetoOption.ACCEPT_COMMAND,
                    VetoOption.ACCEPT_COMMAND_LIKE_THIS,
                    VetoOption.EXEC_DECLINE);
    static final @NonNull List<@NonNull VetoOption> E3_OPTIONS =
            List.of(
                    VetoOption.ACCEPT_COMMAND_ONCE,
                    VetoOption.ACCEPT_COMMAND_AS_SESSION_RULE,
                    VetoOption.EXEC_DECLINE);
    static final @NonNull List<@NonNull VetoOption> GENERIC_OPTIONS =
            List.of(
                    VetoOption.ACCEPT_GENERIC,
                    VetoOption.ACCEPT_GENERIC_LIKE_THIS,
                    VetoOption.GENERIC_DECLINE);

    // ── Grant matching ──────────────────────────────────────────────────────

    /**
     * Returns true if any session grant for this agent covers the call's match key AND the
     * deterministic floor passes. The floor re-runs for every call, so secret and protected paths
     * remain refused even with a grant.
     */
    private boolean grantCovers(
            @NonNull String agentId,
            @NonNull ToolCall call,
            ToolDefinition def,
            @NonNull Screening screening) {
        if (screening.danger() == Danger.CRITICAL) {
            return false; // CRITICAL is grant-immune
        }
        Set<@NonNull PermissionGrant> agentGrants = grants.get(agentId);
        if (agentGrants == null) return false;
        synchronized (agentGrants) {
            if (agentGrants.isEmpty()) return false;
            var spec = MatchKeyExtractor.extract(call, def, workspace(agentId));
            for (PermissionGrant grant : agentGrants) {
                if (grant.matches(spec)) {
                    record(agentId, call.callId(), "AUTO", "APPROVE", "MATCHING_GRANT", grant);
                    return true;
                }
            }
            return false;
        }
    }

    // ── Park / resolve ──────────────────────────────────────────────────────

    /**
     * Registers a pending veto future keyed by {@code (agentId, callId)} and returns it. The
     * agent's virtual thread parks on it. No call/def/options are stashed, so this registration is
     * not exposed to transport pickers and never builds a grant.
     */
    public @NonNull CompletableFuture<@NonNull InterceptResolution> register(
            @NonNull String agentId, @NonNull String callId) {
        return register(agentId, callId, null, null, null, null, null);
    }

    /**
     * Registers a pending veto future with the original call/def/offered-options stashed for
     * grant-building. The agent's virtual thread parks on the returned future until {@link
     * #resolve} completes it. The stash lets {@link #resolve} build a grant without the resolver
     * supplying the call/def (the transport cannot reach a {@link ToolDefinition}). The stashed
     * {@code danger} is surfaced to transports so they can warn the user on DANGEROUS calls.
     */
    public @NonNull CompletableFuture<@NonNull InterceptResolution> register(
            @NonNull String agentId,
            @NonNull String callId,
            ToolCall call,
            ToolDefinition def,
            List<@NonNull VetoOption> options,
            Danger danger) {
        return register(agentId, callId, call, def, options, danger, null);
    }

    /**
     * Full registration entry point the shorter overloads delegate to: stashes the complete
     * screening context (options, danger, relevance) for grant-building and transport display, and
     * notifies the invalidation bus when the pending set changes.
     */
    public @NonNull CompletableFuture<@NonNull InterceptResolution> register(
            @NonNull String agentId,
            @NonNull String callId,
            ToolCall call,
            ToolDefinition def,
            List<@NonNull VetoOption> options,
            Danger danger,
            Relevance relevance) {
        return register(
                agentId,
                callId,
                call,
                def,
                options,
                danger,
                relevance,
                IMPORT_OPTIONS.equals(options) ? VetoScenario.CREDENTIAL_IMPORT : null);
    }

    /** Keep the same scenario on live and reconnected prompts. */
    public @NonNull CompletableFuture<@NonNull InterceptResolution> register(
            @NonNull String agentId,
            @NonNull String callId,
            ToolCall call,
            ToolDefinition def,
            List<@NonNull VetoOption> options,
            Danger danger,
            Relevance relevance,
            VetoScenario scenario) {
        CompletableFuture<@NonNull InterceptResolution> future = new CompletableFuture<>();
        var key = new ApprovalKey(agentId, callId);
        var approval =
                pending.compute(
                        key,
                        (ignored, existing) -> {
                            if (existing != null)
                                throw new IllegalStateException(
                                        "Approval is already registered: " + callId);
                            record(agentId, callId, "OPENED", "", "SCREENING", null);
                            return new PendingToolApproval(
                                    sequences.incrementAndGet(),
                                    future,
                                    call,
                                    def,
                                    scenario,
                                    offeredOptions(options, danger),
                                    danger,
                                    relevance);
                        });
        try {
            invalidations.agentChanged(agentId, "interactions");
            future.whenComplete(
                    (ignored, error) -> invalidations.agentChanged(agentId, "interactions"));
        } catch (Throwable failure) {
            if (approval != null && pending.remove(key, approval)) future.cancel(false);
            throw failure;
        }
        return future;
    }

    /** Stable request identity, also included in pending snapshots for reconnecting clients. */
    public long sequence(@NonNull String agentId, @NonNull String callId) {
        var value = pending.get(new ApprovalKey(agentId, callId));
        if (value == null) throw new IllegalStateException("Approval is not registered");
        return value.seq();
    }

    /** Rejects replies to a different registration of the same tool call. */
    public boolean resolveReply(
            @NonNull String agentId, @NonNull String callId, @NonNull String optionName, long seq) {
        var value = pending.get(new ApprovalKey(agentId, callId));
        return value != null
                && value.seq() == seq
                && resolveOption(agentId, callId, optionName, value);
    }

    /** Parks the calling (virtual) thread until the user resolves the veto. */
    public @NonNull InterceptResolution await(@NonNull String agentId, @NonNull String callId) {
        PendingToolApproval p = pending.get(new ApprovalKey(agentId, callId));
        if (p == null) {
            throw new IllegalStateException("no pending veto for " + agentId + "/" + callId);
        }
        try {
            return p.future().get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            var cancelled = new CancellationException("Approval wait interrupted");
            cancelled.initCause(interrupted);
            throw cancelled;
        } catch (ExecutionException failure) {
            throw new CompletionException(failure.getCause());
        } finally {
            synchronized (p) {
                if (pending.remove(new ApprovalKey(agentId, callId), p)) {
                    p.future().cancel(false);
                    invalidations.agentChanged(agentId, "interactions");
                }
            }
        }
    }

    /**
     * Resolves a pending veto. On {@code _LIKE_THIS} options, builds the appropriate {@link
     * PermissionGrant} (read / write / command) and caches it session-scoped, using the call/def
     * stashed at {@link #register} time. Returns {@code false} if no pending veto exists for the
     * key.
     */
    public boolean resolve(
            @NonNull String agentId,
            @NonNull String callId,
            @NonNull InterceptResolution resolution) {
        PendingToolApproval p = pending.get(new ApprovalKey(agentId, callId));
        if (p == null) {
            return false;
        }
        return resolve(agentId, callId, resolution, p);
    }

    private boolean resolve(
            @NonNull String agentId,
            @NonNull String callId,
            @NonNull InterceptResolution resolution,
            @NonNull PendingToolApproval p) {
        synchronized (p) {
            if (pending.get(new ApprovalKey(agentId, callId)) != p || p.future().isDone())
                return false;
            if (p.scenario() == VetoScenario.CREDENTIAL_IMPORT
                    && !resolution.isRefusal()
                    && !p.options().contains(resolution.option())) return false;
            PermissionGrant approvedGrant =
                    resolution.createsGrant() && p.call() != null && p.def() != null
                            ? buildGrant(agentId, p.call(), p.def(), resolution)
                            : null;
            if (approvedGrant == null) {
                record(
                        agentId,
                        callId,
                        "RESOLVED",
                        resolution.option().name(),
                        resolution.source().name(),
                        null);
            } else {
                Set<@NonNull PermissionGrant> agentGrants =
                        grants.computeIfAbsent(agentId, k -> ConcurrentHashMap.newKeySet());
                synchronized (agentGrants) {
                    record(
                            agentId,
                            callId,
                            "RESOLVED",
                            resolution.option().name(),
                            resolution.source().name(),
                            approvedGrant);
                    agentGrants.add(approvedGrant);
                    grantLog.computeIfAbsent(agentId, k -> new CopyOnWriteArrayList<>())
                            .add(approvedGrant);
                }
            }
            return p.future().complete(resolution);
        }
    }

    /**
     * Resolves a pending veto from a user-chosen option name (the {@code VetoResult} reply).
     * Validates {@code optionName} against the offered options stashed at {@link #register}; on a
     * valid choice, builds the {@link InterceptResolution} (masking per {@link
     * VetoOption#impliesMasking()}) and resolves. On an invalid choice (defense-in-depth - the
     * terminal validates client-side), resolves with the scenario's refusal so the agent unstucks
     * fail-safe rather than executing a mis-approved call. Returns {@code false} only if no pending
     * veto exists.
     */
    public boolean resolveOption(
            @NonNull String agentId, @NonNull String callId, @NonNull String optionName) {
        PendingToolApproval p = pending.get(new ApprovalKey(agentId, callId));
        if (p == null) {
            return false;
        }
        return resolveOption(agentId, callId, optionName, p);
    }

    private boolean resolveOption(
            @NonNull String agentId,
            @NonNull String callId,
            @NonNull String optionName,
            @NonNull PendingToolApproval p) {
        VetoOption chosen = parseOption(optionName, p.options());
        InterceptResolution resolution =
                chosen != null
                        ? new InterceptResolution(chosen, null, chosen.impliesMasking())
                        : new InterceptResolution(
                                firstRefusal(p.options()),
                                null,
                                true,
                                InterceptResolution.Source.INVALID_RESPONSE);
        return resolve(agentId, callId, resolution, p);
    }

    /**
     * Declines a pending veto (cancel-during-veto): resolves with the scenario's refusal option so
     * the agent refuses this call and continues. Returns {@code false} if no pending veto exists.
     */
    public boolean declineOption(@NonNull String agentId, @NonNull String callId) {
        PendingToolApproval p = pending.get(new ApprovalKey(agentId, callId));
        if (p == null) {
            return false;
        }
        return resolve(
                agentId,
                callId,
                new InterceptResolution(
                        firstRefusal(p.options()),
                        null,
                        true,
                        InterceptResolution.Source.LIFECYCLE_CANCEL),
                p);
    }

    /** Parses the option name against the offered set (case-insensitive); null if not offered. */
    private static VetoOption parseOption(
            @NonNull String optionName, @NonNull List<@NonNull VetoOption> offered) {
        for (VetoOption o : offered) {
            if (o.name().equalsIgnoreCase(optionName)) {
                return o;
            }
        }
        return null;
    }

    /**
     * The first refusal option in the offered set, falling back to {@link VetoOption#EXEC_DECLINE}.
     */
    private static @NonNull VetoOption firstRefusal(@NonNull List<@NonNull VetoOption> offered) {
        for (VetoOption option : offered) {
            if (option.isRefusal()) return option;
        }
        return VetoOption.EXEC_DECLINE;
    }

    /**
     * Builds a {@link PermissionGrant} for the given call + resolution. Reads → ReadGrant (dir
     * prefix + read tool family); writes → WriteGrant (dir prefix + tool); exec → CommandGrant
     * (executable + subcommand + flag shape). The grant is keyed on the call's canonicalized path
     * arg or the first command's executable+subcommands.
     */
    PermissionGrant buildGrant(
            @NonNull String agentId,
            @NonNull ToolCall call,
            ToolDefinition def,
            @NonNull InterceptResolution resolution) {
        VetoOption opt = resolution.option();
        if (def == null) {
            return null;
        }
        // Generic tools have no capability-specific match key.
        if (opt.isGenericGrant()) {
            // Synthesize a generic command-equivalent grant from the call's args if run_command.
            if ("run_command".equals(call.toolName())) {
                return buildCommandGrant(agentId, call, def);
            }
            var editedArgs = resolution.editedArgs();
            var args = editedArgs != null ? editedArgs : call.args();
            return new PermissionGrant.ExactToolGrant(call.toolName(), args);
        }
        // Per-tool shape: read / write / command.
        if (def.capability() == ToolCapability.WORKSPACE_READ) {
            return buildReadGrant(agentId, call, def);
        }
        if (def.capability() == ToolCapability.WORKSPACE_WRITE) {
            return buildWriteGrant(agentId, call, def);
        }
        if (def.capability() == ToolCapability.PROCESS_EXECUTION
                || def.capability() == ToolCapability.NETWORK_EGRESS
                || def.capability() == ToolCapability.REMOTE_UNKNOWN) {
            if ("run_command".equals(call.toolName())) return buildCommandGrant(agentId, call, def);
            var editedArgs = resolution.editedArgs();
            return new PermissionGrant.ExactToolGrant(
                    call.toolName(), editedArgs != null ? editedArgs : call.args());
        }
        return null;
    }

    private PermissionGrant.@NonNull ReadGrant buildReadGrant(
            @NonNull String agentId, @NonNull ToolCall call, @NonNull ToolDefinition def) {
        var match = MatchKeyExtractor.extract(call, def, workspace(agentId));
        return new PermissionGrant.ReadGrant(def.name(), grantDirectory(match), match.flagShape());
    }

    private PermissionGrant.@NonNull WriteGrant buildWriteGrant(
            @NonNull String agentId, @NonNull ToolCall call, @NonNull ToolDefinition def) {
        var match = MatchKeyExtractor.extract(call, def, workspace(agentId));
        return new PermissionGrant.WriteGrant(
                call.toolName(), grantDirectory(match), match.flagShape());
    }

    private static @NonNull Path grantDirectory(PermissionGrant.@NonNull ToolCallSpec match) {
        Path host = match.canonicalPathArg();
        if (host == null) return Path.of(".");
        Path parent = host.getParent();
        return parent == null ? host : parent;
    }

    private PermissionGrant.CommandGrant buildCommandGrant(
            @NonNull String agentId, @NonNull ToolCall call, @NonNull ToolDefinition def) {
        Map<String, Object> args = call.args();
        Object commandsObj = args.get("commands");
        if (!(commandsObj instanceof List<?> commands) || commands.isEmpty()) {
            return null;
        }
        Object first = commands.get(0);
        if (!(first instanceof Map<?, ?> cmd)) {
            return null;
        }
        Object execObj = cmd.get("executable");
        Object cmdArgsObj = cmd.get("args");
        if (!(execObj instanceof String executable) || executable.isBlank()) return null;
        List<@NonNull String> subcommands = new ArrayList<>();
        if (cmdArgsObj instanceof List<?> cmdArgs) {
            for (Object a : cmdArgs) {
                if (a instanceof String s && !s.startsWith("-")) {
                    subcommands.add(s);
                } else {
                    break; // flags / values end the leading-subcommand span
                }
            }
        }
        List<@NonNull String> flagShape =
                MatchKeyExtractor.extract(call, def, workspace(agentId)).flagShape();
        return new PermissionGrant.CommandGrant(executable, subcommands, flagShape);
    }

    /**
     * A transport-facing view of the agent's pending vetoes: the parked call + the option names
     * offered to the user. Entries without a stashed call are skipped. CRITICAL refusals expose
     * only the option to decline and end the hold; they cannot be approved.
     */
    @JsonInclude(JsonInclude.Include.NON_NULL)
    public record PendingVeto(
            long seq,
            @NonNull String agentId,
            @NonNull String callId,
            @NonNull String toolName,
            VetoScenario scenario,
            @NonNull Map<@NonNull String, Object> args,
            @NonNull List<@NonNull String> options,
            Danger danger,
            Relevance relevance) {
        /** Defensively copies the offered option list. */
        public PendingVeto {
            if (scenario == VetoScenario.CREDENTIAL_IMPORT) args = VetoPrompt.coordinates(args);
            options = List.copyOf(options);
        }
    }

    /** Transport-facing snapshot of the agent's unresolved pending vetoes. */
    public @NonNull List<PendingVeto> pendingFor(@NonNull String agentId) {
        List<PendingVeto> out = new ArrayList<>();
        pending.forEach(
                (key, pendingCall) -> {
                    ToolCall call = pendingCall.call();
                    if (!key.agentId().equals(agentId)
                            || call == null
                            || pendingCall.future().isDone()) return;
                    out.add(
                            new PendingVeto(
                                    pendingCall.seq(),
                                    agentId,
                                    key.callId(),
                                    call.toolName(),
                                    pendingCall.scenario(),
                                    call.args(),
                                    pendingCall.options().stream().map(Enum::name).toList(),
                                    pendingCall.danger(),
                                    pendingCall.relevance()));
                });
        return List.copyOf(out);
    }

    /** The same choices govern live prompts, recovered snapshots and reply validation. */
    static @NonNull List<@NonNull VetoOption> offeredOptions(
            List<@NonNull VetoOption> offered, Danger danger) {
        if (danger == Danger.CRITICAL) return List.of(VetoOption.EXEC_DECLINE);
        if (offered == null || offered.isEmpty()) return List.of(VetoOption.EXEC_DECLINE);
        if (IMPORT_OPTIONS.equals(offered)) return IMPORT_OPTIONS;
        if (offered.contains(VetoOption.DECLINE_AND_CONTINUE)) return List.copyOf(offered);
        List<@NonNull VetoOption> options = new ArrayList<>(offered);
        options.add(VetoOption.DECLINE_AND_CONTINUE);
        return List.copyOf(options);
    }

    /** Lifecycle cleanup must release waiters even when durable storage is unavailable. */
    public int declineAll(@NonNull String agentId) {
        int declined = 0;
        for (var entry : pending.entrySet()) {
            if (!entry.getKey().agentId().equals(agentId)) continue;
            var approval = entry.getValue();
            synchronized (approval) {
                var cancellation =
                        new InterceptResolution(
                                firstRefusal(approval.options()),
                                null,
                                true,
                                InterceptResolution.Source.LIFECYCLE_CANCEL);
                if (approval.future().complete(cancellation)) declined++;
            }
        }
        return declined;
    }

    /** Records each explicit client refusal before releasing its matching session waiter. */
    public int declineSession(@NonNull UUID sessionId) {
        int declined = 0;
        RuntimeException firstFailure = null;
        for (var entry : pending.entrySet()) {
            var key = entry.getKey();
            if (!belongsToSession(key.agentId(), sessionId)) continue;
            var approval = entry.getValue();
            var refusal = new InterceptResolution(firstRefusal(approval.options()), null, true);
            try {
                if (resolve(key.agentId(), key.callId(), refusal, approval)) declined++;
            } catch (RuntimeException failure) {
                if (firstFailure == null) firstFailure = failure;
                else if (firstFailure != failure) firstFailure.addSuppressed(failure);
            }
        }
        if (firstFailure != null) throw firstFailure;
        return declined;
    }

    /** Drops any pending veto + grants for the agent (on terminate). */
    public void clear(@NonNull String agentId) {
        declineAll(agentId);
        sessions.remove(agentId);
        pending.keySet().removeIf(key -> key.agentId().equals(agentId));
        grants.remove(agentId);
        grantLog.remove(agentId);
        workspaces.remove(agentId);
        locales.remove(agentId);
    }

    /** Revokes one session grant. */
    public boolean revokeGrant(@NonNull String agentId, @NonNull PermissionGrant grant) {
        Set<@NonNull PermissionGrant> agentGrants = grants.get(agentId);
        if (agentGrants == null) {
            return false;
        }
        synchronized (agentGrants) {
            if (!agentGrants.contains(grant)) return false;
            record(agentId, "", "REVOKED", "", "CLIENT_RESPONSE", grant);
            return agentGrants.remove(grant);
        }
    }

    /** Returns the audit log of grants created for the agent. */
    public @NonNull List<@NonNull PermissionGrant> grantLog(@NonNull String agentId) {
        List<@NonNull PermissionGrant> log = grantLog.get(agentId);
        return log == null ? List.of() : List.copyOf(log);
    }

    private record ApprovalKey(@NonNull String agentId, @NonNull String callId) {}

    /** Host-captured tool approval and its completion future, owned by the HITL registry. */
    private record PendingToolApproval(
            long seq,
            @NonNull CompletableFuture<@NonNull InterceptResolution> future,
            ToolCall call,
            ToolDefinition def,
            VetoScenario scenario,
            @NonNull List<@NonNull VetoOption> options,
            Danger danger,
            Relevance relevance) {}
}
