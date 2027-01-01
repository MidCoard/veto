package top.focess.veto.api.plugin.contract;

import org.jspecify.annotations.NonNull;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.plugin.Scope;

/** A veto before publication or dispatch. Acceptance never grants authority to execute. */
@FunctionalInterface
public interface ToolCallPolicy {
    /** Trusted native registration metadata. Absent for remote and unresolved tools. */
    record Registration(@NonNull Class<?> implementation, @NonNull Class<?> arguments) {}

    /** Checks an immutable proposal. A failure or false stops the whole batch. */
    boolean allows(
            Scope.@NonNull AgentScope owner, @NonNull ToolCall call, Registration registration);
}
