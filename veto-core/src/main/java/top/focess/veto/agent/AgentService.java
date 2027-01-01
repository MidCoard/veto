package top.focess.veto.agent;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeoutException;
import java.util.function.Consumer;
import org.jspecify.annotations.NonNull;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.i18n.LocaleContextHolder;
import org.springframework.stereotype.Service;
import top.focess.veto.agent.continuation.RequestContinuationStore;
import top.focess.veto.agent.drift.ReadHistory;
import top.focess.veto.agent.identity.AgentPersona;
import top.focess.veto.agent.identity.SystemPromptResolver;
import top.focess.veto.agent.intercept.Gateway;
import top.focess.veto.agent.intercept.HitlRegistry;
import top.focess.veto.agent.intercept.IngressDefense;
import top.focess.veto.agent.intercept.LoopInterceptor;
import top.focess.veto.agent.intercept.VetoPrompt;
import top.focess.veto.agent.loop.PromptCompiler;
import top.focess.veto.agent.screening.DangerComputation;
import top.focess.veto.agent.screening.DeployerPolicy;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.screening.ProtectedSet;
import top.focess.veto.agent.screening.ProtectedSetResolver;
import top.focess.veto.agent.screening.ScreeningMode;
import top.focess.veto.agent.screening.SlmScreeningProvider;
import top.focess.veto.agent.tool.ToolDefinition;
import top.focess.veto.agent.tool.ToolEngine;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.agent.workspace.WorkspaceAdmissionPolicy;
import top.focess.veto.agent.workspace.WorkspaceBinding;
import top.focess.veto.api.agent.AgentResult;
import top.focess.veto.api.agent.ToolCallEvent;
import top.focess.veto.api.agent.ToolResultEvent;
import top.focess.veto.api.llm.LlmBinding;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.agent.AgentProfile;
import top.focess.veto.event.EventManager;
import top.focess.veto.i18n.Msg;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.llm.config.LlmJacksonConfig;
import top.focess.veto.llm.core.UniformLLMCaller;
import top.focess.veto.memory.TurnLogService;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.model.tier.ModelTierRegistry;
import top.focess.veto.session.AgentSessions;
import top.focess.veto.util.Nullness;
import top.focess.veto.vault.KeysteadVault;

/**
 * Assembles agents and resolves approvals. SessionAgentRegistry owns live membership; each
 * VetoAgent runs on its own virtual thread. Connections submit through AgentSession and observe
 * request handles, while in-process callers may use the synchronous helpers.
 */
@Service
@SuppressWarnings(
        "DuplicatedCode") // Standalone and group-agent factories intentionally mirror setup.
public class AgentService {
    private final @NonNull SessionPlugins sessionPlugins;
    private final @NonNull RequestContinuationStore continuationStore;
    private final @NonNull KeysteadVault executionVault;
    private final @NonNull EventManager eventManager;

    private void configureSessionContributions(@NonNull AgentRunner runner) {
        runner.attachSessionPlugins(sessionPlugins);
        runner.attachEventManager(eventManager);
        runner.attachExecutionVault(executionVault);
    }

    private static final @NonNull Logger log =
            LoggerFactory.getLogger("top.focess.veto.agent.AgentService");
    private static final @NonNull Duration DEFAULT_AWAIT = Duration.ofMinutes(5);

    private final @NonNull SessionAgentRegistry sessionAgents;

    private final @NonNull ModelTierRegistry modelTierRegistry;

    private final @NonNull ToolEngine toolEngine;
    private final @NonNull HitlRegistry hitlRegistry;
    private final @NonNull IngressDefense ingressDefense;
    private final @NonNull PromptCompiler promptCompiler;
    private final @NonNull UniformLLMCaller caller;
    private final @NonNull ObjectMapper objectMapper;
    private final @NonNull List<@NonNull LoopInterceptor> interceptors;
    private final @NonNull Workspace defaultWorkspace;
    private final @NonNull String pathMode;
    private final long maxCallsPerEpisode;
    private final @NonNull DeployerPolicyConfiguration configuration;
    private final @NonNull SessionRepository sessions;
    // Event-stream sink shared by created AgentRunners.
    private final @NonNull AgentSessions runtime;
    // Durable turn log shared by created AgentRunners.
    private final @NonNull TurnLogService turnLogService;
    private final @NonNull ProtectedSetResolver protectedSetResolver;
    private final @NonNull SlmScreeningProvider slmScreeningProvider;

