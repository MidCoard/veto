package top.focess.veto.agent.drift;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.util.Optional;
import java.util.concurrent.ConcurrentHashMap;
import org.jspecify.annotations.NonNull;
import top.focess.veto.agent.intercept.Gateway;

/**
 * Records the state of every file the agent reads during a session; the {@link Gateway} consults it
 * on every write to detect external modifications. Lazy, demand-driven: record on read, compare at
 * write, invalidate after a successful write. No snapshot-on-pause, no scan-on-resume.
 *
 * <p>Per-agent and per-session, keyed by the canonical host path so aliases share a snapshot.
 */
public class ReadHistory {

    private final @NonNull ConcurrentHashMap<String, Snapshot> history = new ConcurrentHashMap<>();

    /** A recorded file state at read time. */
    public record Snapshot(
            @NonNull String path,
            long fileSize,
            @NonNull Instant lastModified,
            @NonNull String sha256Hash) {}

    /** Called by the sandbox wrapper after every file read. */
    public void record(
            @NonNull String path, long size, @NonNull Instant mtime, @NonNull String hash) {
        history.put(path, new Snapshot(path, size, mtime, hash));
    }

    /** Called by the Gateway before every file write. */
    public @NonNull Optional<Snapshot> lookup(@NonNull String path) {
        return Optional.ofNullable(history.get(path));
    }

    /** Called when the agent successfully writes — the recorded snapshot is now stale. */
    public void invalidate(@NonNull String path) {
        history.remove(path);
    }

    /** Number of recorded reads (for diagnostics / escape messages). */
    public int size() {
        return history.size();
    }

    /** Creates a digest for workspace read and revalidation snapshots. */
    public static @NonNull MessageDigest digest() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException failure) {
            throw new IllegalStateException("SHA-256 is unavailable", failure);
        }
    }
}
