package top.focess.veto.agent.tool;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;
import org.junit.jupiter.api.Test;
import top.focess.veto.agent.capability.ImportedCredentialLeases;
import top.focess.veto.agent.intercept.ApprovalDecision;
import top.focess.veto.agent.intercept.GatewayResult;
import top.focess.veto.agent.intercept.HitlRegistry;
import top.focess.veto.agent.intercept.ToolExecutionPermit;
import top.focess.veto.agent.intercept.VetoOption;
import top.focess.veto.agent.screening.Screening;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.screening.Relevance;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.builtin.tools.ReadGitHubRepositoryTool;
import top.focess.veto.bus.SessionActions;
import top.focess.veto.integration.plugins.PluginTestSupport;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.vault.KeysteadVault;
import top.focess.veto.vault.TestUsers;

class ImportedCredentialLeasesTest {
    @Test
    void temporaryMarkerRequiresFreshApprovalAndCannotChangeArgument() {
        var vault = mock(KeysteadVault.class);
        var sessions = mock(SessionRepository.class);
        var row = new SessionEntity(TestUsers.ALICE, "session");
        var id = UUID.fromString(row.getId());
        var owner = new Scope.AgentScope(TestUsers.ALICE, row.getId(), "agent");
        when(sessions.findById(row.getId())).thenReturn(Optional.of(row));
        when(vault.isUnlocked(TestUsers.ALICE)).thenReturn(true);
        var source = mock(SessionPlugins.class);
        String ref = "s_0123456789abcdef0123456789abcdef";
        var buffer = new AtomicReference<char[]>();
        when(source.copyTemporaryCredential(owner, ref, "github"))
                .thenAnswer(
                        invocation -> {
                            char[] copy = "temporary".toCharArray();
                            buffer.set(copy);
                            return copy;
                        });
        var leases =
                new ImportedCredentialLeases(
                        vault,
                        sessions,
                        PluginTestSupport.providerOf(null),
                        PluginTestSupport.providerOf(source));
        var hitl = new HitlRegistry(null, mock(SessionActions.class));
        try (var tool = new ReadGitHubRepositoryTool()) {
            var definition = ToolSchemaCompiler.compileNative(tool);
            var workspace = Workspace.fromConfig("", "", "REAL");
            for (var raw :
                    List.of(
                            "[SECRET_REF:" + ref + "]",
                            ref,
                            "prefix" + ref,
                            "[SECRET_REF:" + ref + "]suffix",
                            "s_1234",
                            "literal")) {
                var call =
                        new ToolCall(
                                tool.getName(),
                                Map.of("credentialRef", raw, "repositoryName", ref),
                                "call");
                var permit =
                        ToolExecutionPermit.capture(call, definition, workspace)
                                .withCaller("agent", TestUsers.ALICE, id);
                var safe =
                        new GatewayResult.Screened(
                                new Screening(Relevance.HIGH, Danger.SAFE, false, "safe"), permit);
                var decision =
                        assertInstanceOf(
                                ApprovalDecision.Prompt.class,
                                hitl.decide("agent", call, definition, safe));
                assertEquals(
                        List.of(VetoOption.ACCEPT_GENERIC, VetoOption.GENERIC_DECLINE),
                        decision.options());
                var blocked =
                        new GatewayResult.Screened(
                                new Screening(Relevance.HIGH, Danger.CRITICAL, false, "blocked"),
                                permit);
                assertInstanceOf(
                        ApprovalDecision.Refused.class,
                        hitl.decide("agent", call, definition, blocked));
                var context =
                        new ToolCallContext(
                                "agent",
                                TestUsers.ALICE,
                                id,
                                ToolResultPresentationMode.BASIC,
                                permit);
                ToolCallContextHolder.set(context);
                ToolCallContextHolder.setCurrentCallId("call");
                try {
                    assertThrows(SecurityException.class, () -> leases.open("repositoryName"));
                    if (raw.equals(ref) || raw.equals("[SECRET_REF:" + ref + "]")) {
                        try (var lease = leases.open("credentialRef")) {
                            assertThrows(
                                    IllegalStateException.class,
                                    () ->
                                            lease.use(
                                                    chars -> {
                                                        assertEquals(
                                                                "temporary", new String(chars));
                                                        throw new IllegalStateException(
                                                                "consumer failed");
                                                    }));
                        }
                        assertArrayEquals(new char[9], buffer.get());
                        assertThrows(SecurityException.class, () -> leases.open("credentialRef"));
                    } else
                        assertThrows(SecurityException.class, () -> leases.open("credentialRef"));
                } finally {
                    ToolCallContextHolder.clear();
                }
            }
            verify(source, times(2)).copyTemporaryCredential(owner, ref, "github");
            verify(vault, never()).withImportedCredential(any(), any(), any(), any());
        }
    }

