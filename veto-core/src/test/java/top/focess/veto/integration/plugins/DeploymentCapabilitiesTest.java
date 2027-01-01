package top.focess.veto.integration.plugins;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.time.Duration;
import java.util.List;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import top.focess.veto.agent.AgentService;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.tool.ToolEngineImpl;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.llm.LlmBinding;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.VetoRequest;
import top.focess.veto.api.llm.VetoResponse;
import top.focess.veto.api.plugin.contract.StandardContributionPoints;
import top.focess.veto.controller.RequestAuthorization;
import top.focess.veto.controller.SessionOptionsController;
import top.focess.veto.llm.core.UniformLLMCaller;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.model.tier.ModelBinding;
import top.focess.veto.vault.UserRegistry;

@SpringBootTest(
        properties = {
            "veto.security.allowed-capabilities=USER_INTERACTION,LOOP_CONTROL,PLUGIN_LOCAL",
            "veto.slm.enabled=false",
            "veto.terminal.enabled=false",
            "veto.bus.websocket.port=0",
            "veto.bus.grpc.port=0",
            "veto.observability.encryption-enabled=false",
            "spring.datasource.url=jdbc:h2:mem:deployment_capabilities;DB_CLOSE_DELAY=-1"
        })
@MockitoBean(types = UniformLLMCaller.class)
class DeploymentCapabilitiesTest {
    @Test
    void ordinaryUserSeesAvailableSessionChoices(
            @Autowired @NonNull DeployerPolicyConfiguration configuration,
            @Autowired @NonNull ToolEngineImpl engine,
            @Autowired @NonNull PluginManager plugins) {
        var authorization = mock(RequestAuthorization.class);
        when(authorization.requireUserId()).thenReturn(UUID.randomUUID());
        var options =
                new SessionOptionsController(authorization, configuration, plugins, engine)
                        .options();
        verify(authorization).requireUserId();
        assertFalse(options.workspaceRequired());
        assertFalse(options.workspaceRead());
        assertFalse(options.workspaceWrite());
        assertFalse(options.processExecution());
        assertTrue(
                options.plugins().stream()
                        .anyMatch(p -> p.id().equals("top.focess.builtin") && p.toolCount() > 0));
    }

    @Test
    void chatWorksWithBundledPluginsAndNoHostAccess(
            @Autowired @NonNull ToolEngineImpl engine,
            @Autowired @NonNull PluginManager plugins,
            @Autowired @NonNull Workspace workspace,
            @Autowired @NonNull UserRegistry users,
            @Autowired @NonNull SessionRepository sessions,
            @Autowired @NonNull AgentService agents,
            @Autowired @NonNull UniformLLMCaller model)
            throws Exception {
        assertTrue(workspace.roots().isEmpty());
        assertTrue(agents.buildWorkspace("previously-mounted", 0).roots().isEmpty());
        assertTrue(engine.resolveDefinition("ask_user") != null);
        assertNull(engine.resolveDefinition("run_command"));
        engine.reloadPlugins(plugins.registry());
        assertTrue(engine.resolveDefinition("ask_user") != null);
        var unavailable =
                List.of(
                        "view_file",
                        "write_to_file",
                        "run_command",
                        "run_task",
                        "view_task",
                        "input_task",
                        "stop_task",
                        "web_fetch");
        for (String name : unavailable) assertNull(engine.resolveDefinition(name), name);
        assertFalse(
                plugins.registry().entries(StandardContributionPoints.FRONTEND).stream()
                        .anyMatch(entry -> entry.id().localId().equals("tasks")));

        var owner = users.create("hosted", UUID.randomUUID().toString(), UserRegistry.Role.USER);
        var session = new SessionEntity(owner.getUserId(), "conversation", "");
        var primary = UUID.randomUUID().toString();
        session.setPrimaryAgentId(primary);
        session.setPluginBindings(plugins.selection(List.of("top.focess.builtin")));
        sessions.saveAndFlush(session);
        when(model.call(any(), anyString()))
                .thenAnswer(
                        call -> {
                            VetoRequest request = call.getArgument(0);
                            if (request == null)
                                throw new AssertionError("Expected a model request");
                            assertTrue(
                                    request.systemPrompt()
                                            .contains("No host workspace is mounted"));
                            assertFalse(
                                    request.tools().stream()
                                            .anyMatch(tool -> unavailable.contains(tool.name())));
                            return new VetoResponse(null, null, "Conversation ready", null);
                        });
        var tier = new ModelBinding(ProviderType.DEEPSEEK, "test", "unused", 0.2, 4096);
        var agent =
                agents.getOrCreateAgent(
                        session.getId(),
                        primary,
                        new LlmBinding(
                                tier.provider(),
                                tier.model(),
                                tier.credentialKey(),
                                tier.llmOptions(),
                                tier.baseUrl()),
                        List.of(),
                        session.getUserId(),
                        session.getWorkspaceRoots());
        try {
            var result =
                    agent.submitRequest("Reply from the conversation")
                            .await(Duration.ofSeconds(10));
            assertTrue(result.success(), result.message());
            assertEquals("Conversation ready", result.message());
        } finally {
            agents.remove(session.getId());
        }
    }
}
