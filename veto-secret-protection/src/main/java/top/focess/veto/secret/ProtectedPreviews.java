package top.focess.veto.secret;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.plugin.Scope;

/** Matches a numbered file preview to its completed capture, without retaining source text. */
final class ProtectedPreviews {
    private record Key(Scope.@NonNull AgentScope owner, @NonNull String call) {}

    private final @NonNull LinkedHashMap<Key, List<byte[]>> captures = new LinkedHashMap<>();

    synchronized void record(
            Scope.@NonNull AgentScope owner, @NonNull String call, @NonNull String text) {
        var key = new Key(owner, call);
        captures.remove(key);
        if (call.isBlank() || text.length() > 65536) return;
        var hashes = new ArrayList<byte[]>();
        var digest = sha256();
        int number = 1;
        for (var line : text.lines().limit(5000).toList()) {
            hashes.add(digest.digest((number++ + ": " + line).getBytes(StandardCharsets.UTF_8)));
        }
        if (captures.size() >= 16) captures.pollFirstEntry();
        captures.put(key, hashes);
    }

    synchronized boolean consume(
            Scope.@NonNull AgentScope owner, @NonNull String call, @NonNull String text) {
        var lines = captures.remove(new Key(owner, call));
        if (lines == null
                || text.isEmpty()
                || !text.endsWith("\n")
                || text.contains("\r")
                || text.length() > 100000) return false;
        int colon = text.indexOf(':');
        if (colon < 1 || colon > 4) return false;
        int index;
        try {
            index = Integer.parseInt(text.substring(0, colon)) - 1;
        } catch (NumberFormatException ignored) {
            return false;
        }
        var digest = sha256();
        for (var line : text.lines().toList()) {
            if (index < 0
                    || index >= lines.size()
                    || !MessageDigest.isEqual(
                            lines.get(index++),
                            digest.digest(line.getBytes(StandardCharsets.UTF_8)))) return false;
        }
        return true;
    }

    synchronized void discard(Scope.@NonNull AgentScope owner) {
        captures.keySet().removeIf(key -> key.owner().equals(owner));
    }

    synchronized void discardUser(@NonNull UUID userId) {
        captures.keySet().removeIf(key -> key.owner().userId().equals(userId));
    }

    private static @NonNull MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException(error);
        }
    }
}
