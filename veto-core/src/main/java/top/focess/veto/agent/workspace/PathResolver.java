package top.focess.veto.agent.workspace;

import java.nio.file.Path;
import java.util.List;
import org.jspecify.annotations.NonNull;
import top.focess.veto.security.HostPathInput;

/**
 * Resolves agent paths to host paths (VIRTUAL: virtual-under-`/` by root prefix; REAL: canonicalize
 * + find containing root) and identifies which root (or out-of-scope). Does NOT classify danger —
 * that's the Gateway's responsibility. This only answers "which root, or out-of-scope."
 *
 * <p><b>Traversal safety:</b> after resolving a host path lexically, it is canonicalized and then
 * re-classified against the roots. Canonicalization resolves symlinks in the <i>existing prefix</i>
 * of the path (the common write/create case targets a non-existent file through a
 * possibly-symlinked directory): {@code toRealPath()} the path itself when it exists, else walk up
 * to the deepest existing ancestor, {@code toRealPath()} <i>that</i> (resolving outward symlinks
 * the whole-path call could not), and re-append the non-existent tail. A {@code ..} or symlink
 * chain that escapes its root thus resolves to a host outside the roots and is reported {@code
 * outOfScope} — the real path's class decides, no special-casing.
 */
public class PathResolver {

    private final @NonNull List<@NonNull WorkspaceRoot> roots;
    private final @NonNull PathMode pathMode;
    private final int currentRootIndex;

    /** Creates a resolver over {@code roots} with {@code currentRootIndex} as operational root. */
    public PathResolver(
            @NonNull List<@NonNull WorkspaceRoot> roots,
            @NonNull PathMode pathMode,
            int currentRootIndex) {
        this.roots = roots;
        this.pathMode = pathMode;
        this.currentRootIndex = currentRootIndex;
    }

    /** Resolves an agent path to a host path + which root, or out-of-scope. */
    public @NonNull Resolution resolveToHost(@NonNull String agentPath) {
        if (roots.isEmpty() || agentPath.isBlank()) {
            return Resolution.outOfScope(null);
        }
        try {
            return pathMode == PathMode.VIRTUAL
                    ? resolveVirtual(agentPath)
                    : resolveReal(agentPath);
        } catch (IllegalArgumentException | SecurityException unavailable) {
            return Resolution.outOfScope(null);
        }
    }

    /** The current operational root's host path (for relative-path resolution). */
    public @NonNull Path operationalRoot() {
        if (roots.isEmpty()) throw new IllegalStateException("No workspace is mounted");
        return roots.get(currentRootIndex).hostPath();
    }

    private @NonNull Resolution resolveVirtual(@NonNull String agentPath) {
        if (agentPath.startsWith("/")) {
            // absolute virtual: /{rootDirName}/...
            int slash = agentPath.indexOf('/', 1);
            String firstSegment =
                    slash > 0 ? agentPath.substring(1, slash) : agentPath.substring(1);
            for (int i = 0; i < roots.size(); i++) {
                String name = rootName(i);
                if (name.equals(firstSegment)) {
                    String remainder = slash > 0 ? agentPath.substring(slash + 1) : "";
                    Path host = roots.get(i).hostPath().resolve(remainder).normalize();
                    // Canonicalize (.. + symlink traversal) and re-classify against the matched
                    // root: a virtual path that traverses out of its own root escapes the
                    // workspace.
                    return classifyAgainstRoot(
                            HostPathInput.canonicalForCreation(host, "agent path"), i);
                }
            }
            return Resolution.outOfScope(null);
        }
        // relative → operational root
        Path host = operationalRoot().resolve(agentPath).normalize();
        return classifyAgainstRoot(
                HostPathInput.canonicalForCreation(host, "agent path"), currentRootIndex);
    }

    private @NonNull Resolution resolveReal(@NonNull String agentPath) {
        Path candidate = HostPathInput.canonicalForCreation(Path.of(agentPath), "agent path");
        for (int i = 0; i < roots.size(); i++) {
            Path rootHost = roots.get(i).hostPath();
            if (candidate.startsWith(rootHost)) {
                return new Resolution(candidate, i, true);
            }
        }
        return Resolution.outOfScope(candidate);
    }

    /**
     * Re-classifies an already-canonicalized host path against the matched root {@code i}
     * (VIRTUAL). If it still lands under {@code roots[i]} after canonicalization it is in-scope;
     * otherwise the canonical path traversed out of the workspace → out-of-scope (the real path's
     * class decides, no special-casing).
     */
    private @NonNull Resolution classifyAgainstRoot(@NonNull Path canonical, int i) {
        if (canonical.startsWith(roots.get(i).hostPath())) {
            return new Resolution(canonical, i, true);
        }
        return Resolution.outOfScope(canonical);
    }

    private @NonNull String rootName(int i) {
        Path name = roots.get(i).hostPath().getFileName();
        return name == null ? "" : name.toString();
    }
}
