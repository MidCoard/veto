package top.focess.veto.builtin.process;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.time.Duration;
import java.time.Instant;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Predicate;
import java.util.function.Supplier;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.process.ProcessHost;
import top.focess.veto.api.util.ByteBoundedQueue;
import top.focess.veto.api.util.RecentHistory;
import top.focess.veto.api.util.Resources;

/**
 * Volatile builtin task state. The host alone starts and authorizes process effects.
 *
 * <p>Tool and lifecycle callers overlap virtual output/input workers. The registry monitor protects
 * startup admission and lifecycle snapshots while host startups and exit waits run outside it.
 * Per-task line and input monitors protect bounded buffers. The task monitor orders observer
 * notifications for that task. Callbacks must not wait for the task's own drainer. Lifecycle
 * admission supplies revocation for user and session cleanup.
 */
public final class BackgroundTasks implements AutoCloseable {
    private static final int MAX_LINES = 5000;
    private static final int MAX_LINE_BYTES = 65536;
    private static final int MAX_INPUT_BYTES = 65536;
    private static final int MAX_QUEUED_BYTES = 262144;

    /** Why a background task terminated. */
    public enum ExitCause {
        NATURAL,
        AGENT_STOP,
        USER_STOP,
        AUTO_KILL,
        SHUTDOWN
    }

    /** Kind of task lifecycle change reported to a {@link TaskObserver}. */
    public enum Change {
        STARTED,
        EXITED,
        REMOVED
    }

    /** Observer of task lifecycle changes. */
    public interface TaskObserver {
        /** Called when a task starts, exits or is removed. */
        void changed(
                Scope.@NonNull AgentScope scope,
                @NonNull TaskInfo info,
                @NonNull ExitCause cause,
                @NonNull Change change);

        /** Informs the observer that the task can no longer emit lifecycle events. */
        default void retired(Scope.@NonNull AgentScope scope, @NonNull UUID id) {}
    }

    /** A resolved task with its running process and stdin availability. */
    public record Target(
            @NonNull TaskInfo info, ProcessHost.@NonNull Running process, boolean stdinAvailable) {}

    /** Outcome of a stop-or-remove request: applied status plus final task info. */
    public record Action(@NonNull String status, @NonNull TaskInfo task) {}

    /** A character-offset slice of task output, with total size and continuation offset. */
    public record TextPage(@NonNull String text, int total, Integer nextOffset) {}

    private final @NonNull Supplier<@NonNull ProcessHost> host;
    private final @NonNull ConcurrentHashMap<String, BackgroundTask> tasks =
            new ConcurrentHashMap<>();
    private final @NonNull AtomicLong ids = new AtomicLong();
    private volatile TaskObserver observer;
    private boolean closed;
    private final @NonNull Set<PendingStart> starts = new HashSet<>();

    /** Creates the registry, pulling approved processes from the given host supplier. */
    public BackgroundTasks(@NonNull Supplier<@NonNull ProcessHost> host) {
        this.host = host;
    }

    /** Registers the lifecycle observer. */
    public void observer(@NonNull TaskObserver observer) {
        this.observer = observer;
    }

    /** Starts an approved process without holding the task registry during host startup. */
    public @NonNull TaskInfo start(Scope.@NonNull AgentScope scope) {
        var start = new PendingStart(scope);
        synchronized (this) {
            if (closed) throw new IllegalStateException("Process tasks are closed");
            starts.add(start);
        }
        try {
            var process = host.get().startApproved();
            try {
                if (!scope.equals(process.invocation().scope()))
                    throw new SecurityException("Process start scope changed");
                var task = new BackgroundTask("bg-" + ids.incrementAndGet(), scope, process);
                synchronized (task) {
                    synchronized (this) {
                        if (closed || start.revoked)
                            throw new IllegalStateException("Process start was revoked");
                        tasks.put(task.id, task);
                        starts.remove(start);
                    }
                    try {
                        changed(task, Change.STARTED);
                        Thread.startVirtualThread(() -> drain(task));
                    } catch (Throwable failure) {
                        tasks.remove(task.id, task);
                        throw failure;
                    }
                }
                return task.info();
            } catch (Throwable failure) {
                Resources.closeOnFailure(process::close, failure);
                throw failure;
            }
        } finally {
            synchronized (this) {
                starts.remove(start);
            }
        }
    }

    /** Returns the scoped tasks, alive first. */
    public @NonNull List<TaskInfo> list(Scope.@NonNull AgentScope scope) {
        return tasks.values().stream()
                .filter(task -> task.scope.equals(scope))
                .map(BackgroundTask::info)
                .sorted(
                        Comparator.comparing(TaskInfo::alive)
                                .reversed()
                                .thenComparing(TaskInfo::startedAt)
                                .thenComparing(TaskInfo::taskId))
                .toList();
    }

