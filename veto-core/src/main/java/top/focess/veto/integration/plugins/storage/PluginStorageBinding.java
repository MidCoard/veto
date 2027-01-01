package top.focess.veto.integration.plugins.storage;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.UUID;
import javax.crypto.KeyGenerator;
import javax.crypto.Mac;
import javax.crypto.SecretKey;
import org.jspecify.annotations.NonNull;
import org.springframework.transaction.support.TransactionTemplate;
import top.focess.veto.agent.tool.ToolCallContextHolder;
import top.focess.veto.api.plugin.PluginScope;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.storage.PluginStorage;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.plugin.runtime.ManagedPlugin;
import top.focess.veto.util.Nullness;
import top.focess.veto.vault.CurrentUser;
import top.focess.veto.vault.UserEntity;

/** One plugin activation and its scope authentication key. */
final class PluginStorageBinding implements PluginStorage {
    private static final @NonNull String GRANT_ALGORITHM = "HmacSHA256";
    private final @NonNull EntityManager database;
    private final @NonNull TransactionTemplate transactions;
    private final @NonNull ObjectMapper mapper;
    private final int maxBytes;
    private final @NonNull ManagedPlugin plugin;
    final @NonNull String namespace;
    private final @NonNull SecretKey grantKey = generateGrantKey();

    PluginStorageBinding(
            @NonNull ManagedPlugin plugin,
            @NonNull EntityManager database,
            @NonNull TransactionTemplate transactions,
            @NonNull ObjectMapper mapper,
            int maxBytes) {
        this.database = database;
        this.transactions = transactions;
        this.mapper = mapper;
        this.maxBytes = maxBytes;
        this.plugin = plugin;
        namespace = plugin.identity().id();
    }

    void admitted() {
        PluginState state = plugin.state();
        if (state != PluginState.ACTIVE && state != PluginState.STARTING)
            throw new IllegalStateException("Plugin is not active");
    }

    @SuppressWarnings("ConstantValue") // WHY: EntityManager.find returns null for a missing row
    private void requireUser(@NonNull UUID userId) {
        UserEntity user = database.find(UserEntity.class, userId);
        if (user == null || !userId.equals(user.getUserId()))
            throw new SecurityException("User scope no longer exists");
    }

    PluginStorage.@NonNull Grant<Scope.@NonNull UserScope> issueUser(@NonNull UUID userId) {
        admitted();
        requireUser(userId);
        database.flush();
        return new PluginStorage.Grant<>(grantToken("user:" + userId), new Scope.UserScope(userId));
    }

    PluginStorage.@NonNull Grant<Scope.@NonNull SessionScope> issueSession(
            @NonNull UUID userId, @NonNull String session) {
        admitted();
        requireUser(userId);
        database.flush();
        validateSession(userId, session);
        return new PluginStorage.Grant<>(
                grantToken("session:" + userId + ":" + session),
                new Scope.SessionScope(userId, session));
    }

    private static @NonNull SecretKey generateGrantKey() {
        try {
            var generator = KeyGenerator.getInstance(GRANT_ALGORITHM);
            generator.init(256);
            return generator.generateKey();
        } catch (GeneralSecurityException failure) {
            throw new IllegalStateException("Cannot generate a plugin storage key", failure);
        }
    }

    private @NonNull String grantToken(@NonNull String identity) {
        try {
            var mac = Mac.getInstance(GRANT_ALGORITHM);
            mac.init(grantKey);
            return Base64.getUrlEncoder()
                    .withoutPadding()
                    .encodeToString(mac.doFinal(identity.getBytes(StandardCharsets.UTF_8)));
        } catch (GeneralSecurityException failure) {
            throw new IllegalStateException("Cannot authenticate a plugin storage grant", failure);
        }
    }

    @SuppressWarnings("ConstantValue") // WHY: EntityManager.find returns null for a missing row
    @NonNull SessionEntity validateSession(@NonNull UUID userId, @NonNull String id) {
        SessionEntity session = database.find(SessionEntity.class, id);
        if (session == null || !session.getUserId().equals(userId))
            throw new SecurityException("Session scope no longer exists");
        var bindings = session.getPluginBindings();
        if (bindings == null || bindings.stream().noneMatch(plugin::matchesBinding))
            throw new SecurityException("Plugin is not selected for this session");
        return session;
    }

    @NonNull UUID validate(PluginStorage.@NonNull Grant<?> grant) {
        admitted();
        var scope = grant.scope();
        UUID userId;
        String expected;
        if (scope instanceof Scope.UserScope user) {
            userId = user.userId();
            expected = grantToken("user:" + userId);
        } else if (scope instanceof Scope.SessionScope session) {
            userId = session.userId();
            expected = grantToken("session:" + userId + ":" + session.session());
        } else {
            throw new SecurityException("Invalid storage scope kind");
        }
        if (!MessageDigest.isEqual(
                expected.getBytes(StandardCharsets.UTF_8),
                grant.token().getBytes(StandardCharsets.UTF_8)))
            throw new SecurityException("Unrecognized storage scope");
        requireUser(userId);
        if (scope instanceof Scope.SessionScope session) validateSession(userId, session.session());
        return userId;
    }

