package top.focess.veto.builtin.memory;

import jakarta.persistence.LockModeType;
import java.util.List;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

/** Spring Data JPA repository for {@link MemoryEntity} — the DB-backed memory store. */
@Repository
public interface MemoryRepository extends JpaRepository<MemoryEntity, String> {

    /** Find a user's memories of the given tiers, ordered by recency. */
    @Query(
            "SELECT m FROM MemoryEntity m WHERE m.userId = :userId AND m.tier IN :tiers ORDER BY m.createdAt DESC")
    @NonNull List<MemoryEntity> findByUserIdAndTierIn(
            @Param("userId") @NonNull UUID userId, @Param("tiers") @NonNull List<String> tiers);

    /** Locks the current session memory through promotion in the caller's transaction. */
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query(
            "SELECT m FROM MemoryEntity m WHERE m.id = :id AND m.userId = :userId AND m.tier = 'SESSION'")
    MemoryEntity lockSessionMemory(
            @Param("id") @NonNull String id, @Param("userId") @NonNull UUID userId);

    /** Find a session's LTM rows. */
    @NonNull List<MemoryEntity> findBySessionId(String sessionId);

    void deleteByUserId(@NonNull UUID userId);

    void deleteByUserIdAndSessionId(@NonNull UUID userId, @NonNull String sessionId);
}
