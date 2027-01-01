package top.focess.veto.agent.capability;

import java.util.Arrays;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Consumer;
import org.jspecify.annotations.NonNull;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Component;
import top.focess.veto.agent.tool.ToolCallContext;
import top.focess.veto.api.agent.tool.CredentialReference;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.credentials.CredentialLease;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.integration.plugins.IsolatedExecutions;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.vault.KeysteadVault;

/** Host authority for cooperative, invocation-confined access to imported credentials. */
@Component
public final class ImportedCredentialLeases {
    private static final @NonNull ConcurrentHashMap<ToolCallContext, InvocationCredentialLease>
            ACTIVE = new ConcurrentHashMap<>();
    private final @NonNull KeysteadVault vault;
    private final @NonNull SessionRepository sessions;
    private final @NonNull ObjectProvider<PluginManager> plugins;
    private final @NonNull ObjectProvider<SessionPlugins> selections;

    /** Creates the lease authority over the given vault, session, and plugin state. */
    public ImportedCredentialLeases(
            @NonNull KeysteadVault vault,
            @NonNull SessionRepository sessions,
            @NonNull ObjectProvider<PluginManager> plugins,
            @NonNull ObjectProvider<SessionPlugins> selections) {
        this.vault = vault;
        this.sessions = sessions;
        this.plugins = plugins;
        this.selections = selections;
    }

    /** Resolve only a complete reference in the exact screened credential parameter. */
    public @NonNull CredentialLease open(@NonNull String argument) {
        var context = CapabilityAccess.require(ToolCapability.NETWORK_EGRESS);
        IsolatedExecutions.requireNonIsolatedParent(context);
        var permit = context.executionPermit();
        var binding = permit.credential();
        var supplied = permit.call().args().get(argument);
        if (binding == null
                || !binding.argument().equals(argument)
                || !(supplied instanceof String text)
                || !text.matches(CredentialReference.PATTERN))
            throw new SecurityException("No approved credential binding");
        String reference =
                text.startsWith("[SECRET_REF:")
                        ? text.substring("[SECRET_REF:".length(), text.length() - 1)
                        : text;
        var lease = new InvocationCredentialLease(context, reference, binding.service());
        lease.check();
        if (ACTIVE.putIfAbsent(context, lease) != null)
            throw new SecurityException("Credential already leased for this call");
        return lease;
    }

    /** Closes every lease still open for a finished invocation. */
    public static void releaseInvocation(ToolCallContext context) {
        if (context == null) return;
        var lease = ACTIVE.remove(context);
        if (lease != null) lease.close();
    }

    /**
     * Invocation-thread-confined credential access; concurrent closure revokes subsequent checks.
     */
    private final class InvocationCredentialLease implements CredentialLease {
        private final @NonNull ToolCallContext context;
        private final @NonNull String reference;
        private final @NonNull String service;
        private final @NonNull Thread thread = Thread.currentThread();
        private volatile boolean closed;

        private InvocationCredentialLease(
                @NonNull ToolCallContext context,
                @NonNull String reference,
                @NonNull String service) {
            this.context = context;
            this.reference = reference;
            this.service = service;
        }

        private void check() {
            if (closed
                    || Thread.currentThread() != thread
                    || thread.isInterrupted()
                    || CapabilityAccess.require(ToolCapability.NETWORK_EGRESS) != context)
                throw new SecurityException("Credential invocation is no longer active");
            var userId = context.userId();
            var session = context.sessionId();
            if (session == null
                    || !vault.isUnlocked(userId)
                    || !sessions.findById(session.toString())
                            .map(row -> userId.equals(row.getUserId()))
                            .orElse(false))
                throw new SecurityException("Credential session is unavailable");
            var binding = context.executionPermit().remoteServerName();
            if (binding != null) {
                var manager = plugins.getIfAvailable();
                var selected = selections.getIfAvailable();
                if (manager == null
                        || selected == null
                        || manager.registry().plugins().stream()
                                .noneMatch(
                                        plugin ->
                                                binding.equals(plugin.bindingId())
                                                        && plugin.state() == PluginState.ACTIVE
                                                        && selected.includes(
                                                                session.toString(),
                                                                plugin.identity().id())))
                    throw new SecurityException("Credential plugin is unavailable");
            }
        }

        @Override
        public void use(@NonNull Consumer<char @NonNull []> operation) {
            check();
            var session = context.sessionId();
            if (session == null) throw new SecurityException("Missing credential session");
            var owner =
                    new Scope.AgentScope(context.userId(), session.toString(), context.agentId());
            if (reference.startsWith("s_")) {
                var selected = selections.getIfAvailable();
                if (selected == null)
                    throw new SecurityException("Temporary credential unavailable");
                consume(selected.copyTemporaryCredential(owner, reference, service), operation);
            } else {
                vault.withImportedCredential(
                        owner, reference, service, value -> consume(value.clone(), operation));
            }
        }

        private void consume(char @NonNull [] copy, @NonNull Consumer<char @NonNull []> operation) {
            try {
                check();
                // Consume before invoking the tool so even reentrant use cannot repeat approval.
                closed = true;
                operation.accept(copy);
            } finally {
                Arrays.fill(copy, '\0');
            }
        }

        @Override
        public void close() {
            closed = true;
            // Keep the claim until releaseInvocation so closing cannot mint a second lease.
        }
    }
}
