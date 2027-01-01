package top.focess.veto.agent.tool;

import java.util.UUID;
import org.jspecify.annotations.NonNull;
import top.focess.veto.agent.drift.ReadHistory;
import top.focess.veto.agent.intercept.ToolExecutionPermit;
import top.focess.veto.api.llm.ToolResultPresentationMode;

/** Trusted host caller identity, authorization and request correlation. */
public record ToolCallContext(
        @NonNull String agentId,
        @NonNull UUID userId,
        UUID sessionId,
        @NonNull ToolResultPresentationMode toolResultPresentation,
        @NonNull ToolExecutionPermit executionPermit,
        String requestId,
        ReadHistory readHistory) {
    /** Creates a scope without workspace read tracking. */
    public ToolCallContext(
            @NonNull String agentId,
            @NonNull UUID userId,
            UUID sessionId,
            @NonNull ToolResultPresentationMode toolResultPresentation,
            @NonNull ToolExecutionPermit executionPermit,
            String requestId) {
        this(agentId, userId, sessionId, toolResultPresentation, executionPermit, requestId, null);
    }

    /** Convenience constructor with no request id (a non-correlated call). */
    public ToolCallContext(
            @NonNull String agentId,
            @NonNull UUID userId,
            UUID sessionId,
            @NonNull ToolResultPresentationMode toolResultPresentation,
            @NonNull ToolExecutionPermit executionPermit) {
        this(agentId, userId, sessionId, toolResultPresentation, executionPermit, null);
    }
}