    /** Resolves an owned task for input or control; empty when unknown. */
    public @NonNull Optional<Target> target(Scope.@NonNull AgentScope scope, @NonNull String id) {
        BackgroundTask task = owned(scope, id);
        if (task == null) return Optional.empty();
        synchronized (task.inputLock) {
            return Optional.of(
                    new Target(task.info(), task.process, !task.stdinClosed && !task.closeQueued));
        }
    }

    /** Returns the current info of an owned task; empty when unknown. */
    public @NonNull Optional<TaskInfo> status(Scope.@NonNull AgentScope scope, @NonNull String id) {
        return Optional.ofNullable(owned(scope, id)).map(BackgroundTask::info);
    }

    /** Blocks until the task output drains and the process exits. */
    public @NonNull Optional<TaskInfo> awaitExit(
            Scope.@NonNull AgentScope scope, @NonNull String id) throws InterruptedException {
        BackgroundTask task = owned(scope, id);
        if (task == null) return Optional.empty();
        task.drained.await();
        if (task.alive) throw new IllegalStateException("Task termination could not be confirmed");
        return Optional.of(task.info());
    }

    /** Returns the last {@code lines} lines of task output; empty when unknown. */
    public @NonNull Optional<String> output(
            Scope.@NonNull AgentScope scope, @NonNull String id, int lines) {
        BackgroundTask task = owned(scope, id);
        if (task == null) return Optional.empty();
        synchronized (task.lines) {
            var retained = task.lines.snapshot();
            return Optional.of(
                    String.join(
                            "\n",
                            retained.stream()
                                    .skip(Math.max(0, retained.size() - Math.max(1, lines)))
                                    .toList()));
        }
    }

    /** Returns one character-offset page of output for the exact task instance. */
    public @NonNull TextPage outputPage(
            Scope.@NonNull AgentScope scope,
            @NonNull String id,
            @NonNull UUID instance,
            int offset,
            int limit) {
        BackgroundTask task = require(scope, id, instance);
        synchronized (task.lines) {
            var lines = task.lines.snapshot();
            int total =
                    lines.stream().mapToInt(String::length).sum() + Math.max(0, lines.size() - 1);
            int start = Math.min(Math.max(0, offset), total);
            int end = Math.min(total, start + Math.min(8192, Math.max(2, limit)));
            var text = new StringBuilder();
            int position = 0;
            for (String line : lines) {
                if (position > 0) {
                    if (position - 1 >= start && position - 1 < end) text.append('\n');
                }
                int from = Math.max(0, start - position),
                        to = Math.min(line.length(), end - position);
                if (to > from) text.append(line, from, to);
                position += line.length() + 1;
                if (position > end) break;
            }
            if (!text.isEmpty()
                    && end < total
                    && Character.isHighSurrogate(text.charAt(text.length() - 1))) {
                text.setLength(text.length() - 1);
                end--;
            }
            return new TextPage(text.toString(), total, end < total ? end : null);
        }
    }

    /** Returns the recorded stdin write failures of an owned task. */
    public @NonNull List<@NonNull String> inputFailures(
            Scope.@NonNull AgentScope scope, @NonNull String id) {
        BackgroundTask task = owned(scope, id);
        if (task == null) return List.of();
        synchronized (task.inputLock) {
            return task.failures.snapshot();
        }
    }

    /** Validates and enqueues the host-prepared stdin write for an owned task. */
    public @NonNull InputResult enqueueApprovedInput(
            Scope.@NonNull AgentScope scope, @NonNull String id) {
        BackgroundTask task = owned(scope, id);
        if (task == null) return InputResult.failure(InputStatus.TASK_NOT_FOUND);
        synchronized (task.inputLock) {
            if (!task.alive) return InputResult.failure(InputStatus.TASK_NOT_RUNNING);
            if (task.stdinClosed || task.closeQueued)
                return InputResult.failure(InputStatus.STDIN_CLOSED);
            var write = host.get().prepareInput(task.process);
            int bytes = write.byteCount();
            if (bytes < 0 || bytes > MAX_INPUT_BYTES)
                return InputResult.failure(InputStatus.INPUT_TOO_LARGE);
            if (!task.input.offer(write, bytes))
                return InputResult.failure(InputStatus.INPUT_QUEUE_FULL);
            task.closeQueued |= write.closeStdin();
            if (!task.writing) {
                task.writing = true;
                Thread.startVirtualThread(() -> writeInput(task));
            }
            return new InputResult(InputStatus.QUEUED, bytes, write.closeStdin());
        }
    }

