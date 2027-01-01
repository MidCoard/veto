package top.focess.veto.integration.plugins;

import java.util.HashMap;
import java.util.Map;
import org.jspecify.annotations.NonNull;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import top.focess.veto.agent.capability.CapabilityAccess;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.credentials.VaultAccess;
import top.focess.veto.api.llm.LocalModelRuntime;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.vault.KeysteadVault;
import top.focess.veto.veto.LlamaCppBridge;

/** Generic, host-granted storage and local-model resources. No plugin earns authority by name. */
@Configuration(proxyBeanMethods = false)
public class HostResourceConfiguration {
    /** Assembles generic vault access and local-model completion when backing beans exist. */
    @Bean
    public @NonNull PluginHostServices pluginHostServices(
            @NonNull ObjectProvider<KeysteadVault> vaultProvider,
            @NonNull ObjectProvider<LlamaCppBridge> bridgeProvider) {
        var services = new HashMap<Class<?>, Object>();
        KeysteadVault vault = vaultProvider.getIfAvailable();
        if (vault != null) services.put(VaultAccess.class, vaultAccess(vault));
        LlamaCppBridge bridge = bridgeProvider.getIfAvailable();
        if (bridge != null) services.put(LocalModelRuntime.class, bridge);
        return new PluginHostServices(services);
    }

    private static @NonNull VaultAccess vaultAccess(@NonNull KeysteadVault vault) {
        return arguments -> {
            var invocation = CapabilityAccess.require(ToolCapability.PRIVILEGED);
            var userId = invocation.userId();
            var session = invocation.sessionId();
            if (Thread.currentThread().isInterrupted()
                    || userId == null
                    || session == null
                    || !invocation.executionPermit().call().args().equals(arguments))
                throw denied();
            return new VaultAccess.Handle() {
                private void check() {
                    var current = CapabilityAccess.require(ToolCapability.PRIVILEGED);
                    if (Thread.currentThread().isInterrupted()
                            || current.executionPermit() != invocation.executionPermit()
                            || !userId.equals(current.userId())
                            || !session.equals(current.sessionId())
                            || !invocation.agentId().equals(current.agentId())) throw denied();
                }

                public Scope.@NonNull AgentScope scope() {
                    check();
                    return new Scope.AgentScope(userId, session.toString(), invocation.agentId());
                }

                @Override
                public VaultAccess.@NonNull ImportDecision importDecision() {
                    check();
                    var preparation = invocation.executionPermit().preparation();
                    if (preparation == null) throw denied();
                    return preparation.importDecision();
                }

                public boolean isUnlocked() {
                    check();
                    return vault.isUnlocked(userId);
                }

                public @NonNull String createSecureNote(
                        @NonNull String title,
                        @NonNull Map<@NonNull String, @NonNull String> attributes,
                        @NonNull String body) {
                    check();
                    if (importDecision() != VaultAccess.ImportDecision.PERMANENT) throw denied();
                    return vault.createSecureNoteIfAbsent(userId, title, attributes, body);
                }
            };
        };
    }

    private static @NonNull SecurityException denied() {
        return new SecurityException("Vault access does not match the authorized invocation");
    }
}
