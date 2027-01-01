package top.focess.veto.training;

import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.List;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.function.Consumer;
import org.jspecify.annotations.NonNull;

/** Owns one Python child and its output reader until both have retired. */
final class TrainingProcess {
    private TrainingProcess() {}

    static void run(
            @NonNull List<@NonNull String> command,
            @NonNull Path workingDirectory,
            long deadline,
            @NonNull Consumer<@NonNull String> output)
            throws IOException, InterruptedException {
        if (Thread.interrupted())
            throw new InterruptedException("Training cancelled before launch");
        if (deadlineReached(System.nanoTime(), deadline))
            throw new IOException("Training deadline exceeded");
        var builder =
                new ProcessBuilder(command)
                        .directory(workingDirectory.toFile())
                        .redirectErrorStream(true);
        builder.environment().put("PYTHONDONTWRITEBYTECODE", "1");
        var process = builder.start();
        var drain =
                new FutureTask<Void>(
                        () -> {
                            try (var reader =
                                    new InputStreamReader(
                                            process.getInputStream(), StandardCharsets.UTF_8)) {
                                var line = new StringBuilder();
                                int value;
                                while ((value = reader.read()) != -1) {
                                    if (value == '\n' || value == '\r') {
                                        if (!line.isEmpty()) output.accept(line.toString());
                                        line.setLength(0);
                                    } else {
                                        if (line.length() >= 65536)
                                            throw new IOException(
                                                    "Training output line exceeds 65536 characters");
                                        line.append((char) value);
                                    }
                                }
                                if (!line.isEmpty()) output.accept(line.toString());
                            }
                            return null;
                        });
        var readerThread = Thread.ofVirtual().name("model-training-output").start(drain);
        var descendants = new HashSet<@NonNull ProcessHandle>();
        Throwable failure = null;
        try {
            while (process.isAlive()) {
                descendants.removeIf(child -> !child.isAlive());
                descendants.addAll(process.descendants().toList());
                if (process.waitFor(100, TimeUnit.MILLISECONDS)) break;
                if (drain.isDone()) drain.get();
                if (deadlineReached(System.nanoTime(), deadline))
                    throw new IOException("Training deadline exceeded");
            }
            drain.get(Math.max(0, deadline - System.nanoTime()), TimeUnit.NANOSECONDS);
            if (process.exitValue() != 0)
                throw new IOException(
                        "Training subprocess exited with code " + process.exitValue());
        } catch (ExecutionException | TimeoutException e) {
            var error = new IOException("Training output failed or timed out", e);
            failure = error;
            throw error;
        } catch (Throwable e) {
            failure = e;
            throw e;
        } finally {
            boolean interrupted = Thread.interrupted() || failure instanceof InterruptedException;
            try {
                Throwable retirementFailure = null;
                try {
                    descendants.addAll(process.descendants().toList());
                    boolean refused = false;
                    for (var child : descendants) {
                        if (child.isAlive() && !child.destroyForcibly() && child.isAlive())
                            refused = true;
                    }
                    var retired = process.isAlive() ? process.destroyForcibly() : process;
                    long retirementDeadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
                    // Wait on the child process itself so Windows releases its working directory.
                    while (true) {
                        try {
                            if (!retired.waitFor(
                                    Math.max(0, retirementDeadline - System.nanoTime()),
                                    TimeUnit.NANOSECONDS))
                                throw new IOException("Training subprocess did not retire");
                            break;
                        } catch (InterruptedException again) {
                            interrupted = true;
                        }
                    }
                    if (refused)
                        throw new IOException("A training descendant could not be stopped");
                    for (var child : descendants) awaitRetirement(child, retirementDeadline);
                } catch (Throwable e) {
                    retirementFailure = e;
                    throw e;
                } finally {
                    try {
                        drain.cancel(true);
                        readerThread.interrupt();
                        process.getInputStream().close();
                        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(1);
                        while (readerThread.isAlive()
                                && !deadlineReached(System.nanoTime(), until)) {
                            try {
                                readerThread.join(10);
                            } catch (InterruptedException again) {
                                interrupted = true;
                            }
                        }
                        if (readerThread.isAlive())
                            throw new IOException("Training output reader did not retire");
                    } catch (Throwable cleanup) {
                        if (retirementFailure != null) retirementFailure.addSuppressed(cleanup);
                        else throw cleanup;
                    }
                }
            } catch (Throwable cleanup) {
                if (failure != null) failure.addSuppressed(cleanup);
                else throw cleanup;
            } finally {
                if (interrupted) Thread.currentThread().interrupt();
            }
        }
    }

    static void awaitRetirement(@NonNull ProcessHandle child, long deadline) throws IOException {
        // A dead process can still have a pending onExit notification (JDK contract).
        // Ownership ends when the process is gone, not when that notification runs.
        boolean interrupted = false;
        try {
            while (child.isAlive()) {
                if (deadlineReached(System.nanoTime(), deadline))
                    throw new IOException("Training descendant did not retire: " + child.pid());
                try {
                    Thread.sleep(10);
                } catch (InterruptedException again) {
                    interrupted = true;
                }
            }
        } finally {
            if (interrupted) Thread.currentThread().interrupt();
        }
    }

    static boolean deadlineReached(long now, long deadline) {
        return deadline - now <= 0;
    }
}