    /** Requests task termination with the given cause; empty when unknown. */
    public @NonNull Optional<TaskInfo> stop(
            Scope.@NonNull AgentScope scope, @NonNull String id, @NonNull ExitCause cause) {
        BackgroundTask task = owned(scope, id);
        if (task == null) return Optional.empty();
        requestStop(task, cause);
        return Optional.of(task.info());
    }

    /** Stops a running task or removes an exited one; fails on a stale instance. */
    // Removal must wait for the exact instance's exit notification to complete.
    @SuppressWarnings("SynchronizationOnLocalVariableOrMethodParameter")
    public @NonNull Action stopOrRemove(
            Scope.@NonNull AgentScope scope, @NonNull String id, @NonNull UUID instance) {
        BackgroundTask task = require(scope, id, instance);
        if (task.alive) {
            requestStop(task, ExitCause.USER_STOP);
            TaskInfo info = task.info();
            return new Action(info.alive() ? "stop_requested" : "stopped", info);
        }
        synchronized (task) {
            if (!tasks.remove(id, task))
                throw new IllegalArgumentException("Task is no longer available");
            changed(task, Change.REMOVED);
            retired(task);
            return new Action("removed", task.info());
        }
    }

    /** Returns info for the exact task instance; fails when no longer available. */
    public @NonNull TaskInfo exact(
            Scope.@NonNull AgentScope scope, @NonNull String id, @NonNull UUID instance) {
        return require(scope, id, instance).info();
    }

    private BackgroundTask owned(Scope.@NonNull AgentScope scope, @NonNull String id) {
        BackgroundTask task = tasks.get(id);
        return task != null && task.scope.equals(scope) ? task : null;
    }

    private @NonNull BackgroundTask require(
            Scope.@NonNull AgentScope scope, @NonNull String id, @NonNull UUID instance) {
        BackgroundTask task = owned(scope, id);
        if (task == null || !task.process.id().equals(instance))
            throw new IllegalArgumentException("Task is no longer available");
        return task;
    }

    private void drain(@NonNull BackgroundTask task) {
        try (var input = new BufferedInputStream(task.process.output())) {
            var line = new ByteArrayOutputStream();
            boolean skipLf = false, truncated = false;
            int value;
            while ((value = input.read()) != -1) {
                if (skipLf) {
                    skipLf = false;
                    if (value == '\n') continue;
                }
                if (value == '\r' || value == '\n') {
                    emit(task, line, truncated);
                    truncated = false;
                    skipLf = value == '\r';
                } else if (line.size() < MAX_LINE_BYTES) line.write(value);
                else truncated = true;
            }
            if (line.size() != 0) emit(task, line, truncated);
        } catch (IOException ignored) {
            // Pipe closure is not evidence of process termination; confirm below.
        } finally {
            try {
                task.process.waitFor();
                finish(task);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            } finally {
                task.drained.countDown();
            }
        }
    }

    private void emit(
            @NonNull BackgroundTask task, @NonNull ByteArrayOutputStream bytes, boolean truncated) {
        String line = AnsiEscapes.strip(SubprocessOutput.decode(bytes.toByteArray()));
        if (truncated) line += " [line truncated at " + MAX_LINE_BYTES + " bytes]";
        synchronized (task.lines) {
            task.lines.add(line);
        }
        bytes.reset();
    }

    private void writeInput(@NonNull BackgroundTask task) {
        while (true) {
            ProcessHost.InputWrite write;
            synchronized (task.inputLock) {
                write = task.input.poll();
                if (write == null) {
                    task.writing = false;
                    return;
                }
            }
            try {
                write.write();
                if (write.closeStdin())
                    synchronized (task.inputLock) {
                        task.stdinClosed = true;
                    }
            } catch (Throwable error) {
                synchronized (task.inputLock) {
                    task.stdinClosed = true;
                    task.input.clear();
                    task.writing = false;
                    task.failures.add(
                            "Approved stdin delivery failed; the task input stream is closed.");
                }
                return;
            }
        }
    }

    // BackgroundTask instances are registry-owned; the parameter is the stable shared exit-state
    // monitor.
    @SuppressWarnings("SynchronizationOnLocalVariableOrMethodParameter")
    private void finish(@NonNull BackgroundTask task) {
        synchronized (task) {
            if (!task.alive || task.process.isAlive()) return;
            task.exitCode = task.process.exitValue();
            task.finished = Instant.now();
            task.alive = false;
            if (task.process.timedOut()) task.cause = ExitCause.AUTO_KILL;
            changed(task, Change.EXITED);
        }
    }

