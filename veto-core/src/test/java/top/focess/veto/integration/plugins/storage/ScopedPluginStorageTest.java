package top.focess.veto.integration.plugins.storage;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import java.lang.reflect.InvocationTargetException;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import org.jspecify.annotations.NonNull;
import org.jspecify.annotations.Nullable;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.orm.jpa.JpaTransactionManager;
import org.springframework.orm.jpa.LocalContainerEntityManagerFactoryBean;
import org.springframework.orm.jpa.SharedEntityManagerCreator;
import org.springframework.orm.jpa.vendor.HibernateJpaVendorAdapter;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.server.ResponseStatusException;
import top.focess.veto.agent.SessionAgentRegistry;
import top.focess.veto.agent.tool.ToolCallContextHolder;
import top.focess.veto.api.plugin.PluginBinding;
import top.focess.veto.api.plugin.PluginIdentity;
import top.focess.veto.api.plugin.PluginScope;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.VetoPlugin;
import top.focess.veto.api.plugin.contract.FrontendContribution;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.contract.PluginFailure;
import top.focess.veto.api.plugin.contract.StandardContributionPoints;
import top.focess.veto.api.plugin.contribution.Contribution;
import top.focess.veto.api.plugin.contribution.ContributionCatalog;
import top.focess.veto.api.plugin.contribution.ContributionSource;
import top.focess.veto.api.plugin.storage.PluginStorage;
import top.focess.veto.controller.AuthorizationTestSupport;
import top.focess.veto.controller.PluginDataController;
import top.focess.veto.controller.PluginFrontendController;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.integration.plugins.PluginRegistry;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.plugin.runtime.ManagedPlugin;
import top.focess.veto.util.Nullness;
import top.focess.veto.vault.ExecutionSecurity;
import top.focess.veto.vault.TestUsers;
import top.focess.veto.vault.UserEntity;

class ScopedPluginStorageTest {
    private @NonNull LocalContainerEntityManagerFactoryBean factory =
            new LocalContainerEntityManagerFactoryBean();
    private @NonNull EntityManager database = mock();
    private @NonNull TransactionTemplate transactions = new TransactionTemplate();
    private @NonNull ScopedPluginStorage host = mock();
    private @NonNull ManagedPlugin plugin = mock();
    private @NonNull PluginStorage first = mock();
    private @NonNull PluginStorage second = mock();
    private @NonNull UUID userId = UUID.randomUUID();
    private @NonNull String session = UUID.randomUUID().toString();
    private static final PluginStorage.@NonNull Document VALUE =
            new PluginStorage.Document(1, new JsonValue.StringValue("payload"));

    @BeforeEach
    void setup() {
        var source =
                new DriverManagerDataSource(
                        "jdbc:h2:mem:" + UUID.randomUUID() + ";DB_CLOSE_DELAY=-1", "sa", "");
        factory.setDataSource(source);
        factory.setPackagesToScan("top.focess.veto");
        factory.setJpaVendorAdapter(new HibernateJpaVendorAdapter());
        factory.setJpaPropertyMap(Map.of("hibernate.hbm2ddl.auto", "create-drop"));
        factory.afterPropertiesSet();
        var entityManagerFactory = Nullness.requireNonNull(factory.getObject());
        database = SharedEntityManagerCreator.createSharedEntityManager(entityManagerFactory);
        var manager = new JpaTransactionManager(entityManagerFactory);
        transactions = new TransactionTemplate(manager);
        host = new ScopedPluginStorage(database, manager, new ObjectMapper(), 1000);
        plugin = plugin("one");
        first = host.bind(plugin);
        second = host.bind(plugin("two"));
        transactions.executeWithoutResult(
                status -> {
                    var user =
                            new UserEntity(
                                    "alice", new byte[0], new byte[0], "USER", Instant.now());
                    userId = user.getUserId();
                    database.persist(user);
                    var row = new SessionEntity(userId, "test", "D:/workspace");
                    session = row.getId();
                    row.setPluginBindings(
                            List.of(
                                    new PluginBinding("one", "1.0.0", "1.0.0"),
                                    new PluginBinding("two", "1.0.0", "1.0.0")));
                    database.persist(row);
                });
    }

