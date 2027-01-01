package top.focess.veto.agent.continuation;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.context.annotation.Import;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;

@DataJpaTest(showSql = false)
@Import(RequestContinuationStore.class)
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class RequestContinuationConcurrencyTest {
    private final @NonNull RequestContinuationStore store;
    private final @NonNull SessionRepository sessions;

    @Autowired
    RequestContinuationConcurrencyTest(
            @NonNull RequestContinuationStore store, @NonNull SessionRepository sessions) {
        this.store = store;
        this.sessions = sessions;
    }

    @Test
    void concurrentFirstSavesPreserveBothBudgetMaxima() throws Exception {
        var session =
                UUID.fromString(
                        sessions.saveAndFlush(
                                        new SessionEntity(
                                                UUID.randomUUID(), "concurrent-checkpoint"))
                                .getId());
        var start = new CountDownLatch(1);
        try (var workers = Executors.newFixedThreadPool(2)) {
            var first = workers.submit(() -> saveAfter(start, session, 10, 12));
            var second = workers.submit(() -> saveAfter(start, session, 3, -1));
            start.countDown();
            first.get(10, TimeUnit.SECONDS);
            second.get(10, TimeUnit.SECONDS);
            var checkpoint = store.load(session, "agent", "request").orElseThrow();
            assertEquals(10, checkpoint.consumedCalls());
            assertEquals(Long.valueOf(-1), checkpoint.grantedCalls());
        } finally {
            store.deleteSession(session.toString());
            sessions.deleteById(session.toString());
        }
        assertThrows(
                IllegalStateException.class,
                () -> store.save(session, "agent", "request", "task", 1));
    }

    private Void saveAfter(
            @NonNull CountDownLatch start, @NonNull UUID session, long calls, long grant)
            throws InterruptedException {
        assertTrue(start.await(5, TimeUnit.SECONDS));
        store.save(session, "agent", "request", "task", calls, grant);
        return null;
    }
}
