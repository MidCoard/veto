package top.focess.veto.api.credentials;

import java.util.Optional;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.plugin.Scope;

/** Supplies a disposable copy of a live, unimported value only to the host's credential lease. */
@FunctionalInterface
public interface TemporaryCredentialSource {
    /** The host owns and wipes the returned buffer. Unknown or retired references return empty. */
    @NonNull Optional<char @NonNull []> copy(
            Scope.@NonNull AgentScope owner, @NonNull String reference, @NonNull String service);
}
