package top.focess.veto.agent.workspace;

import java.util.Arrays;
import java.util.List;
import org.jspecify.annotations.NonNull;

/** Meaning of the stored session workspace roots. */
public enum WorkspaceBinding {
    DEFAULT,
    UNMOUNTED,
    EXPLICIT;

    /** Null and older whitespace bindings use the default. An empty binding is unmounted. */
    public static @NonNull WorkspaceBinding of(String roots) {
        if (roots == null) return DEFAULT;
        if (roots.isEmpty()) return UNMOUNTED;
        return roots.isBlank() ? DEFAULT : EXPLICIT;
    }

    /** Decodes the persisted CSV of explicit roots. */
    public static @NonNull List<@NonNull String> explicitRoots(String roots) {
        if (roots == null) return List.of();
        return Arrays.stream(roots.split(","))
                .map(String::trim)
                .filter(root -> !root.isEmpty())
                .toList();
    }
}