    private @NonNull ManagedPlugin plugin(@NonNull String id) {
        ManagedPlugin result = mock(ManagedPlugin.class);
        VetoPlugin implementation = mock(VetoPlugin.class);
        when(result.identity()).thenReturn(new PluginIdentity(id, "1.0.0"));
        when(result.implementation()).thenReturn(implementation);
        when(result.binding()).thenCallRealMethod();
        when(result.historicalIds()).thenReturn(Set.of());
        when(result.matchesBinding(any())).thenCallRealMethod();
        when(result.state()).thenReturn(PluginState.ACTIVE);
        return result;
    }

    @AfterEach
    void close() {
        factory.destroy();
    }

    private PluginStorage.@NonNull Grant<Scope.@NonNull SessionScope> scope(
            @NonNull PluginStorage storage) {
        var invocation = new PluginInvocationContext(userId, session);
        try {
            return storage.currentSession();
        } finally {
            invocation.close();
        }
    }

    private static <T> @NonNull T required(@Nullable T value) {
        if (value == null) throw new AssertionError("Transaction returned no result");
        return value;
    }

    @Test
    void retainedRecordsRemainVisibleAndExportableWithoutTheirPlugin() {
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        try {
            var user = first.currentUser();
            first.user(user).put("retained-user", null, VALUE);
            first.session(scope(first)).put("retained-session", null, VALUE);
            first.application().put("retained-application", null, VALUE);

            var manager = mock(PluginManager.class);
            var registry = mock(PluginRegistry.class);
            when(manager.registry()).thenReturn(registry);
            when(registry.canonicalId(anyString()))
                    .thenAnswer(invocation -> invocation.getArgument(0, String.class));
            when(registry.plugin(anyString()))
                    .thenThrow(new IllegalArgumentException("Unknown plugin identity"));
            when(registry.disabled()).thenReturn(List.of());
            when(registry.declined()).thenReturn(List.of());
            var data =
                    new PluginDataController(
                            new RetainedPluginData(database, manager),
                            AuthorizationTestSupport.authorizer(TestUsers.ADMIN::equals));
            var userPage =
                    required(
                            transactions.execute(
                                    status ->
                                            data.list(PluginScope.USER, null, null, 1).getBody()));
            assertEquals(1, userPage.entries().size());
            var userRecord = userPage.entries().getFirst();
            assertEquals("one", userRecord.pluginId());
            assertEquals(RetainedPluginData.Presence.ABSENT, userRecord.presence());
            assertEquals(RetainedPluginData.Interpretation.OPAQUE, userRecord.interpretation());
            assertFalse(
                    new ObjectMapper().valueToTree(userPage).path("entries").get(0).has("payload"));
            assertEquals(
                    "\"payload\"",
                    required(transactions.execute(status -> data.export(userRecord.id()).getBody()))
                            .payload());
            assertEquals(
                    1,
                    required(
                                    transactions.execute(
                                            status ->
                                                    data.list(PluginScope.SESSION, null, null, 10)
                                                            .getBody()))
                            .entries()
                            .size());
            assertThrows(
                    ResponseStatusException.class,
                    () -> data.list(PluginScope.APPLICATION, null, null, 10));

            SecurityContextHolder.setContext(ExecutionSecurity.contextFor(TestUsers.BOB));
            assertTrue(
                    required(
                                    transactions.execute(
                                            status ->
                                                    data.list(PluginScope.USER, null, null, 10)
                                                            .getBody()))
                            .entries()
                            .isEmpty());
            var denied =
                    assertThrows(
                            ResponseStatusException.class,
                            () ->
                                    transactions.execute(
                                            status -> data.export(userRecord.id()).getBody()));
            assertEquals(404, denied.getStatusCode().value());

            SecurityContextHolder.setContext(ExecutionSecurity.contextFor(TestUsers.ADMIN));
            var application =
                    required(
                            transactions.execute(
                                    status ->
                                            data.list(PluginScope.APPLICATION, null, null, 10)
                                                    .getBody()));
            assertEquals(1, application.entries().size());
            assertEquals(
                    "\"payload\"",
                    required(
                                    transactions.execute(
                                            status ->
                                                    data.export(
                                                                    application
                                                                            .entries()
                                                                            .getFirst()
                                                                            .id())
                                                            .getBody()))
                            .payload());
        } finally {
            SecurityContextHolder.clearContext();
        }
    }

