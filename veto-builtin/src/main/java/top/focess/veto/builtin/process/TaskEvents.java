package top.focess.veto.builtin.process;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;
import org.jspecify.annotations.NonNull;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.contract.JsonValues;
import top.focess.veto.builtin.process.BackgroundTasks.Change;
import top.focess.veto.builtin.process.BackgroundTasks.ExitCause;

/**
 * Builtin owns process-to-monitor interpretation, retries and frontend task publications.
 *
 * <p>Per-user notification locks keep revocation, observation and publication ordered. Storage and
 * host calls for one user cannot hold the scheduler lifecycle monitor or delay unrelated users,
 * apart from users that share the same lock. Callbacks must not wait for task workers whose
 * notifications need the same lock.
 */
public final class TaskEvents implements BackgroundTasks.TaskObserver, AutoCloseable {
    private static final @NonNull Logger log =
            LoggerFactory.getLogger("top.focess.veto.builtin.process.TaskEvents");

    private final @NonNull PluginHost host;
    private final @NonNull ProcessObserver observer;
    private final @NonNull ObjectMapper mapper = new ObjectMapper();
    private final @NonNull List<@NonNull Object> userLocks =
            IntStream.range(0, 64).mapToObj(index -> new Object()).toList();
    private final @NonNull Map<UUID, PendingTaskObservation> pending = new ConcurrentHashMap<>();
    private ScheduledExecutorService scheduler;
    private volatile boolean closed;
    private final @NonNull Set<Scope.UserScope> loggedOutUsers = ConcurrentHashMap.newKeySet();
    private final @NonNull Set<Scope.SessionScope> deletedSessions = ConcurrentHashMap.newKeySet();
    private final @NonNull Map<UUID, TaskInstanceState> instances = new ConcurrentHashMap<>();

    private @NonNull Object userLock(@NonNull UUID userId) {
        return userLocks.get(Math.floorMod(userId.hashCode(), userLocks.size()));
    }

    /** Allows new task notifications after a successful signup or login. */
    public void userAuthenticated(Scope.@NonNull UserScope scope) {
        synchronized (userLock(scope.userId())) {
            if (closed) return;
            loggedOutUsers.remove(scope);
        }
    }

    /** Drops pending notifications when a user logs out. */
    public void userLogout(Scope.@NonNull UserScope scope) {
        synchronized (userLock(scope.userId())) {
            if (closed) return;
            loggedOutUsers.add(scope);
            pending.values().removeIf(value -> value.scope().userScope().equals(scope));
        }
    }

    /** Drops pending notifications for a deleted session. */
    public void sessionDeleted(Scope.@NonNull SessionScope scope) {
        synchronized (userLock(scope.userId())) {
            if (closed) return;
            deletedSessions.add(scope);
            pending.values().removeIf(value -> value.scope().sessionScope().equals(scope));
        }
    }

    void sessionStopped(Scope.@NonNull SessionScope scope) {
        synchronized (userLock(scope.userId())) {
            if (closed) return;
            deletedSessions.remove(scope);
        }
    }

    /** Marks the agent's instances closed and drops their pending notifications. */
    public void agentTerminated(Scope.@NonNull AgentScope scope) {
        synchronized (userLock(scope.userId())) {
            if (closed) return;
            instances.forEach(
                    (id, instance) -> {
                        if (instance.scope().equals(scope))
                            instances.replace(
                                    id, instance, new TaskInstanceState(scope, Change.REMOVED));
                    });
            pending.values().removeIf(value -> value.scope().equals(scope));
        }
    }

    @Override
    public void retired(Scope.@NonNull AgentScope scope, @NonNull UUID id) {
        synchronized (userLock(scope.userId())) {
            if (closed) return;
            instances.remove(id);
        }
    }

    private boolean revoked(Scope.@NonNull AgentScope scope) {
        return loggedOutUsers.contains(scope.userScope())
                || deletedSessions.contains(scope.sessionScope());
    }

    /** Creates the notifier over the given host and process observer. */
    public TaskEvents(@NonNull PluginHost host, @NonNull ProcessObserver observer) {
        this.host = host;
        this.observer = observer;
    }