    /** Spring-wired constructor: assembles the shared service from its collaborators and config. */
    public AgentService(
            @NonNull ToolEngine toolEngine,
            @NonNull HitlRegistry hitlRegistry,
            @NonNull IngressDefense ingressDefense,
            @NonNull PromptCompiler promptCompiler,
            @NonNull UniformLLMCaller caller,
            @Qualifier(LlmJacksonConfig.LLM_OBJECT_MAPPER) @NonNull ObjectMapper objectMapper,
            List<LoopInterceptor> interceptors,
            @Value("${veto.workspace.path-mode}") @NonNull String pathMode,
            @Value("${veto.breaker.max_calls_per_episode}") long maxCallsPerEpisode,
            @NonNull DeployerPolicyConfiguration deployerPolicyConfiguration,
            @Value("${veto.security.screening-mode}") @NonNull String screeningModeRaw,
            @NonNull AgentSessions runtime,
            @NonNull TurnLogService turnLogService,
            @NonNull ProtectedSetResolver protectedSetResolver,
            @NonNull SlmScreeningProvider slmScreeningProvider,
            @NonNull SessionAgentRegistry sessionAgents,
            @NonNull Workspace defaultWorkspace,
            @NonNull SessionPlugins sessionPlugins,
            @NonNull RequestContinuationStore continuationStore,
            @NonNull KeysteadVault executionVault,
            @NonNull EventManager eventManager,
            @NonNull ModelTierRegistry modelTierRegistry,
            @NonNull SessionRepository sessions) {
        this.sessionAgents = sessionAgents;
        this.toolEngine = toolEngine;
        this.hitlRegistry = hitlRegistry;
        this.ingressDefense = ingressDefense;
        this.promptCompiler = promptCompiler;
        this.caller = caller;
        this.objectMapper = objectMapper;
        this.interceptors = interceptors == null ? List.of() : interceptors;
        this.pathMode = pathMode;
        this.defaultWorkspace = defaultWorkspace;
        this.sessionPlugins = sessionPlugins;
        this.continuationStore = continuationStore;
        this.executionVault = executionVault;
        this.eventManager = eventManager;
        this.modelTierRegistry = modelTierRegistry;
        this.maxCallsPerEpisode = maxCallsPerEpisode;
        this.configuration = deployerPolicyConfiguration;
        this.sessions = sessions;
        if (configuration.getDeployerPolicy() == DeployerPolicy.FULL_ACCESS) {
            log.info(
                    "deployer-policy=FULL_ACCESS: workspace roots are context rather than path"
                            + " fences; Gateway screening and HITL remain active. Use PROTECTED for"
                            + " deployer-defined hard path exclusions.");
        }
        // Thread the runtime screening matrix + a fallback workspace to the (shared) HITL registry.
        // Each session registers its own workspace per-agentId at create time (see createAgent /
        // openPluginAgent); the default covers legacy paths that bypass session creation.
        this.hitlRegistry.setScreeningMode(parseScreeningMode(screeningModeRaw));
        this.hitlRegistry.setDefaultWorkspace(this.defaultWorkspace);
        this.runtime = runtime;
        this.turnLogService = turnLogService;
        this.protectedSetResolver = protectedSetResolver;
        this.slmScreeningProvider = slmScreeningProvider;
    }

