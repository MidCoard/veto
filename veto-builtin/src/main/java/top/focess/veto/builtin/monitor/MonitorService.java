package top.focess.veto.builtin.monitor;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.stream.Collectors;
import org.jspecify.annotations.NonNull;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import top.focess.veto.api.agent.workflow.PluginAwait;
import top.focess.veto.api.event.AgentTerminatedEvent;
import top.focess.veto.api.event.SessionDeletedEvent;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.contract.AgentInbox.InboxContext;
import top.focess.veto.api.plugin.contract.AgentInbox.Observation;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.contract.JsonValues;
import top.focess.veto.builtin.group.DagNode;
import top.focess.veto.builtin.group.GroupObservations;
import top.focess.veto.builtin.group.GroupState;
import top.focess.veto.builtin.monitor.MonitorRecord.ActivationState;
import top.focess.veto.builtin.monitor.MonitorRecord.Event;
import top.focess.veto.builtin.process.ProcessObserver;
import top.focess.veto.builtin.process.TaskInfo;

/**
 * Domain observations and time triggers share persistence and a single runner delivery path.
 *
 * <p>Tool, inbox, process-observer and scheduler callers share the service monitor for compound
 * record transitions, publication revisions, persistence retries and foreground waits. Repository
 * operations and group snapshot reads execute under that monitor; future completion may invoke
 * continuations inline. Tick delivery copies eligible records under the monitor, then calls host
 * wake outside it. Repository, group-view and future callbacks must not wait for another thread to
 * enter this service. Concurrent callers observe serialized state changes, not an atomic database
 * transaction spanning every monitor.
 */
public class MonitorService implements ProcessObserver {
    private static final @NonNull Logger log =
            LoggerFactory.getLogger("top.focess.veto.builtin.monitor.MonitorService");

    private final @NonNull Map<String, PendingMonitorCompletion> completionWrites =
            new LinkedHashMap<>();
    private final PluginHost host;

    private static final @NonNull TypeReference<MonitorRecord> RECORD_TYPE =
            new TypeReference<>() {};
    private final @NonNull MonitorRepository repository;
    private final @NonNull ObjectMapper mapper;
    private final @NonNull GroupObservations groups;
    private final @NonNull Map<String, MonitorRecord> records = new LinkedHashMap<>();
    private long revision;

    record Snapshot(long revision, @NonNull List<MonitorRecord> records) {}

    private final @NonNull Set<Scope.AgentScope> terminatedAgents = new HashSet<>();
    private final @NonNull Map<PluginHost.Invocation, PluginAwait> foreground =
            new LinkedHashMap<>();

    /**
     * Returns (reusing when possible) the foreground wait that holds the invocation open while
     * group work remains.
     */
    public synchronized @NonNull PluginAwait awaitGroup(PluginHost.@NonNull Invocation invocation) {
        var existing = foreground.get(invocation);
        if (existing != null && !existing.ready().isDone()) return existing;
        var signal = new PluginAwait(UUID.randomUUID().toString(), new CompletableFuture<>());
        foreground.put(invocation, signal);
        return signal;
    }

    /** Completes and drops foreground waits whose group work has disappeared. */
    public synchronized void refreshForeground() {
        var iterator = foreground.entrySet().iterator();
        while (iterator.hasNext()) {
            var entry = iterator.next();
            var scope = entry.getKey();
            if (entry.getValue().ready().isDone()) iterator.remove();
            else if (!hasGroupWork(scope.agentId(), scope.requestId())
                    && !hasUndeliveredGroup(scope.agentId(), scope.requestId())) {
                iterator.remove();
                entry.getValue().ready().complete(true);
            }
        }
    }

    /** Fails and clears every foreground wait; used when the monitor stops. */
    public synchronized void closeWaits() {
        for (var signal : foreground.values())
            signal.ready().completeExceptionally(new IllegalStateException("Monitor stopped"));
        foreground.clear();
    }

    /** Creates the service over the given repository, mapper, group source and plugin host. */
    public MonitorService(
            @NonNull MonitorRepository repository,
            @NonNull ObjectMapper mapper,
            @NonNull GroupObservations groups,
            PluginHost host) {
        this.repository = repository;
        this.mapper = mapper;
        this.groups = groups;
        this.host = host;
    }

    /** Reloads persisted monitors from the repository. */
    public synchronized void restore() {
        restoreRows(repository.findAll());
    }

