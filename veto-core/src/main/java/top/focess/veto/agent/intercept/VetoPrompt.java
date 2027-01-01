package top.focess.veto.agent.intercept;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.screening.Relevance;

/**
 * The core HITL veto event emitted by the agent loop (the veto emission seam, parallel to the
 * user-facing message seam). A transport subscribes via {@code AgentService.submit}'s veto sink and
 * renders a picker from this domain event, mapping it to its own wire type at the transport edge.
 * The agent parks in {@link HitlRegistry} until the user's reply resolves it.
 *
 * <p>{@code agentId} is the runner's agent id (the persona id) - the {@link HitlRegistry} key the
 * veto is parked under - so a transport can resolve the veto directly without a session-key lookup.
 *
 * @param agentId the agent (persona) id - the HitlRegistry key the veto is parked under
 * @param callId the tool-call id the veto is parked under
 * @param tool the tool name being approved/refused
 * @param scenario the {@link VetoScenario} (drives display + grouping)
 * @param options the offered options; the user's reply must be one of these
 * @param args the call's arguments (display-only - the user approves the actual call)
 * @param danger the screening danger level (null when no screening produced it); transports warn
 *     the user prominently when it is DANGEROUS/CRITICAL
 */
public record VetoPrompt(
        @NonNull String agentId,
        @NonNull String callId,
        @NonNull String tool,
        @NonNull VetoScenario scenario,
        @NonNull List<VetoOption> options,
        @NonNull Map<String, Object> args,
        Danger danger,
        Relevance relevance,
        long seq) {
    /** Compact constructor: defensive copies + null-safe args. */
    public VetoPrompt {
        options = HitlRegistry.offeredOptions(options, danger);
        args = scenario == VetoScenario.CREDENTIAL_IMPORT ? coordinates(args) : Map.copyOf(args);
    }

    /** The only data that an import prompt may carry over either transport. */
    static @NonNull Map<@NonNull String, Object> coordinates(@NonNull Map<String, Object> input) {
        Map<@NonNull String, Object> safe = new LinkedHashMap<>();
        for (var field : List.of("startLine", "endLine", "startColumn", "endColumn")) {
            if (input.get(field) instanceof Integer position && position > 0)
                safe.put(field, position);
        }
        return Map.copyOf(safe);
    }
}