    /**
     * Resolves (or creates) the agent for the transport id, binds the model configuration, submits
     * the prompt, and blocks for the result. Returns the {@link AgentResult}.
     */
    public @NonNull AgentResult submit(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull UUID userId) {
        VetoAgent agent =
                sessionAgents.getOrCreateTransport(
                        agentKey, () -> createAgent(agentKey, binding, userId));
        var request = agent.submitRequest(prompt, binding, LocaleContextHolder.getLocale(), null);
        try {
            return request.await(DEFAULT_AWAIT);
        } catch (TimeoutException e) {
            log.warn("Agent {} await timed out", agentKey);
            return AgentResult.failure(Msg.get(request.locale, "error.agent.timedOut"), Map.of());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return AgentResult.failure(
                    Msg.get(request.locale, "error.agent.interrupted"), Map.of());
        }
    }

    /** Resolves an agent and queues an internal caller's request without waiting for its result. */
    public @NonNull RequestHandle submitNow(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull UUID userId) {
        VetoAgent agent =
                sessionAgents.getOrCreateTransport(
                        agentKey, () -> createAgent(agentKey, binding, userId));
        return agent.submitRequest(prompt, binding, LocaleContextHolder.getLocale(), null);
    }

    /** Synchronous submission for in-process callers. */
    public @NonNull AgentResult submit(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull Duration timeout,
            @NonNull UUID userId)
            throws TimeoutException, InterruptedException {
        VetoAgent agent =
                sessionAgents.getOrCreateTransport(
                        agentKey, () -> createAgent(agentKey, binding, userId));
        var request = agent.submitRequest(prompt, binding, LocaleContextHolder.getLocale(), null);
        return request.await(timeout);
    }

    /**
     * Synchronous submit that streams each user-facing {@code response.message} the agent emits to
     * {@code messageSink} while the loop runs (the emission seam), then returns the final result.
     * The sink is attached before the prompt is enqueued (no missed messages) and detached in the
     * finally (no leak across episodes / stale senders). Connections use AgentSession submission
     * and follow the returned handle independently.
     */
    public @NonNull AgentResult submit(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull Duration timeout,
            Consumer<String> messageSink,
            @NonNull UUID userId)
            throws TimeoutException, InterruptedException {
        return submit(
                agentKey, prompt, binding, timeout, messageSink, null, null, null, null, userId);
    }

    /**
     * Synchronous submit that streams user-facing messages to {@code messageSink} and forwards HITL
     * veto prompts to {@code vetoSink} while the loop runs, then returns the final result. Both
     * sinks are attached before the prompt is enqueued (no missed events) and detached in the
     * finally (no leak across episodes / stale senders). The veto sink renders a picker; the user's
     * reply resolves the parked veto via {@link #resolveVeto}.
     */
    public @NonNull AgentResult submit(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull Duration timeout,
            Consumer<String> messageSink,
            Consumer<VetoPrompt> vetoSink,
            @NonNull UUID userId)
            throws TimeoutException, InterruptedException {
        return submit(
                agentKey,
                prompt,
                binding,
                timeout,
                messageSink,
                vetoSink,
                null,
                null,
                null,
                userId);
    }

    /**
     * Synchronous submit that additionally streams the agent's interim thoughts to {@code
     * thoughtSink} (rendered distinct from user-facing messages). The thought sink is attached and
     * detached alongside the message and veto sinks so a transport sees the full thought-then-
     * message sequence for every turn with no leak across episodes.
     */
    public @NonNull AgentResult submit(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull Duration timeout,
            Consumer<String> messageSink,
            Consumer<VetoPrompt> vetoSink,
            Consumer<String> thoughtSink,
            @NonNull UUID userId)
            throws TimeoutException, InterruptedException {
        return submit(
                agentKey,
                prompt,
                binding,
                timeout,
                messageSink,
                vetoSink,
                thoughtSink,
                null,
                null,
                userId);
    }