    /** Only previously unseen rows cross the restart barrier; live activations are untouched. */
    private synchronized void restoreRows(@NonNull List<MonitorEntity> rows) {
        for (MonitorEntity row : rows) {
            if (records.containsKey(row.getId())) continue;
            try {
                MonitorRecord record = mapper.readValue(row.getPayload(), RECORD_TYPE);
                if (record != null) {
                    MonitorRecord original = record;
                    record = record.interruptedActivations();
                    if ((record.kind().equals("RESOURCE_EVENT")
                                    || record.kind().equals("PROCESS_EVENT"))
                            && record.state().equals("ACTIVE"))
                        record = record.update("INTERRUPTED", record.seen(), record.pending());
                    if (!record.equals(original)) save(record);
                    else records.put(record.id(), record);
                }
            } catch (JsonProcessingException error) {
                throw new IllegalStateException("Cannot restore Monitor", error);
            }
        }
    }

    /** Creates a one-shot timer without request correlation. */
    public synchronized @NonNull MonitorRecord createTimer(
            @NonNull UUID userId,
            @NonNull String sessionId,
            @NonNull String agentId,
            @NonNull String purpose,
            @NonNull Instant dueAt) {
        return createTimer(userId, sessionId, agentId, purpose, dueAt, null);
    }

    /**
     * Creates a one-shot timer due at the given instant, validating purpose, horizon and per-agent
     * limits.
     */
    public synchronized @NonNull MonitorRecord createTimer(
            @NonNull UUID userId,
            @NonNull String sessionId,
            @NonNull String agentId,
            @NonNull String purpose,
            @NonNull Instant dueAt,
            String requestId) {
        Instant now = Instant.now();
        if (purpose.isBlank()) throw new IllegalArgumentException("A wake-up purpose is required");
        if (!dueAt.isAfter(now) || dueAt.isAfter(now.plusSeconds(30L * 24 * 3600)))
            throw new IllegalArgumentException("Choose a future time within 30 days");
        long active =
                records.values().stream()
                        .filter(
                                r ->
                                        r.agentId().equals(agentId)
                                                && (r.state().equals("ACTIVE")
                                                        || r.state().equals("PAUSED")))
                        .count();
        if (active >= 32)
            throw new IllegalStateException("Too many active Monitors for this Agent");
        MonitorRecord record =
                new MonitorRecord(
                        UUID.randomUUID().toString(),
                        userId,
                        sessionId,
                        agentId,
                        "TIME_ONCE",
                        purpose.strip(),
                        null,
                        dueAt,
                        "ACTIVE",
                        Map.of(),
                        List.of(),
                        now,
                        List.of(),
                        Map.of(),
                        requestId);
        save(record);
        return record;
    }

    /** Returns every monitor owned by the given session. */
    public synchronized @NonNull List<MonitorRecord> list(
            @NonNull UUID userId, @NonNull String sessionId) {
        return records.values().stream()
                .filter(r -> r.userId().equals(userId) && r.sessionId().equals(sessionId))
                .toList();
    }

    /** Captures rows and their publication revision under the same state owner. */
    synchronized @NonNull Snapshot snapshot(@NonNull UUID userId, @NonNull String sessionId) {
        return new Snapshot(revision, list(userId, sessionId));
    }

    /**
     * Applies {@code pause}, {@code resume} or {@code cancel} to a timer owned by the calling
     * agent.
     */
    public synchronized @NonNull MonitorRecord control(
            @NonNull UUID userId,
            @NonNull String sessionId,
            @NonNull String agentId,
            @NonNull String id,
            @NonNull String operation) {
        MonitorRecord r = records.get(id);
        if (r == null
                || !r.userId().equals(userId)
                || !r.sessionId().equals(sessionId)
                || !r.agentId().equals(agentId))
            throw new SecurityException("Monitor not available");
        if (!r.kind().equals("TIME_ONCE"))
            throw new IllegalArgumentException("Group observation follows the Group lifecycle");
        String state =
                switch (operation) {
                    case "pause" ->
                            r.state().equals("ACTIVE") || r.state().equals("COMPLETED")
                                    ? "PAUSED"
                                    : r.state();
                    case "resume" ->
                            r.state().equals("PAUSED")
                                    ? (r.seen().containsKey("fired") ? "COMPLETED" : "ACTIVE")
                                    : r.state();
                    case "cancel" -> "CANCELLED";
                    default -> throw new IllegalArgumentException("Unknown Monitor operation");
                };
        MonitorRecord updated =
                r.update(state, r.seen(), state.equals("CANCELLED") ? List.of() : r.pending());
        save(updated);
        return updated;
    }

