package top.focess.veto.controller;

import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;
import top.focess.veto.i18n.Msg;
import top.focess.veto.session.SessionService;
import top.focess.veto.vault.CurrentUser;
import top.focess.veto.vault.KeysteadVault;
import top.focess.veto.vault.UserRegistry;

/** Enforces request-scoped authentication and administrator authorization. */
@Component
public class RequestAuthorization {

    private final @NonNull UserRegistry users;

    /** Creates the authorizer using the user registry's admin check. */
    public RequestAuthorization(@NonNull UserRegistry users) {
        this.users = users;
    }

    /** Returns the request-scoped UUID, or throws 401 if the request is unauthenticated. */
    public @NonNull UUID requireUserId() {
        UUID userId = CurrentUser.id();
        if (userId == null || users.findByUserId(userId).isEmpty()) {
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "Authentication required");
        }
        return userId;
    }

    /** Requires the request's authenticated account to have an unlocked vault. */
    public static @NonNull UUID requireUserId(@NonNull KeysteadVault vault) {
        UUID userId = vault.currentUser();
        if (userId == null) {
            throw new ResponseStatusException(
                    HttpStatus.UNAUTHORIZED, Msg.get("error.auth.notAuthenticated"));
        }
        return userId;
    }

    /** Requires an authenticated administrator; throws 401 or 403 otherwise. */
    public void requireAdmin() {
        UUID userId = requireUserId();
        if (!isAdmin(userId)) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "Administrator role required");
        }
    }

    boolean isAdmin(@NonNull UUID userId) {
        return users.isAdmin(userId);
    }

    /**
     * Resolves the primary agent id of a session owned by the current vault user; throws 401 when
     * unauthenticated or 404 when the session is unknown.
     */
    public static @NonNull String requireAgentId(
            @NonNull String sessionId,
            @NonNull SessionService sessions,
            @NonNull KeysteadVault vault) {
        return sessions.primaryAgentIdFor(sessionId, requireUserId(vault))
                .orElseThrow(
                        () ->
                                new ResponseStatusException(
                                        HttpStatus.NOT_FOUND,
                                        Msg.get("error.session.notFound", sessionId)));
    }
}
