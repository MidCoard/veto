package top.focess.veto.builtin.group;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import top.focess.veto.api.agent.AgentResult;
import top.focess.veto.api.event.UserLogoutEvent;
import top.focess.veto.api.plugin.agent.AgentHost;

/** The same recovery invariants now execute through the plugin activation contract. */
class GroupRecoveryServiceTest {
    private @NonNull GroupHistoryView snapshot(
            @NonNull String state, @NonNull Instant created, Map<String, String> mates) {
        return new GroupHistoryView(
                UUID.randomUUID().toString(),
                "leader",
                "team",
                state,
                created,
                List.of(),
                false,
                false,
                List.of(),
                mates);
    }

    private void save(@NonNull GroupTestHost fixture, @NonNull GroupHistoryView view) {
        fixture.runtime.history().grant(fixture.grant);
        fixture.runtime
                .history()
                .append(fixture.grant.scope().session(), view, view.createdAt(), null);
    }

    @Test
    void latestDisbandedTeamDoesNotResurrectOlderTeam() {
        try (var fixture = new GroupTestHost()) {
            save(fixture, snapshot("ACTIVE", Instant.EPOCH, Map.of("mate", "review")));
            save(fixture, snapshot("DISBANDED", Instant.EPOCH.plusSeconds(1), Map.of()));
            fixture.runtime.configure(fixture.configuration);
            assertTrue(fixture.runtime.registry().snapshot().isEmpty());
            verify(fixture.agents, never()).open(anyString(), anyString(), any());
        }
    }

    @Test
    void unknownLegacyRosterFailsWithoutInventingMembers() {
        try (var fixture = new GroupTestHost()) {
            save(fixture, snapshot("ACTIVE", Instant.EPOCH, null));
            assertThrows(
                    IllegalStateException.class,
                    () -> fixture.runtime.configure(fixture.configuration));
            assertTrue(fixture.runtime.registry().snapshot().isEmpty());
            verify(fixture.agents, never()).open(anyString(), anyString(), any());
        }
    }

    @Test
    void memberRestoreFailureKeepsSameRecoveryIdentityForRetry() throws Exception {
        try (var fixture = new GroupTestHost()) {
            var saved = snapshot("ACTIVE", Instant.EPOCH, Map.of("mate", "review"));
            save(fixture, saved);
            UUID id = UUID.fromString(saved.id());
            when(fixture.agents.open(anyString(), anyString(), any()))
                    .thenThrow(new IllegalStateException("history temporarily unavailable"))
                    .thenReturn(GroupTestHost.child("mate"));
            assertThrows(
                    IllegalStateException.class,
                    () -> fixture.runtime.configure(fixture.configuration));
            var groups = fixture.runtime.registry();
            assertEquals(GroupState.RECOVERING, GroupTestHost.required(groups.get(id)).state());
            var orchestrator = new GroupOrchestrator(groups, new Blackboard());
            assertInstanceOf(
                    NodeEdit.Rejected.class,
                    orchestrator.addNode(
                            id, "premature", "work", "review", Set.of(), "mate", false));
            var intent = GroupTestHost.required(fixture.runtime.configure(fixture.configuration));
            assertNotNull(intent);
            assertEquals("LEADER", intent.profile().label());
            assertEquals(GroupState.ACTIVE, GroupTestHost.required(groups.get(id)).state());
            assertEquals(saved.mates(), GroupTestHost.required(groups.get(id)).mates());
            assertEquals(1, groups.snapshot().size());
            fixture.runtime.configure(fixture.configuration);
            verify(fixture.agents, times(2)).open(eq("mate"), eq("leader"), any());
        }
    }

    @Test
    void logoutAndReactivationSkipOldDispatchAndRunOnlyFreshWork() throws Exception {
        try (var fixture = new GroupTestHost()) {
            var group = fixture.create();
            var oldChild = GroupTestHost.child("original");
            var restoredChild = GroupTestHost.child("restored");
            var oldRequest = mock(AgentHost.Request.class);
            var newRequest = mock(AgentHost.Request.class);
            when(oldRequest.result()).thenReturn(new CompletableFuture<>());
            when(newRequest.result())
                    .thenReturn(
                            CompletableFuture.completedFuture(
                                    AgentResult.success("fresh report", Map.of())));
            when(oldChild.submit(anyString())).thenReturn(oldRequest);
            when(restoredChild.submit(anyString())).thenReturn(newRequest);
            when(fixture.agents.open(anyString(), eq("leader"), any()))
                    .thenReturn(oldChild, restoredChild);
            var runtime = fixture.runtime;
            var operations = runtime.operations();
            String mate = operations.createMate("Reviewer", "review");
            assertInstanceOf(
                    NodeEdit.Applied.class,
                    operations.createTask("old", "old work", mate, "review", Set.of()));
            runtime.start();
            verify(oldChild, timeout(5000)).submit("old work");
            var logout = new UserLogoutEvent(fixture.grant.scope().userScope());
            runtime.onUserLogout(logout);
            assertNull(runtime.registry().get(group.groupId()));
            verify(oldChild).close();

            runtime.configure(fixture.configuration);
            verify(fixture.agents, times(2)).open(eq(mate), eq("leader"), any());
            var recovered = GroupTestHost.required(runtime.registry().get(group.groupId()));
            var interrupted = recovered.dag().nodes().getFirst();
            assertEquals(DagNode.NodeState.INTERRUPTED, interrupted.state());
            assertEquals(mate, interrupted.assignedMateId());
            assertEquals("request-one", interrupted.requestId());
            assertEquals(
                    group.blackboard().readFor(group.groupId(), mate).getFirst().dispatchId(),
                    interrupted.dispatchId());
            assertInstanceOf(NodeEdit.Rejected.class, operations.cancelTask("old"));
            assertInstanceOf(
                    NodeEdit.Applied.class,
                    operations.createTask("fresh", "fresh work", mate, "review", Set.of()));
            verify(restoredChild, timeout(5000)).submit("fresh work");
            verify(restoredChild, times(1)).submit(anyString());
            var board = group.blackboard();
            board.awaitChange(
                    () -> !board.readFor(group.groupId(), "LEADER").isEmpty(),
                    TimeUnit.SECONDS.toNanos(3));
            var tasks = GroupTestHost.required(operations.inspect(0)).group().nodes();
            assertEquals(interrupted, tasks.getFirst());
            assertEquals(DagNode.NodeState.VERIFIED, tasks.getLast().state());
            assertEquals(new DagNode.ResultSuccess("fresh report"), tasks.getLast().result());
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"PENDING", "RUNNING", "CANCEL_REQUESTED", "INTERRUPTED"})
    void unfinishedWorkKeepsCorrelationAndBecomesNonReplayable(@NonNull String state) {
        DagNode restored =
                GroupRuntime.restoreNode(
                        new GroupHistoryView.Node(
                                "task",
                                "review",
                                "mate",
                                "review",
                                List.of("dependency"),
                                state,
                                "partial report",
                                2,
                                "request",
                                "dispatch"));
        assertEquals(DagNode.NodeState.INTERRUPTED, restored.state());
        assertEquals("request", restored.requestId());
        assertEquals("dispatch", restored.dispatchId());
        assertEquals(2, restored.retryCount());
        assertEquals(Set.of("dependency"), restored.dependsOn());
        assertTrue(
                ((DagNode.ResultFailure) restored.result()).feedback().contains("partial report"));
        assertTrue(new ExecutionDag(UUID.randomUUID(), List.of(restored)).dispatchable().isEmpty());
    }
}