    @NonNull UUID validate(PluginStorage.@NonNull Grant<?> grant, @NonNull PluginScope kind) {
        if (kind == PluginScope.USER && !(grant.scope() instanceof Scope.UserScope)
                || kind == PluginScope.SESSION && !(grant.scope() instanceof Scope.SessionScope))
            throw new SecurityException("Storage grant kind does not match the operation");
        return validate(grant);
    }

    @Override
    @SuppressWarnings(
            "resource") // WHY: the invocation context is owned by its opener, closed elsewhere
    public PluginStorage.@NonNull Grant<Scope.@NonNull SessionScope> currentSession() {
        var callback = PluginInvocationContext.current();
        if (callback != null)
            return ScopedPluginStorage.transaction(
                    transactions, () -> issueSession(callback.userId, callback.session));
        var call = ToolCallContextHolder.get();
        if (call == null || call.sessionId() == null)
            throw new SecurityException("No authenticated session invocation");
        UUID userId = call.userId();
        String session = Nullness.requireNonNull(call.sessionId()).toString();
        return ScopedPluginStorage.transaction(transactions, () -> issueSession(userId, session));
    }

    @Override
    public PluginStorage.@NonNull Grant<Scope.@NonNull UserScope> currentUser() {
        UUID userId = CurrentUser.id();
        if (userId == null) throw new SecurityException("No authenticated user invocation");
        return ScopedPluginStorage.transaction(transactions, () -> issueUser(userId));
    }

    @Override
    public @NonNull Store application() {
        admitted();
        return new PluginRecordStore(this, database, transactions, mapper, maxBytes, null);
    }

    @Override
    public @NonNull Store user(PluginStorage.@NonNull Grant<Scope.@NonNull UserScope> grant) {
        ScopedPluginStorage.transaction(transactions, () -> validate(grant, PluginScope.USER));
        return new PluginRecordStore(this, database, transactions, mapper, maxBytes, grant);
    }

    @Override
    public @NonNull Store session(PluginStorage.@NonNull Grant<Scope.@NonNull SessionScope> grant) {
        ScopedPluginStorage.transaction(transactions, () -> validate(grant, PluginScope.SESSION));
        return new PluginRecordStore(this, database, transactions, mapper, maxBytes, grant);
    }

    @Override
    public @NonNull Page<PluginStorage.@NonNull Grant<?>> scopes(
            @NonNull PluginScope kind, String cursor, int limit) {
        if (kind == PluginScope.APPLICATION || kind == PluginScope.AGENT)
            throw new IllegalArgumentException("Only user and session scopes can be listed");
        return ScopedPluginStorage.transaction(
                transactions,
                () -> {
                    admitted();
                    int pageSize = PluginRecordStore.limit(limit);
                    String after = PluginRecordStore.cursor(namespace + ":" + kind, cursor);
                    if (kind == PluginScope.SESSION) {
                        var sessions =
                                database.createQuery(
                                                "select s from SessionEntity s where s.id >"
                                                        + " :after order by s.id",
                                                SessionEntity.class)
                                        .setParameter("after", after)
                                        .setMaxResults(pageSize + 1)
                                        .getResultList();
                        List<PluginStorage.Grant<?>> scopes = new ArrayList<>();
                        for (var session :
                                sessions.subList(0, Math.min(pageSize, sessions.size()))) {
                            try {
                                scopes.add(issueSession(session.getUserId(), session.getId()));
                            } catch (SecurityException ignored) {
                                /* Only selected, existing sessions are granted. */
                            }
                        }
                        return new Page<>(
                                scopes,
                                sessions.size() > pageSize
                                        ? PluginRecordStore.encode(
                                                namespace + ":" + kind,
                                                sessions.get(pageSize - 1).getId())
                                        : null);
                    }
                    var rows =
                            database.createQuery(
                                            "select distinct r.scope from PluginRecord r where"
                                                    + " r.plugin = :plugin and r.kind = :kind and"
                                                    + " r.scope > :after order by r.scope",
                                            String.class)
                                    .setParameter("plugin", namespace)
                                    .setParameter("kind", kind.name())
                                    .setParameter("after", after)
                                    .setMaxResults(pageSize + 1)
                                    .getResultList();
                    List<PluginStorage.Grant<?>> scopes = new ArrayList<>();
                    int count = Math.min(rows.size(), pageSize);
                    for (String identity : rows.subList(0, count)) {
                        var records =
                                database.createQuery(
                                                "select r from PluginRecord r where r.plugin ="
                                                        + " :plugin and r.kind = :kind and r.scope"
                                                        + " = :scope",
                                                PluginRecord.class)
                                        .setParameter("plugin", namespace)
                                        .setParameter("kind", kind.name())
                                        .setParameter("scope", identity)
                                        .setMaxResults(1)
                                        .getResultList();
                        if (records.isEmpty()) continue;
                        var record = records.getFirst();
                        if (record.user == null) continue;
                        try {
                            scopes.add(issueUser(record.user.getUserId()));
                        } catch (SecurityException ignored) {
                            /* Deleted or no longer selected scopes are not recoverable. */
                        }
                    }
                    return new Page<>(
                            scopes,
                            rows.size() > pageSize
                                    ? PluginRecordStore.encode(
                                            namespace + ":" + kind, rows.get(pageSize - 1))
                                    : null);
                });
    }
}