    /**
     * Synchronous submit that additionally streams the agent's per-tool-call indicators (via {@code
     * toolCallSink}) and the framed observations the model received (via {@code toolResultSink}) so
     * the terminal can render a Claude-Code-style transparency trace. Both sinks are attached
     * before the prompt is enqueued (no missed events) and detached in the finally (no leak across
     * episodes). The tool result body is the exact text the model sees, so the user can verify the
     * call it belongs to by the self-describing "Observation (tool(args)) [...]" header
     * IngressDefense writes.
     */
    public @NonNull AgentResult submit(
            @NonNull String agentKey,
            @NonNull String prompt,
            @NonNull LlmBinding binding,
            @NonNull Duration timeout,
            Consumer<String> messageSink,
            Consumer<VetoPrompt> vetoSink,
            Consumer<String> thoughtSink,
            Consumer<ToolCallEvent> toolCallSink,
            Consumer<ToolResultEvent> toolResultSink,
            @NonNull UUID userId)
            throws TimeoutException, InterruptedException {
        VetoAgent agent =
                sessionAgents.getOrCreateTransport(
                        agentKey, () -> createAgent(agentKey, binding, userId));
        if (messageSink != null) {
            agent.addMessageListener(messageSink);
        }
        if (vetoSink != null) {
            agent.addVetoListener(vetoSink);
        }
        if (thoughtSink != null) {
            agent.addThoughtListener(thoughtSink);
        }
        if (toolCallSink != null) {
            agent.addToolCallListener(toolCallSink);
        }
        if (toolResultSink != null) {
            agent.addToolResultListener(toolResultSink);
        }
        try {
            var request =
                    agent.submitRequest(prompt, binding, LocaleContextHolder.getLocale(), null);
            return request.await(timeout);
        } finally {
            if (messageSink != null) {
                agent.removeMessageListener(messageSink);
            }
            if (vetoSink != null) {
                agent.removeVetoListener(vetoSink);
            }
            if (thoughtSink != null) {
                agent.removeThoughtListener(thoughtSink);
            }
            if (toolCallSink != null) {
                agent.removeToolCallListener(toolCallSink);
            }
            if (toolResultSink != null) {
                agent.removeToolResultListener(toolResultSink);
            }
        }
    }

    /**
     * Gets or creates the agent for a session id, seeding replayed history on first creation. The
     * session id is the agent key (replacing terminal-id keying) so an agent is shared across any
     * interface attached to the session. Seeding runs before the first {@code submit} (the loop
     * parks on its action queue while IDLE), and is idempotent via {@link AgentRunner#seedHistory}.
     */
    public @NonNull Agent getOrCreateAgent(
            @NonNull String sessionId,
            @NonNull LlmBinding binding,
            @NonNull List<TurnRecord> history,
            @NonNull UUID userId) {
        return getOrCreateAgent(
                sessionId,
                null,
                binding,
                history,
                userId,
                null,
                0,
                ToolResultPresentationMode.BASIC);
    }

    /**
     * Gets or creates the agent for a session id with the session's workspace, seeding replayed
     * history on first creation. The workspace is resolved from {@code workspaceRoots} (CSV of host
     * paths, empty for no workspace and null for the configured default) so each session's grants +
     * path resolution scope to its own workspace rather than a process-global root.
     *
     * <p>The session id is the agent key (replacing terminal-id keying) so an agent is shared
     * across any interface attached to the session. Seeding runs before the first {@code submit}
     * (the loop parks on its action queue while IDLE), and is idempotent via {@link
     * AgentRunner#seedHistory}. The workspace is fixed at first creation; later calls with a
     * different {@code workspaceRoots} reuse the existing agent (and its original workspace).
     */
    public @NonNull Agent getOrCreateAgent(
            @NonNull String sessionId,
            @NonNull LlmBinding binding,
            @NonNull List<TurnRecord> history,
            @NonNull UUID userId,
            String workspaceRoots) {
        return getOrCreateAgent(
                sessionId,
                null,
                binding,
                history,
                userId,
                workspaceRoots,
                0,
                ToolResultPresentationMode.BASIC);
    }

