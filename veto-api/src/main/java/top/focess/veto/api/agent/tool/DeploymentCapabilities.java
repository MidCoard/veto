package top.focess.veto.api.agent.tool;

import java.util.Set;
import org.jspecify.annotations.NonNull;

/** Read-only deployment ceiling. Session selection, roles and execution grants still apply. */
public record DeploymentCapabilities(@NonNull Set<@NonNull ToolCapability> allowed) {
    public DeploymentCapabilities {
        allowed = Set.copyOf(allowed);
    }

    /** Returns whether an effect can be offered at this deployment. */
    public boolean allows(@NonNull ToolCapability capability) {
        return allowed.contains(capability);
    }

    /** Whether sessions require a host workspace. */
    public boolean requiresWorkspace() {
        return allowed.stream().anyMatch(ToolCapability::requiresWorkspace);
    }
}
