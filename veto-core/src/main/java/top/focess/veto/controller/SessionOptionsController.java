package top.focess.veto.controller;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import org.jspecify.annotations.NonNull;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.tool.ToolEngine;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.plugin.runtime.ScriptPlugin;

/** Session choices for ordinary users, separate from package administration. */
@RestController
public final class SessionOptionsController {
    private final @NonNull RequestAuthorization authorization;
    private final @NonNull DeployerPolicyConfiguration configuration;
    private final @NonNull PluginManager plugins;
    private final @NonNull ToolEngine engine;

    public SessionOptionsController(
            @NonNull RequestAuthorization authorization,
            @NonNull DeployerPolicyConfiguration configuration,
            @NonNull PluginManager plugins,
            @NonNull ToolEngine engine) {
        this.authorization = authorization;
        this.configuration = configuration;
        this.plugins = plugins;
        this.engine = engine;
    }

    /** Tool counts reflect the default catalogue before further role narrowing. */
    @GetMapping("/api/sessions/options")
    @SuppressWarnings("resource") // Plugin handles belong to PluginManager.
    public @NonNull Options options() {
        authorization.requireUserId();
        var policy = configuration.capabilities();
        var counts = new HashMap<String, Integer>();
        for (var tool : engine.getActiveTools(null)) {
            var source = tool.provenance();
            if (source != null) counts.merge(source.pluginId(), 1, Integer::sum);
        }
        var choices = new ArrayList<Choice>();
        for (var plugin : plugins.registry().plugins()) {
            if (plugin.state() != PluginState.ACTIVE
                    || (plugin.implementation() instanceof ScriptPlugin script && !script.active()))
                continue;
            String id = plugin.identity().id();
            choices.add(new Choice(id, plugin.displayName(), counts.getOrDefault(id, 0)));
        }
        return new Options(
                policy.requiresWorkspace(),
                policy.allows(ToolCapability.WORKSPACE_READ),
                policy.allows(ToolCapability.WORKSPACE_WRITE),
                policy.allows(ToolCapability.PROCESS_EXECUTION),
                List.copyOf(choices));
    }

    public record Options(
            boolean workspaceRequired,
            boolean workspaceRead,
            boolean workspaceWrite,
            boolean processExecution,
            @NonNull List<Choice> plugins) {}

    public record Choice(@NonNull String id, String name, int toolCount) {}
}
