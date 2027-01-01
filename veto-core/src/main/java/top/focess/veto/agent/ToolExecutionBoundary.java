package top.focess.veto.agent;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Function;
import org.jspecify.annotations.NonNull;
import org.jspecify.annotations.Nullable;
import top.focess.veto.agent.drift.ReadHistory;
import top.focess.veto.agent.intercept.ApprovalDecision;
import top.focess.veto.agent.intercept.Gateway;
import top.focess.veto.agent.intercept.GatewayResult;
import top.focess.veto.agent.intercept.HitlRegistry;
import top.focess.veto.agent.intercept.IngressDefense;
import top.focess.veto.agent.intercept.InterceptResolution;
import top.focess.veto.agent.intercept.ToolExecutionPermit;
import top.focess.veto.agent.intercept.VetoOption;
import top.focess.veto.agent.intercept.VetoScenario;
import top.focess.veto.agent.tool.ToolDefinition;
import top.focess.veto.agent.tool.ToolEngine;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.screening.Relevance;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.agent.tool.ToolPreparation;
import top.focess.veto.api.agent.tool.ToolResult;
import top.focess.veto.api.agent.workflow.ActionContext;
import top.focess.veto.api.credentials.VaultAccess;
import top.focess.veto.api.event.BeforeToolEvent;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.plugin.PluginHost;

/** Owns the host authority sequence around every tool invocation. */
public final class ToolExecutionBoundary {
    private final @NonNull String agentId;
    private final @NonNull UUID sessionId;
    private final @NonNull UUID userId;
    private final @NonNull ToolEngine tools;
    private final @NonNull Gateway gateway;
    private final @NonNull HitlRegistry hitl;
    private final @NonNull IngressDefense ingress;
    private final @NonNull Map<String, ScreenedToolInvocation> pending = new ConcurrentHashMap<>();
    private final @NonNull Map<ScreenedToolInvocation, Boolean> approved =
            new ConcurrentHashMap<>();

    /** Wires the screening, HITL and ingress-defense authorities for one agent's tool calls. */
    public ToolExecutionBoundary(
            @NonNull String agentId,
            @NonNull UUID sessionId,
            @NonNull UUID userId,
            @NonNull ToolEngine tools,
            @NonNull Gateway gateway,
            @NonNull HitlRegistry hitl,
            @NonNull IngressDefense ingress) {
        this.agentId = agentId;
        this.sessionId = sessionId;
        this.userId = userId;
        this.tools = tools;
        this.gateway = gateway;
        this.hitl = hitl;
        this.ingress = ingress;
        hitl.setSession(agentId, sessionId);
    }

    @NonNull ScreenedToolInvocation assess(
            @NonNull ToolCall call,
            @NonNull ToolDefinition definition,
            @NonNull String task,
            String thought,
            ActionContext step,
            @NonNull String requestId,
            BeforeToolEvent.@NonNull Decision hookDecision) {
        var invocation =
                new PluginHost.Invocation(
                        userId, sessionId.toString(), agentId, requestId, call.callId());
        var prepared = tools.prepare(call, definition, invocation);
        GatewayResult screened =
                gateway.screen(call, definition, task, thought, null, step, prepared);
        ApprovalDecision decision = hitl.decide(agentId, call, definition, screened, hookDecision);
        return new ScreenedToolInvocation(call, definition, decision, screened.executionPermit());
    }

    void register(
            @NonNull ScreenedToolInvocation screened,
            @NonNull List<VetoOption> offered,
            Danger danger,
            Relevance relevance) {
        String callId = screened.call.callId();
        if (pending.putIfAbsent(callId, screened) != null)
            throw new IllegalStateException("Tool approval is already registered: " + callId);
        try {
            hitl.register(
                    agentId,
                    callId,
                    screened.displayCall(),
                    screened.definition,
                    offered,
                    danger,
                    relevance,
                    screened.decision instanceof ApprovalDecision.Prompt prompt
                            ? prompt.scenario()
                            : VetoScenario.GENERIC);
        } catch (Throwable failure) {
            pending.remove(callId, screened);
            throw failure;
        }
    }

    long approvalSequence(@NonNull String callId) {
        return hitl.sequence(agentId, callId);
    }