    /** Returns events ready for delivery to the given agent in the session. */
    public synchronized @NonNull List<Event> pending(
            @NonNull String agentId, @NonNull String sessionId) {
        return records.values().stream()
                .filter(
                        r ->
                                r.agentId().equals(agentId)
                                        && r.sessionId().equals(sessionId)
                                        && (r.state().equals("ACTIVE")
                                                || r.state().equals("COMPLETED")))
                .flatMap(r -> r.readyEvents().stream())
                .toList();
    }

    /** Records delivery of the event; unknown or unowned events are ignored. */
    public synchronized void acknowledge(@NonNull String agentId, @NonNull Event event) {
        MonitorRecord r = records.get(event.monitorId());
        if (r == null || !r.agentId().equals(agentId)) return;
        if (r.pending().stream().noneMatch(e -> e.id().equals(event.id()))) return;
        save(r.acknowledge(event));
    }

    /** Retain the observation without claiming that a cancelled request processed it. */
    public synchronized void activationCancelled(
            @NonNull String agentId, @NonNull String sessionId, @NonNull Event event) {
        MonitorRecord record = records.get(event.monitorId());
        if (record == null
                || !record.agentId().equals(agentId)
                || !record.sessionId().equals(sessionId)
                || !record.readyEvents().contains(event)) return;
        save(record.acknowledge(event).withActivation(event.id(), ActivationState.CANCELLED));
    }

    /** A durable claim before reasoning; a receipt alone is not a claim or a result. */
    public synchronized void activationStarted(@NonNull String agentId, @NonNull Event event) {
        MonitorRecord record = records.get(event.monitorId());
        if (record == null
                || !record.agentId().equals(agentId)
                || !(record.state().equals("ACTIVE") || record.state().equals("COMPLETED")))
            throw new IllegalStateException("Monitor is not available for activation");
        var activation = record.activationStates().get(event.id());
        if (activation == null
                || (activation.state() != ActivationState.APPENDED
                        && activation.state() != ActivationState.RUNNING))
            throw new IllegalStateException("Monitor event has no pending activation");
        if (activation.state() == ActivationState.APPENDED)
            save(record.withActivation(event.id(), ActivationState.RUNNING));
    }

    /** Retry receipt persistence without repeating the episode's model or tool calls. */
    public synchronized void activationCompleted(
            @NonNull String agentId, @NonNull Event event, boolean success) {
        completionWrites.putIfAbsent(
                event.id(), new PendingMonitorCompletion(agentId, event, success));
        flushCompletion(event.id());
    }

    private void flushCompletion(@NonNull String eventId) {
        PendingMonitorCompletion write = completionWrites.get(eventId);
        if (write == null) return;
        MonitorRecord record = records.get(write.event().monitorId());
        if (record == null || !record.agentId().equals(write.agentId())) {
            completionWrites.remove(eventId);
            return;
        }
        var state = record.activationStates().get(eventId);
        if (state == null || state.state() != ActivationState.RUNNING) {
            completionWrites.remove(eventId);
            return;
        }
        try {
            save(
                    record.withActivation(
                            eventId,
                            write.success() ? ActivationState.COMPLETED : ActivationState.FAILED));
            completionWrites.remove(eventId);
        } catch (RuntimeException error) {
            log.warn("Monitor activation {} result persistence awaits retry", eventId, error);
        }
    }

    /** Cancels all monitors of a terminating agent. */
    private synchronized void cancelForAgent(Scope.@NonNull AgentScope scope) {
        terminatedAgents.add(scope);
        for (MonitorRecord r : List.copyOf(records.values())) {
            if (scope.agent().equals(r.agentId())
                    && scope.session().equals(r.sessionId())
                    && scope.userId().equals(r.userId())
                    && !r.state().equals("CANCELLED"))
                save(r.update("CANCELLED", r.seen(), List.of()));
        }
    }

    /** Capture committed outcomes before deciding that a request has finished. */
    public synchronized boolean hasUndeliveredGroup(@NonNull String agentId) {
        return hasUndeliveredGroup(agentId, null);
    }

