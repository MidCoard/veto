package top.focess.veto.agent.workspace;

import java.nio.file.Path;
import org.jspecify.annotations.NonNull;
import top.focess.veto.security.HostPathInput;

/** One authorized filesystem root in a session workspace. */
public record WorkspaceRoot(@NonNull Path hostPath, @NonNull TrustMarker trust) {

    /** Resolves the host root through its existing filesystem ancestors. */
    public WorkspaceRoot {
        hostPath = HostPathInput.canonicalForCreation(hostPath, "workspace root");
    }

    /** Creates a root with its host path canonicalized. */
    public static @NonNull WorkspaceRoot of(@NonNull Path hostPath, @NonNull TrustMarker trust) {
        return new WorkspaceRoot(hostPath, trust);
    }
}
