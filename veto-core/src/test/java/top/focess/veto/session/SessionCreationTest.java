package top.focess.veto.session;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Collections;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.NullSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import top.focess.command.CommandManager;
import top.focess.command.CommandPermission;
import top.focess.command.CommandResult;
import top.focess.veto.agent.AgentService;
import top.focess.veto.agent.SessionAgentRegistry;
import top.focess.veto.agent.continuation.RequestContinuationStore;
import top.focess.veto.agent.intercept.HitlRecordRepository;
import top.focess.veto.agent.screening.DeployerPolicy;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.screening.ProtectedSet;
import top.focess.veto.agent.screening.ProtectedSetResolver;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.agent.workspace.WorkspaceAdmissionPolicy;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.command.VetoCommandSender;
import top.focess.veto.command.commands.SessionCommand;
import top.focess.veto.event.EventManager;
import top.focess.veto.integration.plugins.PluginDataCleanup;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.integration.plugins.storage.ScopedPluginStorage;
import top.focess.veto.model.AgentEntity;
import top.focess.veto.model.AgentInstanceRepository;
import top.focess.veto.model.AgentPatternEntity;
import top.focess.veto.model.AgentPatternRepository;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.model.tier.ModelBinding;
import top.focess.veto.model.tier.ModelTierRegistry;
import top.focess.veto.security.HostPathInput;
import top.focess.veto.vault.TestUsers;
import top.focess.veto.vault.UserRegistry;

class SessionCreationTest {
    private final @NonNull UserRegistry users = TestUsers.registry();
    private final @NonNull SessionRepository sessions = mock();
    private final @NonNull AgentInstanceRepository agents = mock();
    private final @NonNull AgentPatternRepository patterns = mock();
    private final @NonNull PluginManager plugins = mock();
    private final @NonNull ModelTierRegistry tiers = mock();
    private final @NonNull DeployerPolicyConfiguration configuration =
            new DeployerPolicyConfiguration();
    private final @NonNull ProtectedSetResolver protectedSets = mock();
    private final @NonNull AgentService agentService = mock();
    private final @NonNull SessionService service =
            new SessionService(
                    sessions,
                    agents,
                    patterns,
                    agentService,
                    mock(SessionAgentRegistry.class),
                    mock(SessionHistoryLoader.class),
                    tiers,
                    new WorkspaceAdmissionPolicy(configuration, protectedSets, users),
                    mock(ScopedPluginStorage.class),
                    mock(HitlRecordRepository.class),
                    plugins,
                    mock(EventManager.class),
                    mock(PluginDataCleanup.class),
                    mock(RequestContinuationStore.class),
                    TestAgentSessions.create(sessions, agentService));

    @Test
    void tenantFilesystemFailureDoesNotRevealHostMapping(@TempDir @NonNull Path base)
            throws Exception {
        configuration.setDeployerPolicy(DeployerPolicy.TENANT);
        configuration.getTenant().setRoots(List.of(base.toString()));
        when(protectedSets.resolve(any(), any(UUID.class), any()))
                .thenReturn(new ProtectedSet(Set.of()));
        var ownerRoot = Files.createDirectory(base.resolve("alice"));
        Files.writeString(ownerRoot.resolve("project"), "existing file");
        var failure =
                assertThrows(
                        IllegalArgumentException.class,
                        () ->
                                service.createSession(
                                        TestUsers.ALICE, "coder", null, List.of("/0/project")));
        var message = failure.getMessage();
        if (message == null) throw new AssertionError("missing failure message");
        assertTrue(message.contains("/0/project"));
        assertFalse(message.contains(base.toString()));
    }

    @BeforeEach
    void persistence() {
        when(agentService.workspace()).thenReturn(Workspace.fromConfig("", "", "REAL"));
        when(patterns.findByNameAndUserId(eq("coder"), any(UUID.class)))
                .thenAnswer(
                        call ->
                                Optional.of(
                                        new AgentPatternEntity(
                                                "coder",
                                                "DEEPSEEK",
                                                "model",
                                                "prompt",
                                                call.getArgument(1))));
        when(tiers.resolve(any(UUID.class), any()))
                .thenReturn(
                        new ModelBinding(
                                ProviderType.DEEPSEEK, "model", "profile", 0.7, 4096, null));
        when(sessions.save(any(SessionEntity.class))).thenAnswer(call -> call.getArgument(0));
        when(agents.save(any(AgentEntity.class))).thenAnswer(call -> call.getArgument(0));
    }

