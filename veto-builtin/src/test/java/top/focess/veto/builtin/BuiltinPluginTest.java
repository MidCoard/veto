package top.focess.veto.builtin;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.mock;

import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import top.focess.veto.api.agent.tool.DeploymentCapabilities;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.plugin.PluginContext;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.PluginIdentity;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.contract.StandardContributionPoints;
import top.focess.veto.api.plugin.contribution.Contribution;
import top.focess.veto.api.plugin.contribution.ContributionPoint;
import top.focess.veto.builtin.workspace.ViewFileTool;

class BuiltinPluginTest {
    @Test
    void realBuiltinPluginContributesToolsAndSearchProvidersWithoutCore() throws Exception {
        var registrations = new ArrayList<@NonNull Contribution<?>>();
        Map<@NonNull ContributionPoint<?>, @NonNull Consumer<@NonNull Contribution<?>>> handlers =
                new HashMap<>();
        for (var point : StandardContributionPoints.ALL)
            handlers.put(
                    point,
                    contribution -> {
                        if (!contribution.point().equals(StandardContributionPoints.RESOURCES))
                            registrations.add(contribution);
                    });
        var context =
                new PluginContext(
                        new PluginIdentity("top.focess.builtin", "1.0.100"),
                        () -> {},
                        () -> {
                            throw new IllegalStateException("Plugin context is not bound");
                        },
                        Map.of(
                                PluginHost.class,
                                mock(PluginHost.class),
                                DeploymentCapabilities.class,
                                new DeploymentCapabilities(EnumSet.allOf(ToolCapability.class))),
                        handlers);
        var configuration = new JsonValue.ObjectValue(Map.of());
        var plugin = new BuiltinPlugin(context, configuration);
        try (plugin) {
            var contributions = List.copyOf(registrations);
            plugin.start();
            assertEquals(
                    List.of(
                            "answer_with_citations",
                            "ask_user",
                            "cancel_group_task",
                            "cancel_monitor",
                            "create_group",
                            "create_mate",
                            "create_monitor",
                            "create_task",
                            "delete_path",
                            "disband_group",
                            "find_files",
                            "forget_memory",
                            "grep_search",
                            "input_task",
                            "inspect_group",
                            "inspect_monitor",
                            "list_dir",
                            "load_skill",
                            "move_path",
                            "pause_monitor",
                            "post_message",
                            "read_github_repository",
                            "recall_memory",
                            "remove_mate",
                            "remove_node",
                            "replace_file_content",
                            "resume_monitor",
                            "run_command",
                            "run_task",
                            "stop_task",
                            "submit_plan",
                            "view_file",
                            "view_task",
                            "web_fetch",
                            "web_search",
                            "write_memory",
                            "write_to_file"),
                    contributions.stream()
                            .filter(e -> e.point().equals(StandardContributionPoints.TOOLS))
                            .map(e -> e.localId())
                            .sorted()
                            .toList());
            assertEquals(51, contributions.size());
            var featurePoints =
                    Map.of(
                            StandardContributionPoints.AGENT_INBOX,
                            List.of("monitor-work"),
                            StandardContributionPoints.LISTENERS,
                            List.of(
                                    "group-lifecycle",
                                    "monitor-lifecycle",
                                    "questions-lifecycle",
                                    "tasks-lifecycle"),
                            StandardContributionPoints.FRONTEND,
                            List.of("groups", "monitors", "questions", "tasks", "tools"),
                            StandardContributionPoints.AGENT_CONFIGURATION,
                            List.of("group-configuration"),
                            StandardContributionPoints.MODEL_RESPONSE,
                            List.of("responses"),
                            StandardContributionPoints.DATA_LIFECYCLE,
                            List.of("memory-data"));
            featurePoints.forEach(
                    (point, ids) ->
                            assertEquals(
                                    ids,
                                    contributions.stream()
                                            .filter(entry -> entry.point().equals(point))
                                            .map(entry -> entry.localId())
                                            .sorted()
                                            .toList()));
            assertEquals(
                    List.of("search"),
                    contributions.stream()
                            .filter(e -> e.point().equals(StandardContributionPoints.SERVICES))
                            .map(e -> e.localId())
                            .sorted()
                            .toList());
            assertThrows(
                    ClassNotFoundException.class,
                    () -> Class.forName("top.focess.veto.agent.AgentRunner"));
            assertThrows(
                    SecurityException.class,
                    () -> new ViewFileTool().execute(new ViewFileTool.Args("unused", null, null)));
        }
    }
}
