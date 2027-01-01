package top.focess.veto.builtin.group;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.time.Duration;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;

class GroupTaskCancellationTest {
    private final @NonNull Blackboard board = new Blackboard();
    private final @NonNull GroupRegistry registry = new GroupRegistry();
    private final @NonNull GroupOrchestrator orchestrator = new GroupOrchestrator(registry, board);
    private final @NonNull GroupSpawner spawner = mock(GroupSpawner.class);

    private @NonNull Group setup() {
        Group group =
                Group.create(
                                "leader",
                                UUID.fromString("4228b1e0-6b9e-582e-9848-fc4f2e11c332"),
                                "brief",
                                board,
                                new ExecutionDag(UUID.randomUUID(), List.of()))
                        .withMate("mate", "review")
                        .withMate("other", "review");
        registry.put(group);
        orchestrator.addNode(
                group.groupId(),
                "first",
                "first",
                "review",
                Set.of(),
                "mate",
                false,
                "request-one");
        orchestrator.addNode(
                group.groupId(),
                "dependent",
                "dependent",
                "review",
                Set.of("first"),
                "other",
                false);
        orchestrator.addNode(
                group.groupId(), "sibling", "sibling", "review", Set.of(), "other", false);
        return GroupTestHost.required(registry.get(group.groupId()));
    }

    private @NonNull DagNode node(@NonNull UUID id, @NonNull String name) {
        return GroupTestHost.required(registry.get(id)).dag().nodes().stream()
                .filter(n -> n.nodeId().equals(name))
                .findFirst()
                .orElseThrow();
    }

    @Test
    void queuedCancellationDoesNotRunAndDoesNotSatisfyDependencies() {
        Group group = setup();
        assertInstanceOf(
                NodeEdit.Applied.class, orchestrator.cancelTask(group.groupId(), "first", spawner));
        orchestrator.tick(group.groupId());
        assertEquals(DagNode.NodeState.CANCELLED, node(group.groupId(), "first").state());
        assertEquals(DagNode.NodeState.PENDING, node(group.groupId(), "dependent").state());
        assertEquals(DagNode.NodeState.RUNNING, node(group.groupId(), "sibling").state());
        assertTrue(board.readFor(group.groupId(), "mate").isEmpty());
        verifyNoInteractions(spawner);
    }

    @Test
    void unconfirmedCancellationKeepsOtherwiseFinishedGroupActive() {
        Group group = setup();
        registry.put(
                group.withDag(
                        new ExecutionDag(
                                group.groupId(), List.of(node(group.groupId(), "first")))));
        orchestrator.tick(group.groupId());
        orchestrator.cancelTask(group.groupId(), "first", spawner);
        assertInstanceOf(
                NodeEdit.Rejected.class, orchestrator.removeNode(group.groupId(), "first"));
        orchestrator.tick(group.groupId());
        assertEquals(DagNode.NodeState.CANCEL_REQUESTED, node(group.groupId(), "first").state());
        assertTrue(GroupTestHost.required(registry.get(group.groupId())).isActive());
    }

    @Test
    void slowCancellationDoesNotDelayOrOverwriteAnotherMatesCancellation() throws Exception {
        var id = setup().groupId();
        orchestrator.tick(id);
        String first = GroupTestHost.required(node(id, "first").dispatchId());
        String other = GroupTestHost.required(node(id, "sibling").dispatchId());
        var waiting = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var timeout = Duration.ofSeconds(2);
        when(spawner.cancelDispatch(id, "mate", first, timeout))
                .thenAnswer(
                        call -> {
                            waiting.countDown();
                            return release.await(5, TimeUnit.SECONDS);
                        });
        when(spawner.cancelDispatch(id, "other", other, timeout)).thenReturn(true);

        try (var executor = Executors.newFixedThreadPool(2)) {
            var slow = executor.submit(() -> orchestrator.cancelTask(id, "first", spawner));
            try {
                assertTrue(waiting.await(2, TimeUnit.SECONDS));
                assertEquals(DagNode.NodeState.CANCEL_REQUESTED, node(id, "first").state());
                var sibling =
                        executor.submit(() -> orchestrator.cancelTask(id, "sibling", spawner));
                assertInstanceOf(NodeEdit.Applied.class, sibling.get(2, TimeUnit.SECONDS));
                assertEquals(DagNode.NodeState.CANCELLED, node(id, "sibling").state());
                assertFalse(slow.isDone());
            } finally {
                release.countDown();
            }
            assertInstanceOf(NodeEdit.Applied.class, slow.get(2, TimeUnit.SECONDS));
        }
        verify(spawner).cancelDispatch(id, "mate", first, timeout);
        verify(spawner).cancelDispatch(id, "other", other, timeout);
        verifyNoMoreInteractions(spawner);
        assertEquals(DagNode.NodeState.CANCELLED, node(id, "first").state());
        assertEquals(DagNode.NodeState.CANCELLED, node(id, "sibling").state());
        assertEquals(DagNode.NodeState.PENDING, node(id, "dependent").state());
    }

    @Test
    void lateExitCannotRestoreAReleasedGroup() {
        var id = setup().groupId();
        orchestrator.tick(id);
        when(spawner.cancelDispatch(eq(id), eq("mate"), anyString(), any(Duration.class)))
                .thenAnswer(
                        call -> {
                            orchestrator.closeGroup(
                                    id, () -> assertTrue(registry.releaseRuntime(id)));
                            return true;
                        });
        assertInstanceOf(NodeEdit.Rejected.class, orchestrator.cancelTask(id, "first", spawner));
        assertNull(registry.get(id));
    }

    @Test
    void pendingCancellationIgnoresLateReportsAndTickConfirmsBeforeMateReuse() {
        Group group = setup();
        orchestrator.tick(group.groupId());
        DagNode first = node(group.groupId(), "first");
        String dispatch = GroupTestHost.required(first.dispatchId());
        when(spawner.cancelDispatch(
                        eq(group.groupId()), eq("mate"), eq(dispatch), any(Duration.class)))
                .thenReturn(false, true);
        assertInstanceOf(
                NodeEdit.Rejected.class,
                orchestrator.cancelTask(group.groupId(), "first", spawner));
        assertEquals(DagNode.NodeState.CANCEL_REQUESTED, node(group.groupId(), "first").state());
        board.post(
                new BlackboardMessage(
                        "late",
                        group.groupId(),
                        "mate",
                        "LEADER",
                        BlackboardMessage.MessageType.ACCEPT,
                        "first:accept-base64:bGF0ZQ==",
                        0,
                        dispatch));
        orchestrator.addNode(
                group.groupId(), "next", "new independent task", "review", Set.of(), "mate", false);
        orchestrator.tick(group.groupId());
        assertEquals(DagNode.NodeState.CANCELLED, node(group.groupId(), "first").state());
        assertEquals("request-one", node(group.groupId(), "first").requestId());
        assertEquals(dispatch, node(group.groupId(), "first").dispatchId());
        assertEquals(DagNode.NodeState.RUNNING, node(group.groupId(), "next").state());
        assertEquals(DagNode.NodeState.PENDING, node(group.groupId(), "dependent").state());
        assertEquals(DagNode.NodeState.RUNNING, node(group.groupId(), "sibling").state());
        assertInstanceOf(
                NodeEdit.Applied.class, orchestrator.cancelTask(group.groupId(), "first", spawner));
    }
}
