package top.focess.veto.agent.intercept;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.mockito.Mockito;
import top.focess.veto.agent.tool.ToolDefinition;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.bus.SessionActions;

/**
 * Tests for {@link HitlRegistry}'s park/resolve path after the structural stash fix: {@code
 * register} stashes the call/def/offered-options so the transport resolves a veto by option name
 * alone, and {@code resolveOption}/{@code declineOption} build the {@link InterceptResolution} from
 * the stash (the transport cannot reach a {@link ToolDefinition}).
 */
class HitlRegistryTest {

    private static final List<VetoOption> E2_OPTIONS =
            List.of(VetoOption.ACCEPT_COMMAND, VetoOption.EXEC_DECLINE);

    private static ToolCall call() {
        return new ToolCall("run_command", Map.of("command", "echo hi"));
    }

    @Test
    void pendingSnapshotRetainsSequenceAndRejectsStaleReplies() throws Exception {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var call = new ToolCall("run_command", Map.of("command", "echo hi"), "call");
        var future = registry.register("agent", "call", call, null, E2_OPTIONS, null);
        long seq = registry.sequence("agent", "call");
        var snapshot = registry.pendingFor("agent").getFirst();
        assertEquals(seq, snapshot.seq());
        assertEquals(
                List.of("ACCEPT_COMMAND", "EXEC_DECLINE", "DECLINE_AND_CONTINUE"),
                snapshot.options());
        assertFalse(registry.resolveReply("agent", "call", "ACCEPT_COMMAND", seq + 1));
        assertFalse(future.isDone());
        assertTrue(registry.resolveReply("agent", "call", "EXEC_DECLINE", seq));
        assertTrue(future.get(1, TimeUnit.SECONDS).isRefusal());
        assertFalse(registry.resolveReply("agent", "call", "ACCEPT_COMMAND", seq));
        registry.await("agent", "call");
        var next = registry.register("agent", "call", call, null, E2_OPTIONS, null);
        assertFalse(registry.resolveReply("agent", "call", "ACCEPT_COMMAND", seq));
        assertFalse(next.isDone());
        registry.declineAll("agent");
    }

    @Test
    void criticalHoldRejectsEvenTheOrdinaryContinueChoice() throws Exception {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var future = registry.register("agent", "call", call(), null, E2_OPTIONS, Danger.CRITICAL);
        var snapshot = registry.pendingFor("agent").getFirst();
        assertEquals(List.of("EXEC_DECLINE"), snapshot.options());
        assertTrue(registry.resolveReply("agent", "call", "DECLINE_AND_CONTINUE", snapshot.seq()));
        var result = future.get(1, TimeUnit.SECONDS);
        assertEquals(VetoOption.EXEC_DECLINE, result.option());
        assertEquals(InterceptResolution.Source.INVALID_RESPONSE, result.source());
    }

    @Test
    void sessionDeclineIncludesAllBoundAgentsAndExcludesOtherSessions() throws Exception {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var session = UUID.randomUUID();
        registry.setSession("primary", session);
        registry.setSession("child", session);
        registry.setSession("foreign", UUID.randomUUID());
        var primary = registry.register("primary", "call", call(), null, E2_OPTIONS, null);
        var child = registry.register("child", "call", call(), null, E2_OPTIONS, null);
        var foreign = registry.register("foreign", "call", call(), null, E2_OPTIONS, null);
        assertEquals(2, registry.declineSession(session));
        var refusal = primary.get(1, TimeUnit.SECONDS);
        assertTrue(refusal.isRefusal());
        assertEquals(InterceptResolution.Source.CLIENT_RESPONSE, refusal.source());
        assertTrue(child.get(1, TimeUnit.SECONDS).isRefusal());
        assertFalse(foreign.isDone());
        assertEquals(0, registry.declineSession(session));
        assertEquals(1, registry.declineAll("foreign"));
    }

    @Test
    void lifecycleCancellationIsNotAttributedToAUserClick() throws Exception {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var future = registry.register("agent", "cancel", call(), null, E2_OPTIONS, null);
        registry.declineAll("agent");
        var resolution = future.get(1, TimeUnit.SECONDS);
        assertEquals(InterceptResolution.Source.LIFECYCLE_CANCEL, resolution.source());
        assertTrue(resolution.refusalReason().contains("lifecycle"));
        var next = registry.register("agent", "client", call(), null, E2_OPTIONS, null);
        registry.resolveOption("agent", "client", "EXEC_DECLINE");
        assertEquals(
                InterceptResolution.Source.CLIENT_RESPONSE, next.get(1, TimeUnit.SECONDS).source());
    }

    @Test
    void resolveOptionAcceptsAValidOptionName() throws Exception {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        CompletableFuture<InterceptResolution> future =
                registry.register("agent-1", "call-1", call(), null, E2_OPTIONS, null);

        boolean resolved = registry.resolveOption("agent-1", "call-1", "ACCEPT_COMMAND");

        assertTrue(resolved, "resolveOption should return true for a pending veto");
        InterceptResolution resolution = future.get(1, TimeUnit.SECONDS);
        assertEquals(VetoOption.ACCEPT_COMMAND, resolution.option());
        assertEquals(VetoOption.ACCEPT_COMMAND.impliesMasking(), resolution.maskObservation());
    }

    @Test
    void resolveOptionIsCaseInsensitive() throws Exception {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        CompletableFuture<InterceptResolution> future =
                registry.register("agent-1", "call-2", call(), null, E2_OPTIONS, null);

        assertTrue(registry.resolveOption("agent-1", "call-2", "exec_decline"));
        assertEquals(VetoOption.EXEC_DECLINE, future.get(1, TimeUnit.SECONDS).option());
    }