    @Test
    void preparationAndPresentationCannotMutateAnyStorageScope() {
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        PluginStorage.Grant<Scope.@NonNull UserScope> user;
        try {
            user = first.currentUser();
        } finally {
            SecurityContextHolder.clearContext();
        }
        var stores = List.of(first.application(), first.user(user), first.session(scope(first)));
        for (var store : stores) {
            var original = store.put("existing", null, VALUE);
            ToolCallContextHolder.withoutEffects(
                    () -> {
                        assertThrows(SecurityException.class, () -> store.put("new", null, VALUE));
                        assertThrows(
                                SecurityException.class,
                                () -> store.delete("existing", original.revision()));
                        ToolCallContextHolder.withoutEffects(
                                () -> {
                                    assertThrows(
                                            SecurityException.class,
                                            () -> store.put("nested", null, VALUE));
                                    return true;
                                });
                        assertThrows(
                                SecurityException.class,
                                () -> store.put("after-nested", null, VALUE));
                        return true;
                    });
            assertTrue(store.get("existing").isPresent());
            assertTrue(store.get("new").isEmpty());
            store.delete("existing", original.revision());
        }
    }

    @Test
    void authenticatedFrontendActionReceivesItsSessionStoreAndRestoresContext() throws Exception {
        var frontend =
                new FrontendContribution() {
                    public @NonNull String module() {
                        return "export default {}";
                    }

                    public @NonNull JsonValue handle(
                            Scope.@NonNull AgentScope scope,
                            @NonNull String action,
                            JsonValue.@NonNull ObjectValue arguments)
                            throws PluginFailure {
                        PluginStorage.Store store = first.session(first.currentSession());
                        if (action.equals("fail"))
                            throw new PluginFailure(PluginFailure.Code.INVALID_ARGUMENTS);
                        store.put("frontend", null, VALUE);
                        return new JsonValue.StringValue("saved");
                    }
                };
        var catalog =
                new ContributionCatalog.Builder()
                        .define(StandardContributionPoints.FRONTEND, ignored -> {})
                        .stage(
                                new ContributionSource(
                                        "one", "1.0.0", ContributionSource.Origin.PLUGIN),
                                List.of(
                                        Contribution.of(
                                                StandardContributionPoints.FRONTEND,
                                                "panel",
                                                frontend)))
                        .freeze();
        SessionRepository sessions = mock(SessionRepository.class);
        SessionPlugins selected = mock(SessionPlugins.class);
        PluginManager plugins = mock(PluginManager.class);
        var row = database.find(SessionEntity.class, session);
        when(sessions.findByIdAndUserId(session, userId))
                .thenReturn(Optional.of(Nullness.requireNonNull(row)));
        when(selected.bindings(session))
                .thenReturn(List.of(new PluginBinding("one", "1.0.0", "1.0.0")));
        when(selected.status(session))
                .thenReturn(
                        List.of(
                                new SessionPlugins.BoundPluginStatus(
                                        "one",
                                        "One",
                                        List.of(),
                                        "1.0.0",
                                        "1.0.0",
                                        true,
                                        SessionPlugins.BoundPluginAvailability.AVAILABLE)));
        var publication = mock(PluginRegistry.class);
        when(publication.canonicalId("one")).thenReturn("one");
        when(publication.entries(StandardContributionPoints.FRONTEND))
                .thenReturn(catalog.entries(StandardContributionPoints.FRONTEND));
        when(publication.plugin("one")).thenReturn(plugin);
        when(plugins.registry()).thenReturn(publication);
        when(plugin.execute(any()))
                .thenAnswer(
                        invocation -> {
                            ManagedPlugin.Operation<?> operation = invocation.getArgument(0);
                            if (operation == null) throw new AssertionError("Missing operation");
                            return operation.run();
                        });
        SessionAgentRegistry agents = mock(SessionAgentRegistry.class);
        when(agents.records(UUID.fromString(session)))
                .thenReturn(
                        List.of(
                                new SessionAgentRegistry.AgentSummary(
                                        "agent",
                                        "Offline agent",
                                        null,
                                        null,
                                        null,
                                        null,
                                        false,
                                        null,
                                        null,
                                        null,
                                        null,
                                        true,
                                        null)));
        var controller =
                new PluginFrontendController(
                        AuthorizationTestSupport.authorizer(user -> false),
                        sessions,
                        selected,
                        plugins,
                        agents);
        var outer = new PluginInvocationContext(userId, "outer");
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        try {
            controller.act(
                    session,
                    new PluginFrontendController.ActionRequest(
                            "one:panel", "agent", "save", new ObjectMapper().createObjectNode()));
            assertSame(outer, Nullness.requireNonNull(PluginInvocationContext.current()));
            assertThrows(
                    ResponseStatusException.class,
                    () ->
                            controller.act(
                                    session,
                                    new PluginFrontendController.ActionRequest(
                                            "one:panel",
                                            "agent",
                                            "fail",
                                            new ObjectMapper().createObjectNode())));
            assertSame(outer, Nullness.requireNonNull(PluginInvocationContext.current()));
        } finally {
            outer.close();
            SecurityContextHolder.clearContext();
        }
        assertThrows(SecurityException.class, first::currentSession);
        assertTrue(first.session(scope(first)).get("frontend").isPresent());
    }

