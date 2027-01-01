package top.focess.veto.model;

import static org.junit.jupiter.api.Assertions.*;

import java.util.List;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import top.focess.veto.vault.TestUsers;

@DataJpaTest
@SuppressWarnings("initialization.field.uninitialized")
class SessionRepositoryTest {

    @Autowired @NonNull SessionRepository repo;

    @Test
    void resolvesSameNameSessionsOnlyByExactIdAndOwner() {
        var first = repo.save(new SessionEntity(TestUsers.ALICE, "coder", "/one"));
        var second = repo.save(new SessionEntity(TestUsers.ALICE, "coder", "/two"));

        List<SessionEntity> owned = repo.findByUserId(TestUsers.ALICE);
        assertEquals(2, owned.size());
        assertEquals(first, repo.findByIdAndUserId(first.getId(), TestUsers.ALICE).orElseThrow());
        assertEquals(second, repo.findByIdAndUserId(second.getId(), TestUsers.ALICE).orElseThrow());
        assertTrue(repo.findByIdAndUserId(first.getId(), TestUsers.BOB).isEmpty());
    }
}