    @Test
    void resolveOptionFailsSafeOnAnInvalidName() throws Exception {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        CompletableFuture<InterceptResolution> future =
                registry.register("agent-1", "call-3", call(), null, E2_OPTIONS, null);

        // An invalid choice resolves with the scenario's first refusal (EXEC_DECLINE) so the
        // agent unstucks fail-safe rather than executing a mis-approved call.
        assertTrue(registry.resolveOption("agent-1", "call-3", "not-a-real-option"));
        InterceptResolution resolution = future.get(1, TimeUnit.SECONDS);
        assertEquals(VetoOption.EXEC_DECLINE, resolution.option());
        assertTrue(resolution.option().isRefusal());
    }

    @Test
    void declineOptionResolvesWithTheFirstRefusal() throws Exception {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        CompletableFuture<InterceptResolution> future =
                registry.register("agent-1", "call-4", call(), null, E2_OPTIONS, null);

        assertTrue(registry.declineOption("agent-1", "call-4"));
        InterceptResolution resolution = future.get(1, TimeUnit.SECONDS);
        assertEquals(VetoOption.EXEC_DECLINE, resolution.option());
        assertTrue(resolution.option().isRefusal());
    }

    @Test
    void importChoicesAreSequenceBoundAndReconnectNeverShowsSource() {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var selection =
                new ToolCall(
                        "renamed",
                        Map.of(
                                "startLine",
                                1,
                                "startText",
                                "synthetic",
                                "endText",
                                "synthetic",
                                "label",
                                "synthetic"),
                        "select");
        var choices = registry.optionsFor(VetoScenario.CREDENTIAL_IMPORT);
        var future = registry.register("owner", "select", selection, null, choices, null);
        var snapshot = registry.pendingFor("owner").getFirst();
        assertEquals(VetoScenario.CREDENTIAL_IMPORT, snapshot.scenario());
        assertEquals(
                List.of("SAVE_TEMPORARY", "SAVE_PERMANENT", "DECLINE_IMPORT"), snapshot.options());
        assertEquals(Map.of("startLine", 1), snapshot.args());
        assertFalse(registry.resolveReply("owner", "select", "SAVE_PERMANENT", snapshot.seq() + 1));
        assertFalse(registry.resolveReply("other", "select", "SAVE_PERMANENT", snapshot.seq()));
        assertFalse(future.isDone());
        assertTrue(registry.resolveReply("owner", "select", "DECLINE_IMPORT", snapshot.seq()));
        assertEquals(VetoOption.DECLINE_IMPORT, registry.await("owner", "select").option());
        registry.register("owner", "select", selection, null, choices, null);
        assertFalse(registry.resolveReply("owner", "select", "SAVE_PERMANENT", snapshot.seq()));
        assertTrue(registry.resolveOption("owner", "select", "ACCEPT_GENERIC"));
        assertTrue(registry.await("owner", "select").isRefusal());
    }

    @Test
    void declineAndContinueIsAvailableForOrdinaryCalls() throws Exception {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        CompletableFuture<InterceptResolution> future =
                registry.register("agent-1", "call-continue", call(), null, E2_OPTIONS, null);

        assertTrue(
                registry.resolveOption(
                        "agent-1", "call-continue", VetoOption.DECLINE_AND_CONTINUE.name()));

        assertEquals(VetoOption.DECLINE_AND_CONTINUE, future.get(1, TimeUnit.SECONDS).option());
    }

    @Test
    void resolveOptionReturnsFalseWhenNoVetoPending() {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        assertFalse(
                registry.resolveOption("agent-1", "call-5", "ACCEPT_COMMAND"),
                "resolveOption should return false when no veto is pending");
    }

    @Test
    void declineOptionReturnsFalseWhenNoVetoPending() {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        assertFalse(
                registry.declineOption("agent-1", "call-6"),
                "declineOption should return false when no veto is pending");
    }

    @Test
    void resolveReturnsFalseWhenNoVetoPending() {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        assertFalse(
                registry.resolve(
                        "agent-1",
                        "call-7",
                        new InterceptResolution(VetoOption.EXEC_DECLINE, null)),
                "resolve should return false when no veto is pending");
    }

    @Test
    void duplicateRegistrationKeepsTheOriginalWaiter() {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var original = registry.register("agent", "call");
        long seq = registry.sequence("agent", "call");
        assertThrows(IllegalStateException.class, () -> registry.register("agent", "call"));
        assertEquals(seq, registry.sequence("agent", "call"));
        assertTrue(registry.resolveReply("agent", "call", "EXEC_DECLINE", seq));
        assertTrue(original.isDone());
    }

    @Test
    void driftPromptOffersRereadInsteadOfAReusableWriteGrant() {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var decision =
                registry.decide(
                        "agent",
                        new ToolCall("write_to_file", Map.of("absolutePath", "file")),
                        null,
                        new GatewayResult.DriftResult("file", "changed"));
        var prompt = assertInstanceOf(ApprovalDecision.Prompt.class, decision);
        assertEquals(VetoScenario.WRITE_DRIFT, prompt.scenario());
        assertEquals(
                List.of(VetoOption.ABORT_WRITE, VetoOption.REREAD, VetoOption.FORCE_OVERWRITE),
                prompt.options());
        assertTrue(VetoOption.REREAD.isRefusal());
        assertFalse(VetoOption.FORCE_OVERWRITE.createsGrant());
    }
}