    @Test
    void readsWithinTheOuterTransactionSeeCasUpdateAndRecreation() {
        var store = first.session(scope(first));
        var initial = store.put("transaction", null, VALUE);
        transactions.executeWithoutResult(
                status -> {
                    assertEquals(VALUE, store.get("transaction").orElseThrow().document());
                    var updated =
                            store.put(
                                    "transaction",
                                    initial.revision(),
                                    new PluginStorage.Document(
                                            2, new JsonValue.StringValue("updated")));
                    assertEquals(updated, store.get("transaction").orElseThrow());
                    store.delete("transaction", updated.revision());
                    assertTrue(store.get("transaction").isEmpty());
                    var recreated = store.put("transaction", null, VALUE);
                    assertEquals(recreated, store.get("transaction").orElseThrow());
                });
    }

    @Test
    void scopesAndNamespacesAreBoundAndUnforgeable() {
        var authorized = scope(first);
        var a = first.session(authorized);
        var b = second.session(scope(second));
        a.put("same", null, VALUE);
        first.application().put("same", null, VALUE);
        assertTrue(b.get("same").isEmpty());
        assertThrows(SecurityException.class, () -> second.session(authorized));
        assertThrows(
                SecurityException.class,
                () ->
                        first.session(
                                new PluginStorage.Grant<>(
                                        authorized.token(),
                                        new Scope.SessionScope(
                                                UUID.fromString(
                                                        "a5a4c1ab-06c4-5f77-930b-c65b7d1c390e"),
                                                session))));
        assertThrows(
                SecurityException.class,
                () ->
                        first.session(
                                new PluginStorage.Grant<>(
                                        authorized.token(),
                                        new Scope.SessionScope(
                                                authorized.scope().userId(),
                                                UUID.randomUUID().toString()))));
        assertThrows(
                SecurityException.class,
                () ->
                        first.session(
                                new PluginStorage.Grant<>(
                                        UUID.randomUUID().toString(), authorized.scope())));
        assertEquals(1, first.scopes(PluginScope.SESSION, null, 50).entries().size());
        assertTrue(a.list("same", null, 50).entries().size() == 1);
    }