    /**
     * Gets or creates the agent for a session id, threading the DB primary agent id so persisted
     * turns land under the right agent stream. {@code primaryAgentId} is the {@code AgentEntity} id
     * (a UUID); when present it becomes the persona id (and thus turn_records.agent_id) and the
     * runner's session id is stamped to {@code sessionId} (session.getId()). When null the legacy
     * behavior (mint a fresh persona UUID, session id = persona id) is preserved.
     *
     * @param userId the authenticated account identity for model tiers, tools and persisted turns.
     */
    public @NonNull Agent getOrCreateAgent(
            @NonNull String sessionId,
            String primaryAgentId,
            @NonNull LlmBinding binding,
            @NonNull List<TurnRecord> history,
            @NonNull UUID userId,
            String workspaceRoots) {
        return getOrCreateAgent(
                sessionId,
                primaryAgentId,
                binding,
                history,
                userId,
                workspaceRoots,
                0,
                ToolResultPresentationMode.BASIC);
    }

    /** Gets or creates the session agent with an explicit tool-result presentation mode. */
    public @NonNull Agent getOrCreateAgent(
            @NonNull String sessionId,
            String primaryAgentId,
            @NonNull LlmBinding binding,
            @NonNull List<TurnRecord> history,
            @NonNull UUID userId,
            String workspaceRoots,
            @NonNull ToolResultPresentationMode toolResultPresentation) {
        return getOrCreateAgent(
                sessionId,
                primaryAgentId,
                binding,
                history,
                userId,
                workspaceRoots,
                0,
                toolResultPresentation);
    }

    /**
     * Gets or creates the session agent, additionally selecting which of the session's workspace
     * roots is active. The workspace and presentation are fixed at first creation; later calls with
     * different values reuse the existing agent.
     */
    public @NonNull Agent getOrCreateAgent(
            @NonNull String sessionId,
            String primaryAgentId,
            @NonNull LlmBinding binding,
            @NonNull List<TurnRecord> history,
            @NonNull UUID userId,
            String workspaceRoots,
            int currentWorkspaceRootIndex,
            @NonNull ToolResultPresentationMode toolResultPresentation) {
        Workspace workspace = buildWorkspace(workspaceRoots, currentWorkspaceRootIndex);
        VetoAgent agent =
                sessionAgents.getOrCreateTransport(
                        sessionId,
                        () ->
                                createAgent(
                                        sessionId,
                                        primaryAgentId,
                                        binding,
                                        userId,
                                        workspace,
                                        toolResultPresentation,
                                        history));
        agent.bind(binding);
        return agent;
    }

    /**
     * Resolves a pending veto from a user-chosen option name (the {@code Input} reply). Validates
     * the option against the offered set (stashed at register time) and builds the resolution
     * (masking per the option). Returns {@code false} if no pending veto exists for the key.
     */
    public boolean resolveVeto(
            @NonNull String agentId, @NonNull String callId, @NonNull String optionName, long seq) {
        return hitlRegistry.resolveReply(agentId, callId, optionName, seq);
    }

    public boolean resolveVeto(
            @NonNull String agentId, @NonNull String callId, @NonNull String optionName) {
        return hitlRegistry.resolveOption(agentId, callId, optionName);
    }

    /**
     * Declines a pending veto (cancel-during-veto): resolves with the scenario's refusal so the
     * agent refuses this call and continues. Returns {@code false} if no pending veto exists.
     */
    public boolean declineVeto(@NonNull String agentId, @NonNull String callId) {
        return hitlRegistry.declineOption(agentId, callId);
    }

    /**
     * Declines every pending veto for the agent (a transport's cancel while parked): each resolves
     * with the refusal option so the agent unstucks fail-safe. Returns the number declined.
     */
    public int declineAllVetoes(@NonNull String agentId) {
        return hitlRegistry.declineAll(agentId);
    }

