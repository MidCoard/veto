package top.focess.veto.training;

import static org.junit.jupiter.api.Assertions.*;

import java.io.IOException;
import java.lang.reflect.Proxy;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;

class TrainingProcessTest {
    @Test
    void comparesDeadlinesAcrossNanoTimeWrap() {
        long deadline = Long.MIN_VALUE + 1;
        assertFalse(TrainingProcess.deadlineReached(Long.MAX_VALUE, deadline));
        assertFalse(TrainingProcess.deadlineReached(Long.MIN_VALUE, deadline));
        assertTrue(TrainingProcess.deadlineReached(deadline, deadline));
        assertTrue(TrainingProcess.deadlineReached(Long.MIN_VALUE, Long.MAX_VALUE));
    }

    @Test
    void retiredDescendantDoesNotWaitForExitNotification() throws Exception {
        TrainingProcess.awaitRetirement(handle(() -> false), System.nanoTime());
    }

    @Test
    void liveDescendantMustActuallyRetireBeforeDeadline() {
        var error =
                assertThrows(
                        IOException.class,
                        () ->
                                TrainingProcess.awaitRetirement(
                                        handle(() -> true), System.nanoTime()));
        assertEquals("Training descendant did not retire: 42", error.getMessage());
    }

    @Test
    void observesRetirementWithoutRequiringExitNotification() throws Exception {
        var calls = new AtomicInteger();
        TrainingProcess.awaitRetirement(
                handle(() -> calls.getAndIncrement() == 0),
                System.nanoTime() + TimeUnit.SECONDS.toNanos(1));
        assertTrue(calls.get() >= 2);
    }

    @Test
    void cancellationDoesNotSkipRetirementOrLoseInterrupt() throws Exception {
        var checks = new AtomicInteger();
        Thread.currentThread().interrupt();
        try {
            TrainingProcess.awaitRetirement(
                    handle(() -> checks.getAndIncrement() < 2),
                    System.nanoTime() + TimeUnit.SECONDS.toNanos(1));
            assertTrue(checks.get() >= 3);
        } finally {
            assertTrue(Thread.interrupted());
        }
    }

    private static @NonNull ProcessHandle handle(@NonNull BooleanSupplier alive) {
        return (ProcessHandle)
                Proxy.newProxyInstance(
                        ProcessHandle.class.getClassLoader(),
                        new Class<?>[] {ProcessHandle.class},
                        (proxy, method, arguments) ->
                                switch (method.getName()) {
                                    case "isAlive" -> alive.getAsBoolean();
                                    case "pid" -> 42L;
                                    case "onExit" ->
                                            throw new AssertionError(
                                                    "Exit notification is not retirement evidence");
                                    default ->
                                            throw new UnsupportedOperationException(
                                                    method.getName());
                                });
    }
}