    @NonNull InterceptResolution await(@NonNull String callId) {
        var screened = pending.get(callId);
        try {
            InterceptResolution resolution = hitl.await(agentId, callId);
            if (screened != null
                    && !resolution.isRefusal()
                    && resolution.option() != VetoOption.DECLINE_AND_CONTINUE) {
                if (screened.decision instanceof ApprovalDecision.Prompt prompt
                        && prompt.scenario() == VetoScenario.CREDENTIAL_IMPORT) {
                    var preparation = screened.permit.preparation();
                    if (preparation == null
                            || resolution.source() != InterceptResolution.Source.CLIENT_RESPONSE)
                        throw new SecurityException("Missing credential approval");
                    preparation.chooseImport(
                            switch (resolution.option()) {
                                case SAVE_TEMPORARY -> VaultAccess.ImportDecision.TEMPORARY;
                                case SAVE_PERMANENT -> VaultAccess.ImportDecision.PERMANENT;
                                case DECLINE_IMPORT -> VaultAccess.ImportDecision.DECLINE;
                                default ->
                                        throw new SecurityException(
                                                "Unexpected credential approval");
                            });
                }
                approved.put(
                        screened,
                        screened.definition.capability() != ToolCapability.WORKSPACE_READ
                                || resolution.maskObservation());
            }
            return resolution;
        } finally {
            pending.remove(callId);
        }
    }

    @NonNull AuthorizedToolInvocation authorize(@NonNull ScreenedToolInvocation screened) {
        if (screened.decision instanceof ApprovalDecision.AutoApprove) {
            return new AuthorizedToolInvocation(screened, true);
        }
        if (screened.decision instanceof ApprovalDecision.Prompt) {
            var maskObservation = approved.remove(screened);
            if (maskObservation != null)
                return new AuthorizedToolInvocation(screened, maskObservation);
        }
        throw new SecurityException("Tool invocation has not completed host authorization");
    }

    @NonNull ToolExecutionPermit revalidate(@NonNull AuthorizedToolInvocation authorized) {
        ScreenedToolInvocation screened = authorized.screened;
        return gateway.revalidateExecution(screened.call, screened.definition, screened.permit);
    }

    @NonNull String defend(
            @NonNull AuthorizedToolInvocation authorized,
            @NonNull ToolResult result,
            Function<@NonNull String, @Nullable String> protection) {
        ScreenedToolInvocation screened = authorized.screened;
        return ingress.maskAndFrame(
                screened.call,
                screened.definition,
                result,
                authorized.maskObservation,
                gateway.readHistory(),
                protection);
    }

    @NonNull ReadHistory readHistory() {
        return gateway.readHistory();
    }

    @NonNull Workspace workspace() {
        return gateway.workspace();
    }

    void locale(@NonNull Locale locale) {
        hitl.setLocale(agentId, locale);
    }

    void declineAll() {
        pending.clear();
        approved.clear();
        hitl.declineAll(agentId);
    }

    void clear() {
        pending.clear();
        approved.clear();
        hitl.clear(agentId);
    }

    /** Immutable host screening result; identity binds approval to this exact tool invocation. */
    static final class ScreenedToolInvocation {
        final @NonNull ToolCall call;
        final @NonNull ToolDefinition definition;
        final @NonNull ApprovalDecision decision;
        private final @NonNull ToolExecutionPermit permit;

        /**
         * Never forward untrusted selection text, metadata or provider state to an approval client.
         */
        @NonNull ToolCall displayCall() {
            var preparation = permit.preparation();
            if (preparation == null
                    || !(preparation.intent() instanceof ToolPreparation.CredentialIntent effect))
                return call;
            Map<@NonNull String, Object> safe = new LinkedHashMap<>();
            if (effect instanceof ToolPreparation.CredentialRead) {
                if (call.args().get("reference") instanceof String ref
                        && ref.matches("cred_[0-9a-f-]{36}")) safe.put("reference", ref);
            } else if (effect instanceof ToolPreparation.CredentialImport selection) {
                safe.put("startLine", selection.startLine());
                safe.put("endLine", selection.endLine());
                safe.put("startColumn", selection.startColumn());
                safe.put("endColumn", selection.endColumn());
            }
            return new ToolCall(call.toolName(), safe, call.callId());
        }

        private ScreenedToolInvocation(
                @NonNull ToolCall call,
                @NonNull ToolDefinition definition,
                @NonNull ApprovalDecision decision,
                @NonNull ToolExecutionPermit permit) {
            this.call = call;
            this.definition = definition;
            this.decision = decision;
            this.permit = permit;
        }
    }

    /**
     * Immutable authorization result produced only after host screening and any required approval.
     */
    static final class AuthorizedToolInvocation {
        private final @NonNull ScreenedToolInvocation screened;
        private final boolean maskObservation;

        private AuthorizedToolInvocation(
                @NonNull ScreenedToolInvocation screened, boolean maskObservation) {
            this.screened = screened;
            this.maskObservation = maskObservation;
        }
    }
}
