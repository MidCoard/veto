package top.focess.veto.agent.tool;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.Map;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.tool.ParamCategory;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.agent.tool.ToolDoc;
import top.focess.veto.api.agent.tool.ToolDocumentation;
import top.focess.veto.api.agent.tool.ToolResultFormat;

/**
 * Unified tool definition — the capability manifest element. Every tool exposes its name,
 * description, capability, default danger, and parameter schema through this single contract. The
 * Gateway reads these properties to select the security boundary and screen each call without
 * hard-coding per-tool-name logic.
 *
 * <p>Definition flavours describe how a tool executes, not where it came from:
 *
 * <ul>
 *   <li>{@link NativeToolDefinition} — an in-process tool backed by a Java record.
 *   <li>{@link AgentToolDefinition} — an engine-provided control/meta tool used directly inside the
 *       agent loop or workflows ({@code create_group}, {@code load_skill}).
 *   <li>{@link RemoteToolDefinition} — an out-of-process tool carrying a raw JSON Schema, executed
 *       through an MCP transport or a script plugin runtime.
 * </ul>
 *
 * <p>Origin is orthogonal data: {@link #provenance()} is non-null exactly when an installed plugin
 * contributed the definition, which makes it session-scoped and revision-pinned. There is no
 * plugin-specific definition subtype.
 */
public sealed interface ToolDefinition permits LocalToolDefinition, RemoteToolDefinition {

    /**
     * Plugin provenance, or null for a host-shipped tool. Independent of the security/effect
     * capability and of the execution flavour.
     */
    default Provenance provenance() {
        return null;
    }

    /** Registration provenance, independent of the security/effect capability. */
    default @NonNull String origin() {
        if (provenance() != null) {
            return "plugin";
        }
        return switch (this) {
            case NativeToolDefinition ignored -> "native";
            case AgentToolDefinition ignored -> "agent_loop";
            case RemoteToolDefinition ignored -> "external_mcp";
        };
    }

    @NonNull String name();

    @NonNull String description();

    /** The effect boundary this tool executes through. */
    @NonNull ToolCapability capability();

    /** The deterministic danger assigned before argument-, policy-, and model-aware escalation. */
    @NonNull Danger defaultDanger();

    /** Typed argument roles, available from local tool definitions. */
    default @NonNull Map<@NonNull String, @NonNull ParamCategory> paramHints() {
        return Map.of();
    }

    /** The JSON Schema describing this tool's argument object, as advertised to the model. */
    @NonNull JsonNode inputSchema();

    /** Successful result content encodings. Failure status is carried separately. */
    default @NonNull List<@NonNull ToolResultFormat> resultFormats() {
        return List.of(ToolResultFormat.JSON, ToolResultFormat.PLAINTEXT);
    }

    /**
     * Concrete usage examples (args-object strings) reflected from a {@link ToolDoc} on the tool's
     * implementation class; rendered under the tool entry by the prompt compiler. Empty by default.
     */
    default @NonNull List<@NonNull String> examples() {
        return List.of();
    }

    /**
     * Successful return-value examples reflected from a {@link ToolDoc} on the tool class. They are
     * independent of {@link #examples()} and never represent the failure channel. Empty by default.
     */
    default @NonNull List<@NonNull String> returnExamples() {
        return List.of();
    }

    /** Typed LLM-facing documentation sections. */
    default @NonNull ToolDocumentation documentation() {
        return ToolDocumentation.empty();
    }
}
