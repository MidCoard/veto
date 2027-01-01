package top.focess.veto.builtin;

import java.util.List;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.tool.CapabilityTool;
import top.focess.veto.api.agent.tool.DeploymentCapabilities;
import top.focess.veto.api.agent.tool.Tool;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.plugin.PluginContext;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.PluginIdentity;
import top.focess.veto.api.plugin.VetoPlugin;
import top.focess.veto.api.plugin.agent.AgentHost;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.contract.StandardContributionPoints;
import top.focess.veto.api.util.Resources;
import top.focess.veto.builtin.group.CancelGroupTaskTool;
import top.focess.veto.builtin.group.CreateGroupTaskTool;
import top.focess.veto.builtin.group.CreateGroupTool;
import top.focess.veto.builtin.group.CreateMateTool;
import top.focess.veto.builtin.group.DisbandGroupTool;
import top.focess.veto.builtin.group.GroupFrontend;
import top.focess.veto.builtin.group.GroupRuntime;
import top.focess.veto.builtin.group.InspectGroupTool;
import top.focess.veto.builtin.group.PostGroupMessageTool;
import top.focess.veto.builtin.group.RemoveGroupNodeTool;
import top.focess.veto.builtin.group.RemoveMateTool;
import top.focess.veto.builtin.memory.ForgetMemoryTool;
import top.focess.veto.builtin.memory.MemoryRuntime;
import top.focess.veto.builtin.memory.RecallMemoryTool;
import top.focess.veto.builtin.memory.WriteMemoryTool;
import top.focess.veto.builtin.monitor.CancelMonitorTool;
import top.focess.veto.builtin.monitor.CreateMonitorTool;
import top.focess.veto.builtin.monitor.InspectMonitorTool;
import top.focess.veto.builtin.monitor.MonitorFrontend;
import top.focess.veto.builtin.monitor.MonitorRuntime;
import top.focess.veto.builtin.monitor.PauseMonitorTool;
import top.focess.veto.builtin.monitor.ResumeMonitorTool;
import top.focess.veto.builtin.planning.PlanConfig;
import top.focess.veto.builtin.planning.SubmitPlanTool;
import top.focess.veto.builtin.process.ProcessRuntime;
import top.focess.veto.builtin.process.TaskEvents;
import top.focess.veto.builtin.process.TasksFrontend;
import top.focess.veto.builtin.questions.QuestionRuntime;
import top.focess.veto.builtin.questions.QuestionsFrontend;
import top.focess.veto.builtin.response.AnswerWithCitationsTool;
import top.focess.veto.builtin.response.CitationResponsePolicy;
import top.focess.veto.builtin.search.BraveSearchProvider;
import top.focess.veto.builtin.search.DuckDuckGoSearchProvider;
import top.focess.veto.builtin.search.SearchHub;
import top.focess.veto.builtin.search.SearchServiceClient;
import top.focess.veto.builtin.skills.SkillRuntime;
import top.focess.veto.builtin.tools.*;
import top.focess.veto.builtin.web.*;
import top.focess.veto.builtin.workspace.*;

/** Built-in tool implementations registered through the same API as third-party plugins. */
public final class BuiltinPlugin extends VetoPlugin {
    private final @NonNull PluginHost host;
    private final @NonNull QuestionRuntime questions;
    private final @NonNull GroupRuntime groups;
    private final @NonNull MonitorRuntime monitors;
    private final @NonNull ProcessRuntime processes;
    private final @NonNull TaskEvents taskEvents;