    /** Whether any active group monitor holds a ready event for the given request. */
    public synchronized boolean hasUndeliveredGroup(@NonNull String agentId, String requestId) {
        for (GroupObservations.View group : groups.snapshot()) {
            if (group.leaderId().equals(agentId)) observeGroup(group);
        }
        return records.values().stream()
                .anyMatch(
                        r ->
                                r.agentId().equals(agentId)
                                        && r.kind().equals("RESOURCE_EVENT")
                                        && r.readyEvents().stream()
                                                .anyMatch(
                                                        e ->
                                                                Objects.equals(
                                                                        requestId, e.requestId()))
                                        && r.state().equals("ACTIVE"));
    }

    /** Whether the agent leads a live group with unfinished nodes, in any request. */
    public boolean hasGroupWork(@NonNull String agentId) {
        return hasGroupWork(agentId, null);
    }

    /** Whether the agent leads a live group with unfinished nodes for the given request. */
    public boolean hasGroupWork(@NonNull String agentId, String requestId) {
        return groups.snapshot().stream()
                .filter(g -> g.leaderId().equals(agentId) && g.state() != GroupState.DISBANDED)
                .anyMatch(g -> unfinished(g.nodes(), requestId));
    }

    /** Advances monitors one tick using the current time. */
    public void tick() {
        tickAt(Instant.now());
    }

    /**
     * Advances monitors to the given instant: flushes completions, observes groups, fires due
     * timers.
     */
    public void tickAt(@NonNull Instant now) {
        List<MonitorRecord> snapshot;
        synchronized (this) {
            for (String eventId : List.copyOf(completionWrites.keySet())) flushCompletion(eventId);
            for (GroupObservations.View group : groups.snapshot()) observeGroup(group);
            for (MonitorRecord r : List.copyOf(records.values())) {
                Instant due = r.dueAt();
                if (r.kind().equals("TIME_ONCE")
                        && r.state().equals("ACTIVE")
                        && due != null
                        && !due.isAfter(now)
                        && !r.seen().containsKey("fired")) {
                    List<Event> events =
                            r.pending().isEmpty()
                                    ? List.of(
                                            new Event(
                                                    r.id() + ":due",
                                                    r.id(),
                                                    r.kind(),
                                                    "Scheduled wake-up: "
                                                            + r.purpose()
                                                            + " (due "
                                                            + due
                                                            + ")",
                                                    Instant.now(),
                                                    r.requestId(),
                                                    null))
                                    : r.pending();
                    save(r.update("COMPLETED", Map.of("fired", "true"), events));
                }
            }
            snapshot = List.copyOf(records.values());
            refreshForeground();
        }
        // Never acquire the Agent registry while holding the Monitor lock.
        if (host == null) return;
        Set<String> recoveringSessions = new HashSet<>();
        for (GroupObservations.View group : groups.snapshot()) {
            String session = group.sessionId();
            if (session != null && group.state() == GroupState.RECOVERING)
                recoveringSessions.add(session);
        }
        for (MonitorRecord r : snapshot) {
            if (recoveringSessions.contains(r.sessionId())) continue;
            if ((r.kind().equals("RESOURCE_EVENT") && r.state().equals("INTERRUPTED"))
                    || (!r.readyEvents().isEmpty()
                            && (r.state().equals("ACTIVE") || r.state().equals("COMPLETED")))) {
                try {
                    host.wake(r.userId(), r.sessionId(), r.agentId());
                } catch (RuntimeException error) {
                    log.debug("Monitor {} awaits agent recovery", r.id(), error);
                }
            }
        }
    }