    @Test
    void erasedStoreMethodsRejectWrongGrantKind() throws Exception {
        var sessionGrant = scope(first);
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        try {
            var userGrant = first.currentUser();
            first.session(sessionGrant).put("session-only", null, VALUE);
            first.user(userGrant).put("user-only", null, VALUE);
            assertTrue(first.session(sessionGrant).get("user-only").isEmpty());
            assertTrue(first.user(userGrant).get("session-only").isEmpty());

            var sessionMethod = PluginStorage.class.getMethod("session", PluginStorage.Grant.class);
            var userMethod = PluginStorage.class.getMethod("user", PluginStorage.Grant.class);
            var wrongSession =
                    assertThrows(
                            InvocationTargetException.class,
                            () -> sessionMethod.invoke(first, userGrant));
            var wrongUser =
                    assertThrows(
                            InvocationTargetException.class,
                            () -> userMethod.invoke(first, sessionGrant));
            var sessionFailure = wrongSession.getCause();
            var userFailure = wrongUser.getCause();
            if (sessionFailure == null || userFailure == null)
                throw new AssertionError("Missing rejected-grant cause");
            assertInstanceOf(SecurityException.class, sessionFailure);
            assertInstanceOf(SecurityException.class, userFailure);
            assertEquals(
                    VALUE,
                    first.session(sessionGrant).get("session-only").orElseThrow().document());
            assertEquals(VALUE, first.user(userGrant).get("user-only").orElseThrow().document());
        } finally {
            SecurityContextHolder.clearContext();
        }
    }

    @Test
    void serviceScopeTransferIssuesProviderOwnedGrant() {
        var callerSession = scope(first);
        var providerSession = host.transferSession(first, callerSession, second);
        assertNotEquals(callerSession.token(), providerSession.token());
        assertEquals(callerSession.scope(), providerSession.scope());
        assertDoesNotThrow(() -> second.session(providerSession));
        assertThrows(SecurityException.class, () -> first.session(providerSession));
        assertThrows(SecurityException.class, () -> second.session(callerSession));
        assertThrows(
                SecurityException.class,
                () ->
                        host.transferSession(
                                first,
                                new PluginStorage.Grant<>("forged", callerSession.scope()),
                                second));

        PluginStorage.Grant<Scope.@NonNull UserScope> callerUser;
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        try {
            callerUser = first.currentUser();
        } finally {
            SecurityContextHolder.clearContext();
        }
        var providerUser = host.transferUser(first, callerUser, second);
        assertNotEquals(callerUser.token(), providerUser.token());
        assertEquals(callerUser.scope(), providerUser.scope());
        assertDoesNotThrow(() -> second.user(providerUser));
        assertThrows(SecurityException.class, () -> first.user(providerUser));
    }

    @Test
    void casAndDeletionRecreationRejectStaleRevisions() {
        var store = first.application();
        var initial = store.put("key", null, VALUE);
        var left = CompletableFuture.supplyAsync(() -> attempt(store, initial.revision()));
        var right = CompletableFuture.supplyAsync(() -> attempt(store, initial.revision()));
        assertNotEquals(left.join(), right.join());
        var current = store.get("key").orElseThrow();
        store.delete("key", current.revision());
        store.put("key", null, VALUE);
        assertThrows(
                PluginStorage.Conflict.class, () -> store.put("key", initial.revision(), VALUE));
        assertThrows(PluginStorage.Conflict.class, () -> store.delete("key", current.revision()));
    }

