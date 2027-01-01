package top.focess.veto.agent.screening;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.Map;
import java.util.Objects;
import org.jspecify.annotations.NonNull;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import top.focess.veto.agent.tool.NativeToolDefinition;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.screening.Relevance;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.llm.ToolCall;

/** Offline raw-prompt export using the exact production screening prompt path. */
public final class ScreeningSftTool {
    private static final @NonNull ObjectMapper MAPPER = new ObjectMapper();
    private static final @NonNull Logger log =
            LoggerFactory.getLogger("top.focess.veto.agent.screening.ScreeningSftTool");
    private static final long LIMIT = 20_000_000;

    private ScreeningSftTool() {}

    /** Refuses to replace existing data; writes only compiled prompts and existing targets. */
    public static void main(String @NonNull [] args) throws Exception {
        if (args.length != 2) throw new IllegalArgumentException("input output");
        export(Path.of(args[0]), Path.of(args[1]), Path.of(System.getProperty("java.io.tmpdir")));
    }

    static void export(@NonNull Path source, @NonNull Path output, @NonNull Path scratch)
            throws Exception {
        if (Files.exists(output)) throw new IllegalArgumentException("Output already exists");
        if (Files.size(source) > LIMIT) throw new IllegalArgumentException("Input exceeds 20 MB");
        Files.createDirectories(scratch);
        var temporary = Files.createTempFile(scratch, "screening-", ".jsonl");
        try {
            long bytes = 0;
            int count = 0;
            var ids = new HashSet<String>();
            try (var reader = Files.newBufferedReader(source);
                    var writer = Files.newBufferedWriter(temporary)) {
                String line;
                while ((line = reader.readLine()) != null) {
                    if (line.isBlank()) continue;
                    if (++count > 2000) throw new IllegalArgumentException("Too many annotations");
                    var row = Objects.requireNonNull(MAPPER.readTree(line));
                    var id = text(row, "id");
                    if (id.isBlank() || !ids.add(id))
                        throw new IllegalArgumentException("Missing or duplicate annotation ID");
                    var result = MAPPER.createObjectNode();
                    result.put("id", id);
                    result.put("task", "screening");
                    result.put("scenarioGroup", text(row, "scenarioGroup"));
                    result.put("instruction", compile(row));
                    result.put("output", text(row, "output"));
                    var serialized = MAPPER.writeValueAsString(result) + "\n";
                    bytes += serialized.getBytes(StandardCharsets.UTF_8).length;
                    if (bytes > LIMIT) throw new IllegalArgumentException("Export exceeds 20 MB");
                    writer.write(serialized);
                }
            }
            if (count == 0) throw new IllegalArgumentException("Empty annotations");
            var parent = output.toAbsolutePath().getParent();
            if (parent != null) Files.createDirectories(parent);
            Files.move(temporary, output);
        } catch (Throwable failure) {
            try {
                if (Files.deleteIfExists(temporary))
                    log.debug("Removed incomplete screening export");
            } catch (Throwable cleanup) {
                failure.addSuppressed(cleanup);
            }
            throw failure;
        }
    }

    // Generated enum methods inherit nullable package defaults; the checker needs refinement.
    @SuppressWarnings("ConstantValue")
    static @NonNull String compile(@NonNull JsonNode row) throws Exception {
        if (!text(row, "task").equals("screening"))
            throw new IllegalArgumentException("Expected screening annotations");
        var target = Objects.requireNonNull(MAPPER.readTree(text(row, "output")));
        if (!target.isObject() || target.size() != 3 || !target.has("reason"))
            throw new IllegalArgumentException("Invalid screening target");
        var relevance = Relevance.valueOf(text(target, "relevance"));
        var targetDanger = Danger.valueOf(text(target, "danger"));
        if (relevance == null || targetDanger == null)
            throw new IllegalArgumentException("Missing screening labels");
        log.debug(
                "Compiling target labels {} / {} with reason length {}",
                relevance,
                targetDanger,
                text(target, "reason").length());
        var candidate = row.path("candidate");
        if (!candidate.isObject() || candidate.size() != 4)
            throw new IllegalArgumentException("Expected runtime candidate fields");
        var tool = candidate.path("tool");
        if (!tool.isObject() || tool.size() != 5 || !tool.path("arguments").isObject())
            throw new IllegalArgumentException("Expected runtime tool fields");
        var capability = ToolCapability.valueOf(text(tool, "capability"));
        var danger = Danger.valueOf(text(tool, "default_danger"));
        if (capability == null || danger == null)
            throw new IllegalArgumentException("Missing tool policy");
        var definition =
                new NativeToolDefinition(
                        text(tool, "name"),
                        text(tool, "description"),
                        capability,
                        danger,
                        false,
                        Object.class,
                        Object.class,
                        Map.of());
        var arguments =
                Objects.requireNonNull(
                        MAPPER.convertValue(
                                tool.path("arguments"),
                                new TypeReference<Map<@NonNull String, Object>>() {}));
        return LocalSlmScreeningProvider.buildPrompt(
                new ToolCall(definition.name(), arguments),
                definition,
                text(candidate, "active_user_task"),
                text(candidate, "agent_thought"),
                text(candidate, "execution_context"));
    }

    private static @NonNull String text(@NonNull JsonNode node, @NonNull String field) {
        var value = node.path(field);
        if (!value.isTextual()) throw new IllegalArgumentException("Expected text field: " + field);
        return value.asText();
    }
}
