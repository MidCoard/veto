package top.focess.veto.builtin.group;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.plugin.agent.AgentHost;

/**
 * Plugin-owned member lifetime; all execution authority is carried by host child handles.
 *
 * <p>The spawner monitor serializes member creation, including host child opening and polling
 * startup. Concurrent maps support lookup while member cancellation and shutdown run. Group
 * orchestration must exclude new provisioning during group shutdown through its per-group lock; map
 * concurrency alone does not make creation atomic with stopping. Exit waits occur outside the
 * spawner monitor, and child callbacks must not wait for another creation on that monitor.
 */
public final class GroupSpawner implements GroupOrchestrator.MateProvisioner, AutoCloseable {
    /** Opens host child agents for new group members. */
    @FunctionalInterface
    public interface AgentFactory {
        /** Opens a child agent with the given display name and responsibility. */
        AgentHost.@NonNull Child open(
                @NonNull Group group,
                @NonNull String id,
                @NonNull String name,
                @NonNull String responsibility);

        /** Opens a child agent for a skillset label; defaults to using the skillset as its name. */
        default AgentHost.@NonNull Child openSkilled(
                @NonNull Group group, @NonNull String id, @NonNull String skillset) {
            return open(group, id, skillset, skillset);
        }
    }

    private final @NonNull GroupRegistry registry;
    private final @NonNull Blackboard board;
    private final @NonNull AgentFactory factory;
    private final @NonNull Map<UUID, Map<String, MateAgent>> live = new ConcurrentHashMap<>();

    /** Creates a spawner opening members through the given factory. */
    public GroupSpawner(
            @NonNull GroupRegistry registry,
            @NonNull Blackboard board,
            @NonNull AgentFactory factory) {
        this.registry = registry;
        this.board = board;
        this.factory = factory;
    }

    /** Lazily provisions a mate for the responsibility and returns its new id. */
    public @NonNull String provision(@NonNull UUID group, @NonNull String responsibility) {
        var current = registry.get(group);
        if (current == null) throw new IllegalArgumentException("Unknown group");
        String id = UUID.randomUUID().toString();
        start(current, id, responsibility, responsibility, responsibility);
        return id;
    }

    /** Creates and starts a mate with an explicit display name; returns its new id. */
    public @NonNull String createNamedMate(
            @NonNull UUID groupId, @NonNull String name, @NonNull String responsibility) {
        Group group = registry.get(groupId);
        if (group == null) throw new IllegalArgumentException("Unknown group");
        String id = UUID.randomUUID().toString();
        start(group, id, name, responsibility, null);
        return id;
    }

    private synchronized void start(
            @NonNull Group group,
            @NonNull String id,
            @NonNull String name,
            @NonNull String responsibility,
            String skillset) {
        var members = live.computeIfAbsent(group.groupId(), ignored -> new ConcurrentHashMap<>());
        if (members.containsKey(id)) return;
        var child =
                skillset == null
                        ? factory.open(group, id, name, responsibility)
                        : factory.openSkilled(group, id, skillset);
        var mate = new MateAgent(id, group.groupId(), responsibility, child, board);
        members.put(id, mate);
        // A reactivated group retains its Blackboard, including work from the prior lifetime.
        mate.startAfter(
                group.state() == GroupState.RECOVERING ? board.latestSequence(group.groupId()) : 0);
    }

    /** Reopens every mate recorded in the group roster after a runtime restart. */
    public void restoreMates(@NonNull Group group) {
        group.mates().forEach((id, responsibility) -> start(group, id, id, responsibility, null));
    }

    void cleanupUnregisteredMate(
            @NonNull UUID group, @NonNull String mate, @NonNull Throwable failure) {
        try {
            if (!stopMateAndConfirm(group, mate))
                throw new IllegalStateException("Member stop is not yet confirmed: " + mate);
            forgetStoppedMate(group, mate);
        } catch (Throwable cleanup) {
            if (cleanup != failure) failure.addSuppressed(cleanup);
        }
    }

    boolean stopMateAndConfirm(@NonNull UUID group, @NonNull String id) {
        var mate = live.getOrDefault(group, Map.of()).get(id);
        if (mate == null) return false;
        mate.stop();
        try {
            return mate.awaitTermination(Duration.ofSeconds(2));
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    boolean cancelDispatch(
            @NonNull UUID group,
            @NonNull String id,
            @NonNull String dispatch,
            @NonNull Duration timeout) {
        var mate = live.getOrDefault(group, Map.of()).get(id);
        if (mate == null) return false;
        try {
            return mate.cancelDispatch(dispatch, timeout);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    void forgetStoppedMate(@NonNull UUID group, @NonNull String id) {
        var members = live.get(group);
        if (members != null) members.remove(id);
    }

    /** Stops all members, requiring confirmed exits, then disbands the group in the registry. */
    public void disband(@NonNull UUID group) {
        for (var id : List.copyOf(live.getOrDefault(group, Map.of()).keySet()))
            if (!stopMateAndConfirm(group, id))
                throw new IllegalStateException("Member stop is not yet confirmed: " + id);
        live.remove(group);
        registry.disband(group, Instant.now());
    }

    /** Stops the group's members during runtime shutdown; reports unconfirmed exits. */
    public void stopRuntime(@NonNull UUID group) {
        var members = live.get(group);
        if (members == null) return;
        var closing = Map.copyOf(members);
        Throwable failure = null;
        long deadline = System.nanoTime() + Duration.ofSeconds(2).toNanos();
        for (var mate : closing.values()) {
            try {
                mate.stop();
            } catch (Throwable error) {
                failure = accumulateFailure(failure, error);
            }
        }
        for (var entry : closing.entrySet()) {
            try {
                long remaining = Math.max(0, deadline - System.nanoTime());
                if (entry.getValue().awaitTermination(Duration.ofNanos(remaining)))
                    members.remove(entry.getKey(), entry.getValue());
                else
                    failure =
                            accumulateFailure(
                                    failure,
                                    new IllegalStateException(
                                            "Member stop is not yet confirmed: " + entry.getKey()));
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                failure =
                        accumulateFailure(
                                failure,
                                new IllegalStateException(
                                        "Interrupted while waiting for member shutdown", error));
                break;
            }
        }
        if (members.isEmpty()) live.remove(group, members);
        if (failure instanceof RuntimeException runtime) throw runtime;
        if (failure instanceof Error error) throw error;
        if (failure != null) throw new IllegalStateException("Member shutdown failed", failure);
    }

    private static @NonNull Throwable accumulateFailure(
            Throwable previous, @NonNull Throwable error) {
        if (previous == null) return error;
        if (previous != error) previous.addSuppressed(error);
        return previous;
    }

    /** Stops members of every live group. */
    public void close() {
        List.copyOf(live.keySet()).forEach(this::stopRuntime);
    }
}
