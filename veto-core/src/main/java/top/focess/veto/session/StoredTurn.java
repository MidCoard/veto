package top.focess.veto.session;

import java.util.LinkedHashMap;
import java.util.Map;
import org.jspecify.annotations.NonNull;

/** The canonical representation of a persisted turn shared by replay and inspection. */
record StoredTurn(@NonNull String type, @NonNull Map<String, Object> payload) {
    static @NonNull StoredTurn normalize(
            @NonNull String storedType, @NonNull Map<String, Object> payload) {
        return switch (storedType) {
            case "SYSTEM_PROMPT" -> {
                Map<String, Object> canonical = new LinkedHashMap<>(payload);
                Object content = canonical.remove("content");
                if (content != null) canonical.putIfAbsent("system_prompt", content);
                yield new StoredTurn("AGENT_INIT", canonical);
            }
            case "RECALL" -> new StoredTurn("REWIND", payload);
            default -> new StoredTurn(storedType, payload);
        };
    }
}