    /** Starts the retry scheduler; no-op when closed or already started. */
    public synchronized void start() {
        if (closed || scheduler != null) return;
        var timer =
                Executors.newSingleThreadScheduledExecutor(
                        Thread.ofPlatform().daemon(true).name("builtin-process-events").factory());
        scheduler = timer;
        timer.scheduleWithFixedDelay(this::retry, 1, 1, TimeUnit.SECONDS);
    }

    @Override
    public void changed(
            Scope.@NonNull AgentScope scope,
            @NonNull TaskInfo info,
            @NonNull ExitCause cause,
            @NonNull Change change) {
        synchronized (userLock(scope.userId())) {
            changedForUser(scope, info, cause, change);
        }
    }

    private void changedForUser(
            Scope.@NonNull AgentScope scope,
            @NonNull TaskInfo info,
            @NonNull ExitCause cause,
            @NonNull Change change) {
        if (closed || revoked(scope)) return;
        var previous = instances.get(info.taskInstanceId());
        if (previous != null
                && (previous.change() == change
                        || previous.change() == Change.REMOVED
                        || previous.change() == Change.EXITED && change == Change.STARTED)) return;
        instances.put(info.taskInstanceId(), new TaskInstanceState(scope, change));
        // Removal can overtake the exit callback after the process marks itself stopped.
        // Preserve that final observation before suppressing later callbacks for this instance.
        if (change != Change.REMOVED || previous == null || previous.change() == Change.STARTED) {
            pending.compute(
                    info.taskInstanceId(),
                    (key, prior) ->
                            prior != null && !prior.task().alive() && info.alive()
                                    ? prior
                                    : new PendingTaskObservation(scope, info, cause));
            flush(info.taskInstanceId());
        }
        try {
            Map<@NonNull String, @NonNull JsonValue> facts = new LinkedHashMap<>();
            facts.put("agentId", new JsonValue.StringValue(scope.agent()));
            facts.put("taskId", new JsonValue.StringValue(info.taskId()));
            facts.put(
                    "taskInstanceId", new JsonValue.StringValue(info.taskInstanceId().toString()));
            facts.put("alive", new JsonValue.BooleanValue(info.alive()));
            facts.put("cause", new JsonValue.StringValue(cause.name()));
            facts.put("task", JsonValues.from(mapper.valueToTree(TasksFrontend.row(info))));
            host.publish(
                    scope.sessionScope(),
                    "task_" + change.name().toLowerCase(Locale.ROOT),
                    new JsonValue.ObjectValue(facts));
        } catch (RuntimeException error) {
            log.debug("Process event transport unavailable: {}", error.getClass().getSimpleName());
        }
    }

    void retry() {
        pending.forEach(
                (id, observation) -> {
                    synchronized (userLock(observation.scope().userId())) {
                        if (!closed) flush(id);
                    }
                });
    }

    private void flush(@NonNull UUID id) {
        PendingTaskObservation value = pending.get(id);
        if (value == null) return;
        try {
            observer.changed(value.scope().userId(), value.task(), value.cause().name());
            pending.remove(id, value);
        } catch (RuntimeException failure) {
            log.debug(
                    "Process observation awaits persistence retry: {}",
                    failure.getClass().getSimpleName());
        }
    }

    @Override
    @SuppressWarnings("SynchronizationOnLocalVariableOrMethodParameter") // Shared user lock
    public void close() {
        synchronized (this) {
            if (closed) return;
            closed = true;
            var timer = scheduler;
            if (timer != null) timer.shutdownNow();
        }
        for (Object lock : userLocks) {
            synchronized (lock) {
                // Allow any delivery that was already admitted to finish before clearing state.
            }
        }
        pending.clear();
        instances.clear();
        deletedSessions.clear();
        loggedOutUsers.clear();
    }

    /** Completed process observation awaiting delivery under the owning user's lock. */
    private record PendingTaskObservation(
            Scope.@NonNull AgentScope scope, @NonNull TaskInfo task, @NonNull ExitCause cause) {}

    /** Last observed change for one exact process instance; owned by TaskEvents. */
    private record TaskInstanceState(Scope.@NonNull AgentScope scope, @NonNull Change change) {}
}