    /** Declines session approvals using the concurrent approval registry membership. */
    public int declineSessionVetoes(@NonNull String sessionId) {
        return hitlRegistry.declineSession(UUID.fromString(sessionId));
    }

    /** Approval membership is independent of agent lifecycle locks and model execution. */
    public boolean hasApprovalAgent(@NonNull String sessionId, @NonNull String agentId) {
        return hitlRegistry.belongsToSession(agentId, UUID.fromString(sessionId));
    }

    public @NonNull VetoAgent sessionAgent(@NonNull String sessionId, @NonNull String agentId) {
        return sessionAgents.agents(UUID.fromString(sessionId)).stream()
                .map(SessionAgentRegistry.Entry::agent)
                .filter(agent -> agent.id().equals(agentId))
                .findFirst()
                .orElseThrow(() -> new IllegalArgumentException("Agent not found in session"));
    }

    /** The live primary agent for a transport id; never creates one. */
    public VetoAgent agent(@NonNull String agentKey) {
        return sessionAgents.transportAgent(agentKey);
    }

    /**
     * An immutable snapshot of primary transport agents (for the terminal facade's session
     * inspection — turn counts for the status bar / {@code /status}). Callers must not mutate.
     */
    public @NonNull Map<@NonNull String, @NonNull VetoAgent> agentsView() {
        return sessionAgents.transports();
    }

    /** Removes an agent (logout / disconnect). */
    public void remove(@NonNull String agentKey) {
        sessionAgents.stopTransport(agentKey);
    }

    private @NonNull VetoAgent createAgent(
            @NonNull String agentKey, @NonNull LlmBinding binding, @NonNull UUID userId) {
        return createAgent(
                agentKey,
                null,
                binding,
                userId,
                defaultWorkspace,
                ToolResultPresentationMode.BASIC,
                List.of());
    }

    // The DB-backed create path: agentKey is session.getId() (a UUID) and primaryAgentId is the
    // AgentEntity id (also a UUID). persona.id() becomes primaryAgentId so turn_records.agent_id
    // names this agent's stream, while the runner's session id is stamped to session.getId() so the
    // session_id column groups the session's 1+N agent streams. When primaryAgentId is null (legacy
    // /
    // test path) the runner keeps its constructor default (persona.id()) as the session id.
    private @NonNull VetoAgent createAgent(
            @NonNull String agentKey,
            String primaryAgentId,
            @NonNull LlmBinding binding,
            @NonNull UUID userId,
            @NonNull Workspace workspace,
            @NonNull ToolResultPresentationMode toolResultPresentation,
            @NonNull List<TurnRecord> history) {
        AgentPersona persona = buildPersona(agentKey, primaryAgentId);
        // Register this agent's workspace on the HITL registry under its persona id so grant
        // matching + path canonicalization scope to this session's workspace.
        hitlRegistry.setWorkspace(persona.id(), workspace);
        ReadHistory readHistory = new ReadHistory();
        ProtectedSet userProtectedSet = protectedSetFor(userId, workspace);
        Gateway gateway =
                new Gateway(
                        workspace,
                        new DangerComputation(),
                        slmScreeningProvider,
                        configuration.getDeployerPolicy(),
                        userProtectedSet,
                        readHistory,
                        permit ->
                                permit.withAccessScope(
                                        configuration.getDeployerPolicy()
                                                        == DeployerPolicy.SANDBOXED
                                                ? configuration.canonicalRoots()
                                                : permit.workspaceRoots(),
                                        WorkspaceAdmissionPolicy.claimedRoots(
                                                sessions.findMountedWorkspaceBindingsExcept(userId),
                                                defaultWorkspace)));
        UUID sessionId =
                primaryAgentId == null ? UUID.fromString(persona.id()) : UUID.fromString(agentKey);
        ToolExecutionBoundary toolBoundary =
                new ToolExecutionBoundary(
                        persona.id(),
                        sessionId,
                        userId,
                        toolEngine,
                        gateway,
                        hitlRegistry,
                        ingressDefense);
        AgentRunner runner =
                new AgentRunner(
                        persona.id(),
                        persona,
                        toolEngine,
                        toolBoundary,
                        interceptors,
                        promptCompiler,
                        caller,
                        objectMapper,
                        maxCallsPerEpisode,
                        binding,
                        runtime.session(new Scope.SessionScope(userId, sessionId.toString()))
                                .sink(
                                        new Scope.AgentScope(
                                                userId, sessionId.toString(), persona.id())),
                        userId,
                        turnLogService,
                        sessionId);
        runner.configureModelTiers(modelTierRegistry);
        runner.setToolResultPresentation(toolResultPresentation);
        configureSessionContributions(runner);
        runner.attachContinuationStore(continuationStore);
        runner.seedHistory(history);
        return sessionAgents.start(persona, runner);
    }