    @Test
    void leaseIsExactInvocationConfinedWipedAndRevoked() {
        KeysteadVault vault = mock(KeysteadVault.class);
        SessionRepository sessions = mock(SessionRepository.class);
        var row = new SessionEntity(TestUsers.ALICE, "test");
        var id = UUID.fromString(row.getId());
        when(sessions.findById(row.getId())).thenReturn(Optional.of(row));
        when(vault.isUnlocked(TestUsers.ALICE)).thenReturn(true);
        var reference = "cred_01234567-89ab-cdef-0123-456789abcdef";
        doAnswer(
                        invocation -> {
                            Consumer<char[]> use = invocation.getArgument(3);
                            if (use == null) throw new AssertionError();
                            use.accept("secret".toCharArray());
                            return null;
                        })
                .when(vault)
                .withImportedCredential(
                        eq(new Scope.AgentScope(TestUsers.ALICE, row.getId(), "agent")),
                        eq(reference),
                        eq("github"),
                        any());
        var leases =
                new ImportedCredentialLeases(
                        vault,
                        sessions,
                        PluginTestSupport.providerOf(null),
                        PluginTestSupport.providerOf(null));
        var tool = new ReadGitHubRepositoryTool();
        var call = new ToolCall(tool.getName(), Map.of("credentialRef", reference), "call");
        var user = TestUsers.ALICE;
        var permit =
                ToolExecutionPermit.capture(
                                call,
                                ToolSchemaCompiler.compileNative(tool),
                                Workspace.fromConfig("", "", "REAL"))
                        .withCaller("agent", user, id);
        var context =
                new ToolCallContext("agent", user, id, ToolResultPresentationMode.BASIC, permit);
        ToolCallContextHolder.set(context);
        ToolCallContextHolder.setCurrentCallId("call");
        try {
            assertThrows(SecurityException.class, () -> leases.open("unknown"));
            assertThrows(SecurityException.class, () -> leases.open("repositoryOwner"));
            var lease = leases.open("credentialRef");
            when(sessions.findById(row.getId()))
                    .thenReturn(Optional.of(new SessionEntity(TestUsers.BOB, "other")));
            assertThrows(SecurityException.class, () -> lease.use(value -> fail("Wrong owner")));
            when(sessions.findById(row.getId())).thenReturn(Optional.of(row));
            var seen = new AtomicReference<char[]>();
            lease.use(
                    value -> {
                        assertEquals("secret", new String(value));
                        seen.set(value);
                    });
            var wiped = seen.get();
            if (wiped == null) throw new AssertionError();
            assertArrayEquals(new char[6], wiped);
            ToolCallContextHolder.setCurrentCallId("different");
            assertThrows(SecurityException.class, () -> lease.use(value -> fail("Replayed lease")));
            ToolCallContextHolder.setCurrentCallId("call");
            when(sessions.findById(row.getId()))
                    .thenReturn(Optional.of(new SessionEntity(TestUsers.BOB, "other")));
            assertThrows(
                    SecurityException.class, () -> lease.use(value -> fail("Wrong session owner")));
            when(sessions.findById(row.getId())).thenReturn(Optional.of(row));
            ImportedCredentialLeases.releaseInvocation(context);
            assertThrows(
                    SecurityException.class, () -> lease.use(value -> fail("Ended invocation")));
            verify(vault, times(1))
                    .withImportedCredential(
                            eq(new Scope.AgentScope(TestUsers.ALICE, row.getId(), "agent")),
                            eq(reference),
                            eq("github"),
                            any());
        } finally {
            ToolCallContextHolder.clear();
            tool.close();
        }
    }
}
