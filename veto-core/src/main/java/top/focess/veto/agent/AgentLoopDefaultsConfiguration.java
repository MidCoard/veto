package top.focess.veto.agent;

import org.jspecify.annotations.NonNull;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import top.focess.veto.agent.intercept.Gateway;
import top.focess.veto.agent.loop.PromptCompiler;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.translation.CapabilityTranslator;
import top.focess.veto.agent.translation.VetoCapabilityTranslator;
import top.focess.veto.agent.workspace.Workspace;

/** Registers replaceable loop infrastructure that can be supplied by an embedding application. */
@Configuration
public class AgentLoopDefaultsConfiguration {

    /** The default {@link CapabilityTranslator}, overridable by an embedding application. */
    @Bean
    @ConditionalOnMissingBean(CapabilityTranslator.class)
    public @NonNull CapabilityTranslator defaultCapabilityTranslator() {
        return new VetoCapabilityTranslator();
    }

    /**
     * The default {@link Workspace} (built from {@code veto.workspace.*} config). Kept as a bean so
     * components that need a fallback workspace can inject it directly (e.g. the {@code
     * SystemPromptDumpTest} diagnostic). Per-session workspaces are built by {@link
     * AgentService#buildWorkspace} from the session's reported cwd and threaded through the
     * per-agent {@link Gateway} into the {@link PromptCompiler}; this bean is not that path.
     * {@code @ConditionalOnMissingBean} lets a richer workspace bean override.
     */
    @Bean
    @ConditionalOnMissingBean(Workspace.class)
    public @NonNull Workspace defaultWorkspace(
            @NonNull DeployerPolicyConfiguration configuration,
            @Value("${veto.workspace.root}") @NonNull String legacyRoot,
            @Value("${veto.workspace.roots}") @NonNull String rootsCsv,
            @Value("${veto.workspace.path-mode}") @NonNull String pathMode) {
        if (!configuration.capabilities().requiresWorkspace()) return Workspace.unmounted();
        return Workspace.fromConfig(legacyRoot, rootsCsv, pathMode);
    }
}
