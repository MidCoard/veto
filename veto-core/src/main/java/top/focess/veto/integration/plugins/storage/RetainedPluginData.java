package top.focess.veto.integration.plugins.storage;

import jakarta.persistence.EntityManager;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import top.focess.veto.api.plugin.PluginScope;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.plugin.runtime.ManagedPlugin;
import top.focess.veto.plugin.runtime.ScriptPlugin;

/** Host-owned, read-only view of opaque plugin records, independent of plugin decoders. */
@Service
public class RetainedPluginData {
    /** Whether the plugin identified by a stored record is currently installed and usable. */
    public enum Presence {
        ACTIVE,
        INACTIVE,
        ABSENT
    }

    /** The host preserves the payload but does not claim to understand its plugin schema. */
    public enum Interpretation {
        OPAQUE
    }

    /** Metadata visible without exporting the document body. */
    public record Metadata(
            @NonNull String id,
            @NonNull String pluginId,
            String installedPluginId,
            @NonNull PluginScope kind,
            @NonNull String scopeId,
            @NonNull String key,
            @NonNull String revision,
            int schemaVersion,
            int payloadBytes,
            @NonNull Presence presence,
            @NonNull Interpretation interpretation) {}

    /** One bounded page ordered by durable record identity. */
    public record Page(@NonNull List<@NonNull Metadata> entries, String nextCursor) {
        public Page {
            entries = List.copyOf(entries);
        }
    }

    /** Explicit export envelope; payload is the exact stored JSON text, never host-decoded. */
    public record Export(@NonNull Metadata metadata, @NonNull String payload) {}

    private final @NonNull EntityManager database;
    private final @NonNull PluginManager plugins;

    /** Creates the host-managed read-only inventory. */
    public RetainedPluginData(@NonNull EntityManager database, @NonNull PluginManager plugins) {
        this.database = database;
        this.plugins = plugins;
    }

    /** Lists only metadata from one scope kind; application records require an administrator. */
    @Transactional(readOnly = true)
    public @NonNull Page list(
            @NonNull UUID userId,
            boolean admin,
            @NonNull PluginScope kind,
            String pluginId,
            String after,
            int limit) {
        if (kind == PluginScope.AGENT)
            throw new IllegalArgumentException("Agent-scoped storage is not available");
        if (kind == PluginScope.APPLICATION && !admin)
            throw new SecurityException("Administrator role required");
        if (limit < 1 || limit > 100) throw new IllegalArgumentException("Limit must be 1 to 100");
        String query =
                "select r from PluginRecord r where r.kind = :kind and r.id > :after"
                        + userClause(kind)
                        + (pluginId == null ? "" : " and r.plugin = :plugin")
                        + " order by r.id";
        var selection =
                database.createQuery(query, PluginRecord.class)
                        .setParameter("kind", kind.name())
                        .setParameter("after", after == null ? "" : after)
                        .setMaxResults(limit + 1);
        if (kind != PluginScope.APPLICATION) selection.setParameter("userId", userId);
        if (pluginId != null) selection.setParameter("plugin", pluginId);
        List<PluginRecord> rows = selection.getResultList();
        int count = Math.min(limit, rows.size());
        List<Metadata> entries = rows.subList(0, count).stream().map(this::metadata).toList();
        return new Page(entries, rows.size() > limit ? rows.get(count - 1).id : null);
    }

    /**
     * Exports exactly one authorized stored document; missing and unauthorized IDs both produce an
     * empty result.
     */
    @Transactional(readOnly = true)
    public @NonNull Optional<@NonNull Export> export(
            @NonNull UUID userId, boolean admin, @NonNull String id) {
        PluginRecord row = database.find(PluginRecord.class, id);
        if (row == null) return Optional.empty();
        PluginScope kind;
        try {
            kind = PluginScope.valueOf(row.kind);
        } catch (IllegalArgumentException invalid) {
            return Optional.empty();
        }
        if (kind == PluginScope.AGENT) return Optional.empty();
        if (kind == PluginScope.APPLICATION) {
            if (!admin) return Optional.empty();
        } else if (row.user == null
                || !userId.equals(row.user.getUserId())
                || (kind == PluginScope.SESSION
                        && (row.session == null || !userId.equals(row.session.getUserId())))) {
            return Optional.empty();
        }
        return Optional.of(new Export(metadata(row), row.payload));
    }

    private static @NonNull String userClause(@NonNull PluginScope kind) {
        return switch (kind) {
            case APPLICATION -> "";
            case USER -> " and r.user.userId = :userId";
            case SESSION -> " and r.user.userId = :userId and r.session.userId = :userId";
            case AGENT -> throw new IllegalArgumentException("Agent-scoped storage is unavailable");
        };
    }

    // WHY: Checker needs the enum guard; the queried plugin handle remains manager-owned.
    @SuppressWarnings({"ConstantValue", "resource"})
    private @NonNull Metadata metadata(@NonNull PluginRecord row) {
        PluginScope kind = PluginScope.valueOf(row.kind);
        if (kind == null) throw new IllegalStateException("Unknown plugin record kind");
        var registry = plugins.registry();
        String canonical = registry.canonicalId(row.plugin);
        ManagedPlugin installed;
        try {
            installed = registry.plugin(canonical);
        } catch (IllegalArgumentException missing) {
            installed = null;
        }
        Presence presence =
                installed == null
                        ? registry.declined().stream()
                                                .anyMatch(plugin -> plugin.id().equals(canonical))
                                        || registry.disabled().stream()
                                                .anyMatch(plugin -> plugin.id().equals(canonical))
                                ? Presence.INACTIVE
                                : Presence.ABSENT
                        : installed.state() == PluginState.ACTIVE
                                        && (!(installed.implementation()
                                                        instanceof ScriptPlugin script)
                                                || script.active())
                                ? Presence.ACTIVE
                                : Presence.INACTIVE;
        return new Metadata(
                row.id,
                row.plugin,
                installed == null ? null : installed.identity().id(),
                kind,
                row.scope,
                row.key,
                row.revision,
                row.schemaVersion,
                row.payload.getBytes(StandardCharsets.UTF_8).length,
                presence,
                Interpretation.OPAQUE);
    }
}