    private boolean requestStop(@NonNull BackgroundTask task, @NonNull ExitCause cause) {
        if (!task.alive) return true;
        task.cause = cause;
        task.process.close();
        try {
            if (task.process.awaitExit(Duration.ofSeconds(2))) finish(task);
            return !task.alive;
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(
                    "Interrupted while awaiting process termination", interrupted);
        }
    }

    private void changed(@NonNull BackgroundTask task, @NonNull Change change) {
        var target = observer;
        if (target != null) {
            try {
                target.changed(task.scope, task.info(), task.cause, change);
            } catch (RuntimeException ignored) {
                // Notification failure must not abandon a live process or its output drainer.
            }
        }
    }

    private void retired(@NonNull BackgroundTask task) {
        var target = observer;
        if (target != null) target.retired(task.scope, task.process.id());
    }

    // A completed task can still be publishing its final notification.
    @SuppressWarnings("SynchronizationOnLocalVariableOrMethodParameter")
    private void stopMatching(@NonNull Predicate<Scope.@NonNull AgentScope> matching) {
        List<BackgroundTask> snapshot;
        synchronized (this) {
            for (PendingStart start : starts) {
                if (matching.test(start.scope)) start.revoked = true;
            }
            snapshot = List.copyOf(tasks.values());
        }
        RuntimeException failure = null;
        for (BackgroundTask task : snapshot)
            if (matching.test(task.scope)) {
                try {
                    if (!requestStop(task, ExitCause.SHUTDOWN))
                        throw new IllegalStateException("Process termination still pending");
                    synchronized (task) {
                        if (tasks.remove(task.id, task)) retired(task);
                    }
                } catch (RuntimeException error) {
                    if (failure == null) failure = error;
                    else failure.addSuppressed(error);
                }
            }
        if (failure != null) throw failure;
    }

    /** Stops every task owned by the terminated agent. */
    public void onAgentTerminated(Scope.@NonNull AgentScope scope) {
        stopMatching(scope::equals);
    }

    /** Stops every task running in the deleted session. */
    public void onSessionDeleted(Scope.@NonNull SessionScope scope) {
        stopMatching(agent -> agent.sessionScope().equals(scope));
    }

    /** Stops every task owned by the closed userId. */
    public void onUserLogout(Scope.@NonNull UserScope scope) {
        stopMatching(agent -> agent.userScope().equals(scope));
    }

    @Override
    public void close() {
        synchronized (this) {
            closed = true;
        }
        stopMatching(scope -> true);
    }

    /** A scoped launch that can be revoked before host process registration finishes. */
    private static final class PendingStart {
        final Scope.@NonNull AgentScope scope;
        boolean revoked;

        PendingStart(Scope.@NonNull AgentScope scope) {
            this.scope = scope;
        }
    }

    /**
     * One running process and its buffers. BackgroundTasks owns lifecycle; lines and inputLock
     * guard their respective queues.
     */
    private static final class BackgroundTask {
        final @NonNull String id;
        final Scope.@NonNull AgentScope scope;
        final ProcessHost.@NonNull Running process;
        final @NonNull Instant started = Instant.now();
        final @NonNull RecentHistory<@NonNull String> lines = new RecentHistory<>(MAX_LINES);
        final @NonNull Object inputLock = new Object();
        final @NonNull ByteBoundedQueue<ProcessHost.@NonNull InputWrite> input =
                new ByteBoundedQueue<>(Integer.MAX_VALUE, MAX_QUEUED_BYTES);
        final @NonNull RecentHistory<@NonNull String> failures = new RecentHistory<>(20);
        final @NonNull CountDownLatch drained = new CountDownLatch(1);
        volatile boolean alive = true;
        volatile Integer exitCode;
        volatile Instant finished;
        volatile @NonNull ExitCause cause = ExitCause.NATURAL;
        boolean writing, closeQueued, stdinClosed;

        BackgroundTask(
                @NonNull String id,
                Scope.@NonNull AgentScope scope,
                ProcessHost.@NonNull Running process) {
            this.id = id;
            this.scope = scope;
            this.process = process;
        }

        @NonNull TaskInfo info() {
            var command = process.command();
            return new TaskInfo(
                    id,
                    scope.agent(),
                    command.executable() + " " + String.join(" ", command.args()),
                    process.cwd(),
                    started,
                    alive,
                    exitCode,
                    process.pid(),
                    finished,
                    UUID.fromString(scope.session()),
                    process.id(),
                    process.invocation().requestId());
        }
    }
}
