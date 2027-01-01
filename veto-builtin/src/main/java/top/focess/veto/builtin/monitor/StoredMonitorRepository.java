package top.focess.veto.builtin.monitor;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.plugin.PluginScope;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.storage.PluginStorage;
import top.focess.veto.api.plugin.storage.PluginStorage.Document;
import top.focess.veto.api.plugin.storage.PluginStorage.Entry;
import top.focess.veto.api.plugin.storage.PluginStorage.Store;

/**
 * Monitor aggregates use session stores; optional payload chunks remain feature-owned.
 *
 * <p>The repository monitor serializes session discovery, cached entry revisions and all reads and
 * writes, including host storage calls. MonitorService normally acquires its state monitor before
 * this repository monitor; direct stored-record reads acquire only the repository monitor. Storage
 * callbacks must not wait for another thread to enter the service or repository. The monitor
 * protects local caches; storage compare-and-set revisions remain the durable conflict boundary.
 */
public final class StoredMonitorRepository implements MonitorRepository {

    private final @NonNull PluginStorage storage;
    private final @NonNull ObjectMapper mapper = new ObjectMapper();
    private final @NonNull Map<@NonNull String, @NonNull Store> sessions = new HashMap<>();
    private final @NonNull Map<@NonNull String, @NonNull StoredMonitorRecord> known =
            new HashMap<>();

    /** Creates the repository over the plugin storage backend. */
    public StoredMonitorRepository(@NonNull PluginStorage storage) {
        this.storage = storage;
    }

    private void discover() {
        sessions.clear();
        String cursor = null;
        do {
            var page = storage.scopes(PluginScope.SESSION, cursor, 100);
            for (var grant : page.entries())
                if (grant.scope() instanceof Scope.SessionScope session)
                    sessions.put(
                            session.session(),
                            storage.session(new PluginStorage.Grant<>(grant.token(), session)));
            cursor = page.cursor();
        } while (cursor != null);
    }

    @Override
    public synchronized @NonNull List<@NonNull MonitorEntity> findAll() {
        discover();
        known.clear();
        List<MonitorEntity> result = new ArrayList<>();
        for (Store store : sessions.values()) {
            String cursor = null;
            do {
                var page = store.list("monitor/", cursor, 100);
                for (Entry entry : page.entries()) {
                    String id = entry.key().substring("monitor/".length());
                    var value = read(store, entry);
                    known.put(id, new StoredMonitorRecord(store, value.entry()));
                    result.add(new MonitorEntity(id, value.payload()));
                }
                cursor = page.cursor();
            } while (cursor != null);
        }
        return result;
    }

    synchronized void sessionDeleted(@NonNull String session) {
        var store = sessions.remove(session);
        if (store != null) known.values().removeIf(record -> record.store() == store);
    }

    private @NonNull Store store(@NonNull String session) {
        Store store = sessions.get(session);
        if (store == null) {
            discover();
            store = sessions.get(session);
        }
        if (store == null)
            throw new SecurityException("Monitor session is unavailable to this plugin");
        return store;
    }

    @Override
    public synchronized @NonNull MonitorEntity save(@NonNull MonitorEntity value) {
        String session;
        try {
            var tree = mapper.readTree(value.getPayload());
            if (tree == null || !tree.path("id").asText().equals(value.getId()))
                throw new IllegalArgumentException("Invalid monitor identity");
            session = tree.path("sessionId").asText();
        } catch (Exception failure) {
            throw new IllegalArgumentException("Invalid monitor document", failure);
        }
        Store store = store(session);
        StoredMonitorRecord previous = known.get(value.getId());
        Entry entry = write(store, value, previous == null ? null : previous.entry().revision());
        known.put(value.getId(), new StoredMonitorRecord(store, entry));
        if (previous != null) discardChunks(store, previous.entry());
        return value;
    }

    private @NonNull Entry write(
            @NonNull Store store, @NonNull MonitorEntity value, String expected) {
        List<Entry> chunks = new ArrayList<>();
        try {
            JsonValue document;
            String payload = value.getPayload();
            if (payload.length() <= 32000) document = new JsonValue.StringValue(payload);
            else {
                String prefix = "payload/" + value.getId() + "/" + UUID.randomUUID() + "/";
                List<JsonValue> keys = new ArrayList<>();
                for (int offset = 0, index = 0;
                        offset < payload.length();
                        offset += 32000, index++) {
                    Entry chunk =
                            store.put(
                                    prefix + index,
                                    null,
                                    new Document(
                                            1,
                                            new JsonValue.StringValue(
                                                    payload.substring(
                                                            offset,
                                                            Math.min(
                                                                    payload.length(),
                                                                    offset + 32000)))));
                    chunks.add(chunk);
                    keys.add(new JsonValue.StringValue(chunk.key()));
                }
                document = new JsonValue.ArrayValue(keys);
            }
            return store.put("monitor/" + value.getId(), expected, new Document(1, document));
        } catch (RuntimeException failure) {
            for (Entry chunk : chunks) {
                try {
                    store.delete(chunk.key(), chunk.revision());
                } catch (RuntimeException cleanup) {
                    failure.addSuppressed(cleanup);
                }
            }
            throw failure;
        }
    }

    private @NonNull StoredMonitorPayload read(@NonNull Store store, @NonNull Entry initial) {
        Entry entry = initial;
        for (int attempt = 0; attempt < 4; attempt++) {
            try {
                return new StoredMonitorPayload(entry, payload(store, entry));
            } catch (IllegalStateException failure) {
                Entry latest = store.get(entry.key()).orElseThrow(() -> failure);
                if (latest.revision().equals(entry.revision())) throw failure;
                entry = latest;
            }
        }
        throw new PluginStorage.Conflict();
    }

    private void discardChunks(@NonNull Store store, @NonNull Entry entry) {
        if (!(entry.document().value() instanceof JsonValue.ArrayValue parts)) return;
        for (JsonValue part : parts.values()) {
            if (part instanceof JsonValue.StringValue key) {
                try {
                    store.get(key.value())
                            .ifPresent(chunk -> store.delete(key.value(), chunk.revision()));
                } catch (RuntimeException ignored) {
                    // A cleanup race never turns an already committed aggregate into a failed
                    // write.
                    // Session deletion also removes any retained chunks.
                }
            }
        }
    }

    private @NonNull String payload(@NonNull Store store, @NonNull Entry entry) {
        if (entry.document().schemaVersion() != 1)
            throw new IllegalStateException("Unsupported monitor storage version");
        if (entry.document().value() instanceof JsonValue.StringValue value) return value.value();
        if (!(entry.document().value() instanceof JsonValue.ArrayValue parts))
            throw new IllegalStateException("Invalid monitor payload index");
        StringBuilder text = new StringBuilder();
        for (JsonValue part : parts.values()) {
            if (!(part instanceof JsonValue.StringValue key))
                throw new IllegalStateException("Invalid monitor payload chunk key");
            Entry chunk =
                    store.get(key.value())
                            .orElseThrow(
                                    () ->
                                            new IllegalStateException(
                                                    "Missing monitor payload chunk"));
            if (chunk.document().schemaVersion() != 1
                    || !(chunk.document().value() instanceof JsonValue.StringValue value))
                throw new IllegalStateException("Invalid monitor payload chunk");
            text.append(value.value());
        }
        return text.toString();
    }

    /** An authorized monitor store and the exact persisted record revision. */
    private record StoredMonitorRecord(@NonNull Store store, @NonNull Entry entry) {}

    /** Stored monitor entry paired with its serialized value for ordered publication. */
    private record StoredMonitorPayload(@NonNull Entry entry, @NonNull String payload) {}
}