    /** Constructs all builtin-owned features using the host-bound context. */
    public BuiltinPlugin(
            @NonNull PluginContext context, JsonValue.@NonNull ObjectValue configuration) {
        host = context.host();
        var github = new ReadGitHubRepositoryTool();
        context.register(StandardContributionPoints.RESOURCES, "github", github);
        var duckduckgo = new DuckDuckGoSearchProvider();
        context.register(StandardContributionPoints.RESOURCES, "duckduckgo", duckduckgo);
        questions = new QuestionRuntime(host);
        context.register(StandardContributionPoints.RESOURCES, "questions", questions);
        groups = new GroupRuntime(context, configuration);
        context.register(StandardContributionPoints.RESOURCES, "groups", groups);
        groups.awaitHostReady();
        monitors = new MonitorRuntime(context, groups);
        context.register(StandardContributionPoints.RESOURCES, "monitors", monitors);
        taskEvents = new TaskEvents(host, monitors.service());
        context.register(StandardContributionPoints.RESOURCES, "task-events", taskEvents);
        processes = new ProcessRuntime(context, taskEvents);
        context.register(StandardContributionPoints.RESOURCES, "tasks", processes.tasks());
        var memory = new MemoryRuntime(context, configuration);
        var skills = new SkillRuntime(context, configuration);
        context.register(StandardContributionPoints.RESOURCES, "skills", skills);
        var key = configuration.values().get("brave-api-key");
        var brave =
                new BraveSearchProvider(
                        key instanceof JsonValue.StringValue(String value) ? value : "");
        context.register(StandardContributionPoints.RESOURCES, "brave", brave);
        var groupOperations = groups.operations();
        var operations = monitors.operations();
        List<Tool> tools =
                List.of(
                        new CreateGroupTool(groups.delegation()),
                        new RunCommandTool(processes.execution("run_command")),
                        new RunTaskTool(processes.execution("run_task")),
                        new ViewTaskTool(processes.control("view_task")),
                        new InputTaskTool(processes.control("input_task")),
                        new StopTaskTool(processes.control("stop_task")),
                        new LoadSkillTool(skills),
                        new AskUserTool(questions),
                        github,
                        new WebSearchTool(new SearchServiceClient(context, configuration)),
                        new WebFetchTool(
                                new WebReader(
                                        () ->
                                                context.service(AgentHost.class)
                                                        .orElseThrow(
                                                                () ->
                                                                        new IllegalStateException(
                                                                                "Isolated execution unavailable")),
                                        new ReaderConfig(configuration.values()))),
                        new DisbandGroupTool(groupOperations),
                        new InspectGroupTool(groupOperations),
                        new PostGroupMessageTool(groupOperations),
                        new RemoveGroupNodeTool(groupOperations),
                        new CreateMateTool(groupOperations),
                        new CreateGroupTaskTool(groupOperations, monitors::awaitGroup),
                        new CancelGroupTaskTool(groupOperations),
                        new RemoveMateTool(groupOperations),
                        new RecallMemoryTool(memory.reader()),
                        new WriteMemoryTool(memory.writer("write_memory")),
                        new ForgetMemoryTool(memory.writer("forget_memory")),
                        new CreateMonitorTool(operations),
                        new InspectMonitorTool(operations),
                        new PauseMonitorTool(operations),
                        new ResumeMonitorTool(operations),
                        new CancelMonitorTool(operations),
                        new SubmitPlanTool(PlanConfig.from(configuration)),
                        new AnswerWithCitationsTool(),
                        new ViewFileTool(),
                        new ListDirTool(),
                        new FindFilesTool(),
                        new GrepSearchTool(),
                        new WriteToFileTool(),
                        new ReplaceFileContentTool(),
                        new MovePathTool(),
                        new DeletePathTool());
        context.register(StandardContributionPoints.DATA_LIFECYCLE, "memory-data", memory);
        for (var tool : tools) {
            if (tool instanceof CapabilityTool<?> local)
                context.register(StandardContributionPoints.TOOLS, local.getName(), tool);
        }
        context.register(
                StandardContributionPoints.MODEL_RESPONSE,
                "responses",
                new CitationResponsePolicy());
        context.register(
                StandardContributionPoints.SERVICES,
                "search",
                new SearchHub(context.services(), List.of(duckduckgo, brave)));
        context.register(StandardContributionPoints.AGENT_INBOX, "monitor-work", monitors.work());
        context.register(
                StandardContributionPoints.LISTENERS, "monitor-lifecycle", monitors.listener());
        context.register(
                StandardContributionPoints.FRONTEND,
                "monitors",
                new MonitorFrontend(monitors.service()));
        context.register(
                StandardContributionPoints.AGENT_CONFIGURATION, "group-configuration", groups);
        context.register(StandardContributionPoints.LISTENERS, "group-lifecycle", groups);
        context.register(StandardContributionPoints.FRONTEND, "groups", new GroupFrontend(groups));
        context.register(StandardContributionPoints.LISTENERS, "questions-lifecycle", questions);
        context.register(
                StandardContributionPoints.FRONTEND, "questions", new QuestionsFrontend(questions));
        context.register(StandardContributionPoints.FRONTEND, "tools", new ToolsFrontend());
        context.register(StandardContributionPoints.LISTENERS, "tasks-lifecycle", processes);
        if (context.service(DeploymentCapabilities.class)
                .filter(
                        policy ->
                                policy.allows(ToolCapability.PROCESS_EXECUTION)
                                        && policy.allows(ToolCapability.TASK_CONTROL))
                .isPresent())
            context.register(
                    StandardContributionPoints.FRONTEND,
                    "tasks",
                    new TasksFrontend(processes.tasks()));
    }

    @Override
    public @NonNull PluginIdentity identity() {
        return new PluginIdentity("top.focess.builtin", "1.0.100");
    }

    @Override
    public @NonNull String displayName() {
        return "Veto Built-in";
    }

    @Override
    public @NonNull String preferredToolName(@NonNull String localId) {
        return localId;
    }

    @Override
    public void start() {
        host.whenReady(
                () -> {
                    groups.start();
                    monitors.start();
                    taskEvents.start();
                });
    }

    /**
     * Stops processes while TaskEvents and Monitor resources can still handle their observations.
     */
    @Override
    public void stopping() {
        try {
            questions.close();
        } catch (Throwable failure) {
            Resources.closeOnFailure(processes.tasks(), failure);
            throw failure;
        }
        processes.tasks().close();
    }

    @Override
    public void close() {}
}