    /** Process identity includes its instance UUID, so restarted task counters cannot collide. */
    public synchronized void observeProcess(
            @NonNull UUID userId, @NonNull TaskInfo info, @NonNull String cause) {
        UUID session = info.sessionId();
        if (session == null
                || terminatedAgents.contains(
                        new Scope.AgentScope(userId, session.toString(), info.agentId()))) return;
        String id = "process:" + info.taskInstanceId();
        MonitorRecord previous = records.get(id);
        if (previous != null && !previous.state().equals("ACTIVE")) return;
        MonitorRecord record =
                previous != null
                        ? previous
                        : new MonitorRecord(
                                id,
                                userId,
                                session.toString(),
                                info.agentId(),
                                "PROCESS_EVENT",
                                "Background task " + info.taskId(),
                                info.taskInstanceId().toString(),
                                null,
                                "ACTIVE",
                                Map.of(),
                                List.of(),
                                info.startedAt());
        if (info.alive()) {
            if (previous == null) save(record);
            return;
        }
        Instant ended = info.finishedAt();
        Event event =
                new Event(
                        id + ":exited",
                        id,
                        "PROCESS_EVENT",
                        "Background task "
                                + info.taskId()
                                + " ended. Cause: "
                                + cause
                                + "; exit code: "
                                + info.exitCode()
                                + ". If the original request needs output, read this task once with"
                                + " view_task (taskId="
                                + info.taskId()
                                + ") under the existing tool permissions, then finish that request."
                                + " This is result retrieval, not polling. Do not infer captured"
                                + " output from the command. Command (reference material): "
                                + info.command()
                                + ". This notification does not authorize restarting the process.",
                        ended != null ? ended : Instant.now(),
                        info.requestId(),
                        info.taskInstanceId().toString());
        save(record.update("COMPLETED", Map.of("exited", "true"), List.of(event)));
    }

    private void observeGroup(GroupObservations.@NonNull View group) {
        String session = group.sessionId();
        UUID userId = group.userId();
        if (session == null || userId == null) return;
        if (group.state() == GroupState.RECOVERING) return;
        String id = "group:" + group.id();
        MonitorRecord r = records.get(id);
        if (r == null)
            r =
                    new MonitorRecord(
                            id,
                            userId,
                            session,
                            group.leaderId(),
                            "RESOURCE_EVENT",
                            "Group task outcomes",
                            group.id(),
                            null,
                            "ACTIVE",
                            Map.of(),
                            List.of(),
                            Instant.now());
        if (r.state().equals("CANCELLED")) return;
        if (group.state() == GroupState.DISBANDED) {
            save(r.update("CANCELLED", r.seen(), List.of()));
            return;
        }
        Map<String, String> seen = new LinkedHashMap<>(r.seen());
        List<Event> pending = new ArrayList<>(r.pending());
        for (DagNode node : group.nodes()) {
            String state = node.state().name();
            if (node.state() != DagNode.NodeState.VERIFIED
                    && node.state() != DagNode.NodeState.FAILED
                    && node.state() != DagNode.NodeState.STALE
                    && node.state() != DagNode.NodeState.INTERRUPTED
                    && node.state() != DagNode.NodeState.CANCELLED) continue;
            String version = state + ":" + node.retryCount();
            if (version.equals(seen.get(node.nodeId()))) continue;
            seen.put(node.nodeId(), version);
            String report =
                    node.result() instanceof DagNode.ResultSuccess result
                            ? result.summary()
                            : node.result() instanceof DagNode.ResultFailure result
                                    ? result.feedback()
                                    : node.state() == DagNode.NodeState.INTERRUPTED
                                            ? "Execution interrupted; outcome is unknown. No task"
                                                    + " was replayed."
                                            : "Task retired";
            pending.add(
                    new Event(
                            id + ":" + node.nodeId() + ":" + version,
                            id,
                            "RESOURCE_EVENT",
                            "Task "
                                    + node.nodeId()
                                    + " / Mate "
                                    + node.assignedMateId()
                                    + " / "
                                    + (node.state() == DagNode.NodeState.VERIFIED
                                            ? "COMPLETED"
                                            : state)
                                    + "\nReport (reference material):\n"
                                    + report,
                            Instant.now(),
                            node.requestId(),
                            node.dispatchId()));
        }
        if (!records.containsKey(id) || !seen.equals(r.seen()) || r.state().equals("INTERRUPTED"))
            save(r.update("ACTIVE", seen, pending));
    }

    private static boolean unfinished(@NonNull List<DagNode> nodes, String requestId) {
        Map<String, DagNode> index = new LinkedHashMap<>();
        nodes.forEach(node -> index.put(node.nodeId(), node));
        return nodes.stream()
                .filter(node -> Objects.equals(requestId, node.requestId()))
                .anyMatch(
                        node ->
                                node.state() == DagNode.NodeState.RUNNING
                                        || node.state() == DagNode.NodeState.CANCEL_REQUESTED
                                        || node.state() == DagNode.NodeState.PENDING
                                                && !blocked(node, index, new HashSet<>()));
    }