    /** Creates a plugin-owned child inside an already authenticated session. */
    public @NonNull VetoAgent openPluginAgent(
            @NonNull SessionEntity session,
            @NonNull String id,
            @NonNull String parentId,
            @NonNull String namespace,
            @NonNull AgentProfile profile,
            @NonNull List<TurnRecord> history) {
        UUID userId = session.getUserId();
        UUID sessionId = UUID.fromString(session.getId());
        Workspace workspace =
                buildWorkspace(session.getWorkspaceRoots(), session.getCurrentWorkspaceRootIndex());
        var parent =
                sessionAgents.agents(sessionId).stream()
                        .filter(entry -> entry.agent().id().equals(parentId))
                        .findFirst()
                        .orElseThrow(
                                () ->
                                        new IllegalStateException(
                                                "Parent must be active before opening a child"));
        var base = parent.agent().binding();
        var authorized =
                sessionPlugins.tools(
                        session.getId(), Set.copyOf(toolEngine.getActiveTools(profile.tools())));
        var resolved =
                AgentProfiles.resolve(
                        id,
                        userId,
                        profile,
                        authorized,
                        base,
                        modelTierRegistry,
                        sessionPlugins.renderPrompt(namespace, profile.prompt()));
        var intentPersona = resolved.persona();
        AgentPersona scoped =
                new AgentPersona(
                        id,
                        intentPersona.name(),
                        intentPersona.description(),
                        intentPersona.whitelistedTools(),
                        intentPersona.role(),
                        namespace);
        LlmBinding binding = resolved.binding();
        var toolResultPresentation = session.getToolResultPresentation();
        hitlRegistry.setWorkspace(scoped.id(), workspace);
        ReadHistory readHistory = new ReadHistory();
        ProtectedSet scopedProtectedSet = protectedSetFor(userId, workspace);
        Gateway gateway =
                new Gateway(
                        workspace,
                        new DangerComputation(),
                        slmScreeningProvider,
                        configuration.getDeployerPolicy(),
                        scopedProtectedSet,
                        readHistory,
                        permit ->
                                permit.withAccessScope(
                                        configuration.getDeployerPolicy()
                                                        == DeployerPolicy.SANDBOXED
                                                ? configuration.canonicalRoots()
                                                : permit.workspaceRoots(),
                                        WorkspaceAdmissionPolicy.claimedRoots(
                                                sessions.findMountedWorkspaceBindingsExcept(userId),
                                                defaultWorkspace)));
        ToolExecutionBoundary toolBoundary =
                new ToolExecutionBoundary(
                        scoped.id(),
                        sessionId,
                        userId,
                        toolEngine,
                        gateway,
                        hitlRegistry,
                        ingressDefense);
        AgentRunner runner =
                new AgentRunner(
                        scoped.id(),
                        scoped,
                        toolEngine,
                        toolBoundary,
                        interceptors,
                        promptCompiler,
                        caller,
                        objectMapper,
                        maxCallsPerEpisode,
                        binding,
                        runtime.session(new Scope.SessionScope(userId, sessionId.toString()))
                                .sink(
                                        new Scope.AgentScope(
                                                userId, sessionId.toString(), scoped.id())),
                        userId,
                        turnLogService,
                        sessionId);
        configureSessionContributions(runner);
        runner.attachContinuationStore(continuationStore);
        runner.configureModelTiers(modelTierRegistry);
        runner.setToolResultPresentation(toolResultPresentation);
        runner.seedHistory(history);
        return sessionAgents.startChild(sessionId, parentId, "plugin", scoped, runner, true);
    }