    @Test
    void directoryCreationRejectsOtherUserIdsClaimAndUnsafeNames(@TempDir @NonNull Path tempDir)
            throws IOException {
        var occupied = tempDir.resolve("occupied");
        when(sessions.findMountedWorkspaceBindingsExcept(TestUsers.ALICE))
                .thenReturn(List.of(occupied.toString()));
        assertThrows(
                SecurityException.class,
                () -> service.createWorkspaceDirectory(TestUsers.ALICE, tempDir, "occupied"));
        assertThrows(
                IllegalArgumentException.class,
                () -> service.createWorkspaceDirectory(TestUsers.ALICE, tempDir, "../escaped"));
        assertFalse(Files.exists(occupied));
        var created = service.createWorkspaceDirectory(TestUsers.ALICE, tempDir, "available");
        assertEquals(tempDir.resolve("available").toRealPath(), created);
        assertTrue(Files.isDirectory(created));
        verify(sessions, never()).save(any(SessionEntity.class));
    }

    @Test
    void anotherUserIdCannotClaimEqualParentOrChildRoots(@TempDir @NonNull Path tempDir) {
        var existingRoot = tempDir.resolve("occupied");
        when(sessions.findMountedWorkspaceBindingsExcept(TestUsers.ALICE))
                .thenReturn(List.of(existingRoot.toString()));
        for (var root : List.of(existingRoot, tempDir, existingRoot.resolve("child"))) {
            assertThrows(
                    IllegalArgumentException.class,
                    () ->
                            service.createSession(
                                    TestUsers.ALICE, "coder", null, List.of(root.toString())));
        }
        assertFalse(Files.exists(existingRoot));
        verify(sessions, never()).save(any(SessionEntity.class));
        verifyNoInteractions(agents);
    }

    @Test
    void ownerCanReuseWorkspaceAndDefaultsSelectNoPlugins(@TempDir @NonNull Path tempDir) {
        var root = tempDir.resolve("project");
        var first = service.createSession(TestUsers.ALICE, "coder", null, List.of(root.toString()));
        var second =
                service.createSession(TestUsers.ALICE, "coder", null, List.of(root.toString()));
        assertEquals(first.getWorkspaceRoots(), second.getWorkspaceRoots());
        assertTrue(Files.isDirectory(root));
        assertEquals(List.of(), second.getPluginBindings());
        verify(plugins, times(2)).selection(List.of());
        verify(sessions, times(2)).findMountedWorkspaceBindingsExcept(TestUsers.ALICE);
    }

    @Test
    void invalidPluginSelectionDoesNotCreateDirectories(@TempDir @NonNull Path tempDir) {
        var root = tempDir.resolve("project");
        when(plugins.selection(anyList()))
                .thenThrow(new IllegalArgumentException("unavailable plugin"));
        assertThrows(
                IllegalArgumentException.class,
                () ->
                        service.createSession(
                                TestUsers.ALICE, "coder", null, List.of(root.toString())));
        assertFalse(Files.exists(root));
        verify(sessions, never()).save(any(SessionEntity.class));
        verifyNoInteractions(agents);
    }

    @Test
    void failedAgentSaveRemovesOnlyNewEmptyDirectories(@TempDir @NonNull Path base) {
        var root = base.resolve("new-parent").resolve("project");
        when(agents.save(any(AgentEntity.class))).thenThrow(new IllegalStateException("failed"));

        assertThrows(
                IllegalStateException.class,
                () ->
                        service.createSession(
                                TestUsers.ALICE, "coder", null, List.of(root.toString())));

        assertTrue(Files.isDirectory(base));
        assertFalse(Files.exists(base.resolve("new-parent")));
    }

