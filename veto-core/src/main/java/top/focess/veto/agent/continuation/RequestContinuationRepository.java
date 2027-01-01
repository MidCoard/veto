package top.focess.veto.agent.continuation;

import java.util.Optional;
import org.jspecify.annotations.NonNull;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

/**
 * Persistence for {@link RequestContinuationEntity}; checkpoint mutations lock their owning
 * session.
 */
public interface RequestContinuationRepository
        extends JpaRepository<RequestContinuationEntity, String> {
    /** Locks the owning row, including when the checkpoint itself does not exist yet. */
    @Query(value = "select id from sessions where id = :id for update", nativeQuery = true)
    @NonNull Optional<String> lockSession(@Param("id") @NonNull String id);

    /** Deletes every continuation row whose id starts with {@code prefix}. */
    void deleteByIdStartingWith(String prefix);
}