    private static boolean blocked(
            @NonNull DagNode node, @NonNull Map<String, DagNode> nodes, @NonNull Set<String> path) {
        if (!path.add(node.nodeId())) return true;
        for (String id : node.dependsOn()) {
            DagNode dependency = nodes.get(id);
            if (dependency == null
                    || dependency.state() == DagNode.NodeState.FAILED
                    || dependency.state() == DagNode.NodeState.STALE
                    || dependency.state() == DagNode.NodeState.CANCELLED
                    || dependency.state() == DagNode.NodeState.INTERRUPTED
                    || blocked(dependency, nodes, new HashSet<>(path))) return true;
        }
        return false;
    }

    private void save(@NonNull MonitorRecord record) {
        if (record.equals(records.get(record.id()))) return;
        try {
            repository.save(new MonitorEntity(record.id(), mapper.writeValueAsString(record)));
            records.put(record.id(), record);
            revision++;
            if (host != null)
                host.publish(
                        record.sessionId(),
                        "monitor_changed",
                        (JsonValue.ObjectValue)
                                JsonValues.from(
                                        mapper.valueToTree(
                                                Map.of(
                                                        "revision",
                                                        revision,
                                                        "item",
                                                        MonitorFrontend.summary(record)))));
        } catch (JsonProcessingException error) {
            throw new IllegalStateException("Cannot save Monitor", error);
        }
    }

    public @NonNull List<Observation> pending(@NonNull InboxContext scope) {
        return pending(scope.agentId(), scope.sessionId()).stream()
                .map(
                        event ->
                                new Observation(
                                        event.id(),
                                        event.requestId(),
                                        event.content(),
                                        event.occurredAt(),
                                        "monitor",
                                        Map.of(
                                                "monitorId",
                                                event.monitorId(),
                                                "kind",
                                                event.kind(),
                                                "dispatchId",
                                                optional(event.dispatchId())),
                                        "monitor:" + event.id()))
                .toList();
    }

    private static @NonNull String optional(String value) {
        return value == null ? "" : value;
    }

    private @NonNull Event event(@NonNull Observation value) {
        Object dispatch = value.attributes().get("dispatchId");
        if (!(value.attributes().get("monitorId") instanceof String monitorId)
                || !(value.attributes().get("kind") instanceof String kind))
            throw new IllegalArgumentException("Invalid monitor observation");
        return new Event(
                value.id(),
                monitorId,
                kind,
                value.content(),
                value.occurredAt(),
                value.requestId(),
                dispatch == null || dispatch.equals("") ? null : (String) dispatch);
    }

    public void started(@NonNull InboxContext scope, @NonNull Observation observation) {
        Event event = event(observation);
        acknowledge(scope.agentId(), event);
        activationStarted(scope.agentId(), event);
        refreshForeground();
    }

    public void completed(
            @NonNull InboxContext scope, @NonNull Observation observation, boolean success) {
        activationCompleted(scope.agentId(), event(observation), success);
    }

    public void cancelled(@NonNull InboxContext scope, @NonNull Observation observation) {
        activationCancelled(scope.agentId(), scope.sessionId(), event(observation));
    }

    public synchronized void onSessionDeleted(@NonNull SessionDeletedEvent event) {
        var scope = event.scope();
        foreground
                .entrySet()
                .removeIf(
                        entry -> {
                            if (!entry.getKey().sessionId().equals(scope.session())
                                    || !entry.getKey().userId().equals(scope.userId()))
                                return false;
                            entry.getValue().ready().cancel(false);
                            return true;
                        });
        var removed =
                list(scope.userId(), scope.session()).stream()
                        .map(MonitorRecord::id)
                        .collect(Collectors.toSet());
        records.keySet().removeAll(removed);
        terminatedAgents.removeIf(agent -> agent.sessionScope().equals(scope));
        if (repository instanceof StoredMonitorRepository stored)
            stored.sessionDeleted(scope.session());
        completionWrites
                .entrySet()
                .removeIf(entry -> removed.contains(entry.getValue().event().monitorId()));
    }

    public void onAgentTerminated(@NonNull AgentTerminatedEvent event) {
        cancelForAgent(event.scope());
    }

    @Override
    public void changed(@NonNull UUID userId, @NonNull TaskInfo info, @NonNull String cause) {
        observeProcess(userId, info, cause);
    }

    /** Monitor completion awaiting persistence; protected by the MonitorService monitor. */
    private record PendingMonitorCompletion(
            @NonNull String agentId, @NonNull Event event, boolean success) {}
}