    @Test
    void malformedPersistedRootDoesNotHideValidClaim(@TempDir @NonNull Path base) {
        var claimed = base.resolve("claimed");
        when(sessions.findMountedWorkspaceBindingsExcept(TestUsers.ALICE))
                .thenReturn(List.of("relative/path," + claimed));

        assertEquals(
                List.of(HostPathInput.canonicalForCreation(claimed, "workspace")),
                service.claimedWorkspaceRootsExcept(TestUsers.ALICE));
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void symlinkAliasCannotBypassAnotherUserIdsClaim(
            boolean defaultBinding, @TempDir @NonNull Path tempDir) throws Exception {
        var existingRoot = Files.createDirectory(tempDir.resolve("occupied"));
        var alias = tempDir.resolve("alias");
        try {
            Files.createSymbolicLink(alias, existingRoot);
        } catch (IOException | UnsupportedOperationException e) {
            Assumptions.assumeTrue(
                    false, "host does not permit directory symlinks: " + e.getMessage());
        }
        String roots = existingRoot.toString();
        Path target = alias;
        if (defaultBinding) {
            when(agentService.workspace())
                    .thenReturn(Workspace.fromConfig(alias.toString(), "", "REAL"));
            roots = null;
            target = existingRoot;
        }
        when(sessions.findMountedWorkspaceBindingsExcept(TestUsers.ALICE))
                .thenReturn(Collections.singletonList(roots));
        String child = target.resolve("child").toString();
        assertThrows(
                IllegalArgumentException.class,
                () -> service.createSession(TestUsers.ALICE, "coder", null, List.of(child)));
        assertFalse(Files.exists(existingRoot.resolve("child")));
        verify(sessions, never()).save(any(SessionEntity.class));
    }

    @ParameterizedTest
    @NullSource
    @ValueSource(strings = {" \t "})
    void legacyBindingReservesTheConfiguredDefaultRoots(
            String storedRoots, @TempDir @NonNull Path tempDir) throws IOException {
        var first = Files.createDirectory(tempDir.resolve("first")).toRealPath();
        var second = Files.createDirectory(tempDir.resolve("second")).toRealPath();
        when(agentService.workspace())
                .thenReturn(Workspace.fromConfig("", first + "," + second, "REAL"));
        when(sessions.findMountedWorkspaceBindingsExcept(TestUsers.ALICE))
                .thenReturn(Collections.singletonList(storedRoots));

        assertEquals(List.of(first, second), service.claimedWorkspaceRootsExcept(TestUsers.ALICE));
        var child = second.resolve("child");
        assertThrows(
                IllegalArgumentException.class,
                () ->
                        service.createSession(
                                TestUsers.ALICE, "coder", null, List.of(child.toString())));
        assertThrows(
                SecurityException.class,
                () -> service.createWorkspaceDirectory(TestUsers.ALICE, second, "child"));
        assertFalse(Files.exists(child));
        verify(sessions, never()).save(any(SessionEntity.class));
    }

    @Test
    void emptyBindingDoesNotClaimTheConfiguredDefault(@TempDir @NonNull Path tempDir) {
        when(agentService.workspace())
                .thenReturn(Workspace.fromConfig(tempDir.toString(), "", "REAL"));
        when(sessions.findMountedWorkspaceBindingsExcept(TestUsers.ALICE)).thenReturn(List.of(""));

        var child = tempDir.resolve("child");
        service.createSession(TestUsers.ALICE, "coder", null, List.of(child.toString()));
        assertTrue(Files.isDirectory(child));
    }

    @Test
    void tenantBackendCwdConvenienceCreationUsesMappedWorkspace() throws Exception {
        var cwd = Path.of(System.getProperty("user.dir", ".")).toRealPath();
        var ownerBase = cwd.getParent();
        if (ownerBase == null)
            throw new AssertionError("test checkout must have an userId and deployment parent");
        var deploymentBase = ownerBase.getParent();
        var ownerName = ownerBase.getFileName();
        if (deploymentBase == null || ownerName == null)
            throw new AssertionError("test checkout must have an userId and deployment parent");
        var userId = TestUsers.ALICE;
        var account = users.findByUserId(userId).orElseThrow();
        when(account.getUsername()).thenReturn(ownerName.toString());
        configuration.setDeployerPolicy(DeployerPolicy.TENANT);
        configuration.getTenant().setRoots(List.of(deploymentBase.toString()));
        when(protectedSets.resolve(any(), any(UUID.class), any())).thenReturn(ProtectedSet.empty());

        var created = service.createSession(userId, "coder");

        assertEquals(cwd.toString(), created.getWorkspaceRoots());
        assertEquals(userId, created.getUserId());
        verify(sessions, times(2)).save(created);
    }

    @Test
    void tenantTerminalPersistsNativeCwdAndRetainsItForActivation(@TempDir @NonNull Path base)
            throws Exception {
        var cwd = Files.createDirectories(base.resolve("alice/project")).toRealPath().toString();
        configuration.setDeployerPolicy(DeployerPolicy.TENANT);
        configuration.getTenant().setRoots(List.of(base.toString()));
        when(protectedSets.resolve(any(), any(UUID.class), any())).thenReturn(ProtectedSet.empty());
        var terminalService = spy(service);
        doReturn(Optional.of(new LlmConfig(ProviderType.DEEPSEEK, "model", "profile")))
                .when(terminalService)
                .activate(eq("term-1"), any(UUID.class), eq(TestUsers.ALICE), eq(cwd));
        VetoCommandSender sender = mock(VetoCommandSender.class);
        when(sender.hasPermission(any(CommandPermission.class))).thenReturn(true);
        when(sender.isLoggedIn()).thenReturn(true);
        when(sender.requireUserId()).thenReturn(TestUsers.ALICE);
        when(sender.terminalId()).thenReturn("term-1");
        when(sender.cwd()).thenReturn(cwd);
        var manager = new CommandManager();
        manager.register(
                new SessionCommand(
                        terminalService,
                        new WorkspaceAdmissionPolicy(configuration, protectedSets, users)));

        assertEquals(
                CommandResult.ALLOW,
                manager.dispatch(sender, "session create coder terminal").result());
        verify(terminalService)
                .createSession(
                        TestUsers.ALICE,
                        "coder",
                        "terminal",
                        List.of("/0/project"),
                        0,
                        ToolResultPresentationMode.BASIC,
                        List.of());
        var created = ArgumentCaptor.forClass(SessionEntity.class);
        verify(sessions, times(2)).save(created.capture());
        var saved = created.getValue();
        assertEquals(cwd, saved.getWorkspaceRoots());
        assertEquals(TestUsers.ALICE, saved.getUserId());
        verify(terminalService)
                .activate("term-1", UUID.fromString(saved.getId()), TestUsers.ALICE, cwd);

        when(sender.cwd())
                .thenReturn(Files.createDirectories(base.resolve("bob/project")).toString());
        clearInvocations(terminalService, sessions);
        assertEquals(
                CommandResult.REFUSE,
                manager.dispatch(sender, "session create coder terminal").result());
        verifyNoInteractions(terminalService, sessions);
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void concurrentClaimWaitsForCommitOrRollback(boolean committed, @TempDir @NonNull Path tempDir)
            throws Exception {
        var root = tempDir.resolve("project");
        var persisted = new AtomicReference<SessionEntity>();
        when(sessions.findMountedWorkspaceBindingsExcept(any(UUID.class)))
                .thenAnswer(
                        call -> {
                            var claim = persisted.get();
                            return claim == null || claim.getUserId().equals(call.getArgument(0))
                                    ? List.of()
                                    : Collections.singletonList(claim.getWorkspaceRoots());
                        });
        var secondValidated = new CountDownLatch(1);
        when(tiers.resolve(eq(TestUsers.BOB), any()))
                .thenAnswer(
                        call -> {
                            secondValidated.countDown();
                            return new ModelBinding(
                                    ProviderType.DEEPSEEK, "model", "profile", 0.7, 4096, null);
                        });
        var executor = Executors.newSingleThreadExecutor();
        TransactionSynchronizationManager.initSynchronization();
        TransactionSynchronizationManager.setActualTransactionActive(true);
        try {
            var first =
                    service.createSession(TestUsers.ALICE, "coder", null, List.of(root.toString()));
            var second =
                    executor.submit(
                            () ->
                                    service.createSession(
                                            TestUsers.BOB,
                                            "coder",
                                            null,
                                            List.of(root.toString())));
            assertTrue(secondValidated.await(5, TimeUnit.SECONDS));
            assertThrows(TimeoutException.class, () -> second.get(100, TimeUnit.MILLISECONDS));
            if (committed) persisted.set(first);
            for (var synchronization : TransactionSynchronizationManager.getSynchronizations()) {
                synchronization.afterCompletion(
                        committed
                                ? TransactionSynchronization.STATUS_COMMITTED
                                : TransactionSynchronization.STATUS_ROLLED_BACK);
            }
            TransactionSynchronizationManager.clear();
            if (committed) {
                var failure =
                        assertThrows(
                                ExecutionException.class, () -> second.get(5, TimeUnit.SECONDS));
                assertInstanceOf(IllegalArgumentException.class, failure.getCause());
            } else {
                assertEquals(TestUsers.BOB, second.get(5, TimeUnit.SECONDS).getUserId());
            }
        } finally {
            if (TransactionSynchronizationManager.isSynchronizationActive()) {
                for (var synchronization :
                        TransactionSynchronizationManager.getSynchronizations()) {
                    synchronization.afterCompletion(TransactionSynchronization.STATUS_ROLLED_BACK);
                }
            }
            TransactionSynchronizationManager.clear();
            assertTrue(executor.shutdownNow().isEmpty());
            assertTrue(executor.awaitTermination(5, TimeUnit.SECONDS));
        }
    }
}