    private boolean attempt(PluginStorage.@NonNull Store store, String revision) {
        try {
            store.put("key", revision, VALUE);
            return true;
        } catch (PluginStorage.Conflict expected) {
            return false;
        }
    }

    @Test
    void concurrentInsertIfAbsentHasExactlyOneWinner() {
        var store = first.application();
        var left = CompletableFuture.supplyAsync(() -> attempt(store, null));
        var right = CompletableFuture.supplyAsync(() -> attempt(store, null));
        assertNotEquals(left.join(), right.join());
        assertEquals(VALUE, store.get("key").orElseThrow().document());
    }

    @Test
    void deletionRollbackAndCommitAreAtomicAndStaleHandlesCannotReviveSession() {
        var store = first.session(scope(first));
        store.put("key", null, VALUE);
        transactions.executeWithoutResult(
                status -> {
                    host.deleteSession(session);
                    database.remove(database.find(SessionEntity.class, session));
                    status.setRollbackOnly();
                });
        assertTrue(store.get("key").isPresent());
        when(plugin.state()).thenReturn(PluginState.CLOSED);
        transactions.executeWithoutResult(
                status -> {
                    host.deleteSession(session);
                    database.remove(database.find(SessionEntity.class, session));
                });
        when(plugin.state()).thenReturn(PluginState.ACTIVE);
        assertThrows(SecurityException.class, () -> store.put("late", null, VALUE));
        assertTrue(first.scopes(PluginScope.SESSION, null, 50).entries().isEmpty());
    }

    @Test
    void stoppingRetainsDataAndPagingAndSizeLimitsAreExplicit() {
        var store = first.application();
        store.put("a", null, VALUE);
        store.put("b", null, VALUE);
        var page = store.list("", null, 1);
        assertEquals("a", page.entries().getFirst().key());
        assertEquals("b", store.list("", page.cursor(), 1).entries().getFirst().key());
        assertThrows(
                IllegalArgumentException.class,
                () -> second.application().list("", page.cursor(), 1));
        assertThrows(
                IllegalArgumentException.class,
                () ->
                        store.put(
                                "long",
                                null,
                                new PluginStorage.Document(
                                        1, new JsonValue.StringValue("x".repeat(1001)))));
        when(plugin.state()).thenReturn(PluginState.CLOSED);
        assertThrows(IllegalStateException.class, () -> store.get("a"));
        when(plugin.state()).thenReturn(PluginState.ACTIVE);
        assertTrue(first.application().get("a").isPresent());
    }

    @Test
    void userDeletionInvalidatesOldAccountScopeAndPreservesApplicationData() {
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        PluginStorage.Grant<Scope.@NonNull UserScope> oldScope;
        try {
            oldScope = first.currentUser();
        } finally {
            SecurityContextHolder.clearContext();
        }
        var userStore = first.user(oldScope);
        userStore.put("key", null, VALUE);
        first.session(scope(first)).put("key", null, VALUE);
        first.application().put("key", null, VALUE);
        transactions.executeWithoutResult(
                status -> {
                    host.deleteUser(userId);
                    database.remove(database.find(SessionEntity.class, session));
                    database.remove(database.find(UserEntity.class, userId));
                    database.flush();
                    var replacement =
                            new UserEntity(
                                    "alice", new byte[0], new byte[0], "USER", Instant.now());
                    userId = replacement.getUserId();
                    database.persist(replacement);
                });
        assertThrows(SecurityException.class, () -> userStore.put("resurrect", null, VALUE));
        assertTrue(first.application().get("key").isPresent());
        SecurityContextHolder.setContext(ExecutionSecurity.contextFor(userId));
        try {
            var replacement = first.currentUser();
            assertNotEquals(oldScope.scope().userId(), replacement.scope().userId());
            assertTrue(first.user(replacement).get("key").isEmpty());
        } finally {
            SecurityContextHolder.clearContext();
        }
    }
}
