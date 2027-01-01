package top.focess.veto.builtin.skills;

import com.fasterxml.jackson.dataformat.yaml.YAMLMapper;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Comparator;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.tool.ToolErrorCode;
import top.focess.veto.api.agent.tool.ToolErrors;
import top.focess.veto.api.plugin.PluginContext;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.storage.PluginStorage;
import top.focess.veto.api.resources.CatalogueAccess;
import top.focess.veto.api.resources.CatalogueTree;

/** Builtin owns skill selection, discovery and durable integrity anchors. */
public final class SkillRuntime implements AutoCloseable {
    private final CatalogueAccess resources;
    private final PluginStorage storage;
    private final PluginHost host;
    private final @NonNull String projectDirectory;
    private static final int MAX_CATALOGUES = 64;
    private static final System.@NonNull Logger log =
            System.getLogger("top.focess.veto.builtin.skills.SkillRuntime");
    private final @NonNull LinkedHashMap<String, Map<String, Selection>> catalogues =
            new LinkedHashMap<>();

    private record Selection(@NonNull String identity, @NonNull String rawHash) {}

    private record Catalogue(@NonNull Map<String, Skill> skills, @NonNull Set<String> collisions) {}

    private volatile boolean closed;
    private static final @NonNull YAMLMapper YAML = new YAMLMapper();

    /** Resolves catalogue, storage and host services and reads the skills directory setting. */
    public SkillRuntime(
            @NonNull PluginContext context, JsonValue.@NonNull ObjectValue configuration) {
        resources = context.service(CatalogueAccess.class).orElse(null);
        storage = context.service(PluginStorage.class).orElse(null);
        host = context.service(PluginHost.class).orElse(null);
        var configured = configuration.values().get("skills-project-directory");
        projectDirectory =
                configured instanceof JsonValue.StringValue value && !value.value().isBlank()
                        ? value.value()
                        : ".veto/skills";
    }

    /** Returns the workspace skill catalogue, sorted by name. */
    public @NonNull List<CatalogueItem> catalogue(@NonNull CatalogueTree workspace) {
        if (closed || resources == null || storage == null) return List.of();
        var snapshot = scan(workspace);
        Map<String, Selection> presented = new LinkedHashMap<>();
        snapshot.skills()
                .forEach(
                        (name, skill) ->
                                presented.put(
                                        name, new Selection(skill.identity(), skill.rawHash())));
        synchronized (catalogues) {
            if (closed) return List.of();
            catalogues.putLast(workspace.identity(), Map.copyOf(presented));
            if (catalogues.size() > MAX_CATALOGUES) catalogues.pollFirstEntry();
        }
        return snapshot.skills().values().stream()
                .sorted(Comparator.comparing(Skill::name))
                .map(skill -> new CatalogueItem(skill.name(), skill.description()))
                .toList();
    }

    private @NonNull Catalogue scan(@NonNull CatalogueTree workspace) {
        Map<String, Skill> result = new LinkedHashMap<>();
        Set<String> collisions = new HashSet<>();
        if (resources != null)
            resources
                    .shared("personal")
                    .ifPresent(tree -> read(tree, "", "PERSONAL", result, collisions));
        read(workspace, projectDirectory, "PROJECT", result, collisions);
        for (String name : collisions) {
            result.remove(name);
            log.log(
                    System.Logger.Level.WARNING,
                    "Duplicate skill name {0}. Rename or remove a duplicate before loading.",
                    name.replaceAll("\\p{Cntrl}", "?"));
        }
        return new Catalogue(Map.copyOf(result), Set.copyOf(collisions));
    }

    private void read(
            @NonNull CatalogueTree tree,
            @NonNull String directory,
            @NonNull String source,
            @NonNull Map<String, Skill> result,
            @NonNull Set<String> collisions) {
        try {
            for (var file : tree.files(directory, "SKILL.md")) {
                var parsed = parse(file.identity(), file.read(), source);
                parsed.ifPresent(
                        skill -> {
                            if (result.putIfAbsent(skill.name(), skill) != null)
                                collisions.add(skill.name());
                        });
            }
        } catch (Exception failure) {
            // A failed project scan cannot silently advertise personal fallbacks.
            throw new IllegalStateException("Skill catalogue cannot be read", failure);
        }
    }

    /** Validates skill identity and integrity anchors, returning its instructions when trusted. */
    public @NonNull Optional<String> load(@NonNull String name) {
        if (closed || resources == null || host == null || storage == null)
            throw new SecurityException("Skills are unavailable");
        host.invocation("load_skill");
        var workspace = resources.workspace();
        Map<String, Selection> advertised;
        synchronized (catalogues) {
            advertised = catalogues.get(workspace.identity());
        }
        var fresh = scan(workspace);
        if (fresh.collisions().contains(name))
            return ToolErrors.failure(
                    ToolErrorCode.VALIDATION.SKILL_NAME_CONFLICT,
                    "Multiple skills are named '"
                            + name
                            + "'. Rename or remove the duplicate before loading.");
        var selected = fresh.skills().get(name);
        if (selected == null || advertised == null) return Optional.empty();
        var expected = advertised.get(name);
        if (expected == null
                || !expected.identity().equals(selected.identity())
                || !expected.rawHash().equals(selected.rawHash())) return Optional.empty();
        var store = storage.application();
        String key = "skills/hash/" + selected.identity();
        var anchor = store.get(key);
        if (anchor.isPresent()) {
            if (!(anchor.get().document().value() instanceof JsonValue.StringValue value)
                    || !value.value().equals(selected.bodyHash())) return Optional.empty();
        } else {
            try {
                store.put(
                        key,
                        null,
                        new PluginStorage.Document(
                                1, new JsonValue.StringValue(selected.bodyHash())));
            } catch (PluginStorage.Conflict concurrent) {
                var saved = store.get(key);
                if (saved.isEmpty()
                        || !(saved.get().document().value() instanceof JsonValue.StringValue value)
                        || !value.value().equals(selected.bodyHash())) return Optional.empty();
            }
        }
        return Optional.of(selected.body());
    }

    static @NonNull Optional<Skill> parse(
            @NonNull String identity, @NonNull String text, @NonNull String source) {
        try {
            String[] parts = text.split("(?m)^---$", 3);
            if (parts.length < 3) return Optional.empty();
            var metadata = YAML.readTree(parts[1]);
            if (metadata == null
                    || !metadata.path("name").isTextual()
                    || !metadata.path("description").isTextual()) return Optional.empty();
            String name = metadata.path("name").asText();
            if (name.isBlank()) return Optional.empty();
            String instructions = parts[2].trim();
            return Optional.of(
                    new Skill(
                            identity,
                            name,
                            metadata.path("description").asText(),
                            instructions,
                            source,
                            hash(text),
                            hash(instructions)));
        } catch (Exception malformed) {
            return Optional.empty();
        }
    }

    /** Returns the hex SHA-256 hash of the given text. */
    public static @NonNull String hash(@NonNull String text) {
        try {
            return HexFormat.of()
                    .formatHex(
                            MessageDigest.getInstance("SHA-256")
                                    .digest(text.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    /** Closes the runtime and discards cached catalogues. */
    public void close() {
        closed = true;
        synchronized (catalogues) {
            catalogues.clear();
        }
    }

    /** An advertised skill name and description. */
    public record CatalogueItem(@NonNull String name, @NonNull String description) {}

    record Skill(
            @NonNull String identity,
            @NonNull String name,
            @NonNull String description,
            @NonNull String body,
            @NonNull String source,
            @NonNull String rawHash,
            @NonNull String bodyHash) {}
}