    // persona.id() is the agent identity written to turn_records.agent_id and used as the HITL
    // workspace key. When the DB path supplies primaryAgentId (the AgentEntity id, a UUID) we adopt
    // it
    // verbatim so persisted turns group under the right agent stream and resume can find them;
    // absent
    // that (legacy/test path) we mint a fresh UUID just as before.
    private @NonNull AgentPersona buildPersona(@NonNull String agentKey, String primaryAgentId) {
        Set<ToolDefinition> tools = Set.copyOf(toolEngine.getActiveTools(null));
        if (primaryAgentId != null) tools = sessionPlugins.tools(agentKey, tools);
        String personaId = primaryAgentId != null ? primaryAgentId : UUID.randomUUID().toString();
        return new AgentPersona(
                personaId, SystemPromptResolver.NAME, SystemPromptResolver.DESCRIPTION, tools);
    }

    /** The fallback workspace used when no session workspace is set. */
    public @NonNull Workspace workspace() {
        return defaultWorkspace;
    }

    /**
     * The workspace registered for the agent (by persona id), or the fallback default. Used by the
     * host to inherit the calling session's workspace for authorized child agents.
     */
    public @NonNull Workspace workspaceOf(@NonNull String agentId) {
        return hitlRegistry.workspace(agentId);
    }

    /**
     * Builds a per-session workspace from a CSV of host paths. A legacy binding uses the configured
     * default.
     */
    public @NonNull Workspace buildWorkspace(String workspaceRoots) {
        return buildWorkspace(workspaceRoots, 0);
    }

    /**
     * Builds a per-session workspace from a CSV of host paths, selecting the active root by index.
     * Empty roots are explicitly unmounted. Legacy bindings use the configured default.
     */
    public @NonNull Workspace buildWorkspace(String workspaceRoots, int currentWorkspaceRootIndex) {
        if (!configuration.capabilities().requiresWorkspace()) return Workspace.unmounted();
        return switch (WorkspaceBinding.of(workspaceRoots)) {
            case DEFAULT -> {
                if (currentWorkspaceRootIndex != 0)
                    throw new IllegalArgumentException("currentWorkspaceRootIndex out of range");
                yield defaultWorkspace;
            }
            case UNMOUNTED -> {
                if (currentWorkspaceRootIndex != 0)
                    throw new IllegalArgumentException("Unmounted workspace has no current root");
                yield Workspace.unmounted();
            }
            case EXPLICIT ->
                    Workspace.fromConfig(
                            "",
                            Nullness.requireNonNull(workspaceRoots),
                            pathMode,
                            currentWorkspaceRootIndex);
        };
    }

    /** Resolves the deployer-configured hard path exclusions for this user and workspace. */
    private @NonNull ProtectedSet protectedSetFor(
            @NonNull UUID userId, @NonNull Workspace workspace) {
        return protectedSetResolver.resolve(configuration.getDeployerPolicy(), userId, workspace);
    }

    /** Parses the screening mode (case-insensitive; defaults to STRICT on blank/unknown). */
    private static @NonNull ScreeningMode parseScreeningMode(String raw) {
        if (raw == null || raw.isBlank()) {
            return ScreeningMode.STRICT;
        }
        String normalized = raw.trim();
        var modes = Nullness.requireNonNull(ScreeningMode.values());
        for (ScreeningMode m : modes) {
            if (m.name().equalsIgnoreCase(normalized)) {
                return m;
            }
        }
        return ScreeningMode.STRICT;
    }
}
