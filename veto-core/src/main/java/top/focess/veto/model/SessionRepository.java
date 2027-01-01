package top.focess.veto.model;

import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.jspecify.annotations.Nullable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

/** Spring Data JPA access to {@link SessionEntity} (per-user conversation sessions). */
@Repository
public interface SessionRepository extends JpaRepository<SessionEntity, String> {

    /** All sessions owned by {@code userId}. */
    @NonNull List<SessionEntity> findByUserId(@NonNull UUID userId);

    /** Distinct mounted bindings owned by other users. Null denotes the configured default. */
    @Query(
            """
            select distinct s.workspaceRoots from SessionEntity s
            where s.userId <> :userId and (s.workspaceRoots is null or s.workspaceRoots <> '')
            """)
    @NonNull List<@Nullable String> findMountedWorkspaceBindingsExcept(
            @Param("userId") @NonNull UUID userId);

    /**
     * The user's most-recently-active session (max lastActiveAt); used to auto-resume on reconnect.
     */
    @NonNull Optional<SessionEntity> findFirstByUserIdOrderByLastActiveAtDesc(@NonNull UUID userId);

    /** Finds one exact conversation owned by this account. */
    @NonNull Optional<SessionEntity> findByIdAndUserId(@NonNull String id, @NonNull UUID userId);

    /**
     * Returns the user's session whose {@code name} and {@code workspaceRoots} both match exactly
     * (case-sensitive, byte-exact CSV string). Used by {@code createSession} to enforce that two
     * sessions with the same name may exist in different workspaces but not in the same one — the
     * SQL {@code =} on a nullable column treats NULL and a concrete value as distinct, so legacy
     * rows with {@code workspace_roots = NULL} do not collide with new rows bound to a concrete
     * workspace.
     *
     * <p>A DB-level unique constraint on {@code (userId, name, workspace_roots)} would be the
     * defense-in-depth complement; it is not added here because JPA's {@code ddl-auto=update} does
     * not introduce new constraints on an existing table, so it would require a hand-written
     * migration. SessionService serializes creation through transaction completion on a single
     * backend host.
     */
    @NonNull Optional<SessionEntity> findByUserIdAndNameAndWorkspaceRoots(
            @NonNull UUID userId, @NonNull String name, @NonNull String workspaceRoots);

    /** Bulk-delete every session owned by {@code userId} (used by user-deletion cascade). */
    void deleteByUserId(@NonNull UUID userId);
}
