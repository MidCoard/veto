package top.focess.veto.agent.tool;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.stream.StreamSupport;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledOnOs;
import org.junit.jupiter.api.condition.OS;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.Mockito;
import org.springframework.context.ApplicationContext;
import top.focess.veto.agent.intercept.ToolExecutionPermit;
import top.focess.veto.agent.mcp.transport.McpTransport;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.workspace.PathMode;
import top.focess.veto.agent.workspace.TrustMarker;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.agent.workspace.WorkspaceRoot;
import top.focess.veto.api.agent.tool.AgentTool;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.agent.tool.ToolDoc;
import top.focess.veto.api.agent.tool.ToolDocs;
import top.focess.veto.api.agent.tool.ToolErrorCode;
import top.focess.veto.api.agent.tool.ToolErrors;
import top.focess.veto.api.agent.tool.ToolResult;
import top.focess.veto.api.agent.tool.ToolResultFormat;
import top.focess.veto.api.agent.tool.ToolResultStatus;
import top.focess.veto.api.event.BeforeTextCommitEvent;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.api.plugin.contract.StandardContributionPoints;
import top.focess.veto.api.plugin.contribution.Contribution;
import top.focess.veto.builtin.workspace.GrepSearchTool;
import top.focess.veto.builtin.workspace.ListDirTool;
import top.focess.veto.builtin.workspace.ReplaceFileContentTool;
import top.focess.veto.builtin.workspace.ViewFileTool;
import top.focess.veto.builtin.workspace.WriteToFileTool;
import top.focess.veto.event.EventManager;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.integration.plugins.ProcessHostFixture;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.integration.plugins.WorkflowPluginFixture;
import top.focess.veto.sandbox.TestSandboxFactory;

/**
 * Validates {@link ToolEngineImpl}: manifest assembly, native dispatch with invocation-bound
 * arguments, {@code run_command} routing through the no-shell substrate, and agent-tool dispatch.
 */
class ToolEngineImplTest {
    private static final @NonNull Map<ToolEngineImpl, ProcessHostFixture> PROCESS_FIXTURES =
            new IdentityHashMap<>();

    @AfterEach
    void closeProcesses() {
        PROCESS_FIXTURES.values().forEach(ProcessHostFixture::close);
        PROCESS_FIXTURES.clear();
    }

    @Test
    void pluginFileToolUsesTheOrdinaryPermitAndSessionBoundary(@TempDir @NonNull Path root)
            throws Exception {
        var contribution =
                Contribution.of(StandardContributionPoints.TOOLS, "view_file", new ViewFileTool());
        try (var fixture = new WorkflowPluginFixture(List.of(contribution))) {
            var context = mock(ApplicationContext.class);
            when(context.getBeansOfType(PluginManager.class))
                    .thenReturn(Map.of("plugins", fixture.manager));
            var selected = spy(fixture.sessions);
            var events = spy(fixture.events);
            var engine =
                    new ToolEngineImpl(
                            new ObjectMapper(),
                            List.of(),
                            context,
                            selected,
                            events,
                            new DeployerPolicyConfiguration());
            engine.init();
            String name = "plugin_fixture_workflow__view_file";
            var definition = definition(engine, name);
            assertEquals(ToolCapability.WORKSPACE_READ, definition.capability());
            assertEquals("plugin", definition.origin());
            Path file = root.resolve("sample.txt");
            Files.writeString(file, "plugin read through workspace permit");
            var call = new ToolCall(name, Map.of("absolutePath", file.toString()));
            assertFalse(engine.execute(call, definition).success());
            var approved = executeAuthorized(engine, call, definition, root);
            assertTrue(approved.success(), approved.content());
            assertTrue(approved.content().contains("plugin read through workspace permit"));
            verify(events).submit(isA(BeforeTextCommitEvent.class));
            doReturn(false).when(selected).includes(anyString(), anyString());
            assertFalse(executeAuthorized(engine, call, definition, root).success());
            fixture.runtime.close();
            assertTrue(engine.getActiveTools(null).isEmpty());
        }
    }

    @Test
    void pluginProcessToolReceivesOnlyTheApprovedIntent(@TempDir @NonNull Path root) {
        var engine = newEngine();
        var def = definition(engine, "run_command");
        var call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                Path.of(
                                                                System.getProperty("java.home"),
                                                                "bin",
                                                                System.getProperty("os.name")
                                                                                .contains("Windows")
                                                                        ? "java.exe"
                                                                        : "java")
                                                        .toString(),
                                                "args",
                                                List.of("-version"))),
                                "timeout",
                                10));
        assertFalse(engine.execute(call, def).success());
        var result = executeAuthorized(engine, call, def, root);
        assertTrue(result.success(), result.content());
    }

    private static final @NonNull UUID TEST_USER = UUID.randomUUID();

    private record FailingAgentArgs(@NonNull String reason) {}

    private record JsonAgentArgs(@NonNull String output) {}

    @ToolDoc(
            description =
                    """
                    Returns JSON for boundary tests.\
                    """,
            resultFormats = {ToolResultFormat.JSON},
            behavior =
                    """
                    Returns the supplied output.\
                    """,
            whenToUse =
                    """
                    Use in JSON boundary tests.\
                    """,
            whenNotToUse =
                    """
                    Do not use outside tests.\
                    """,
            resultContract =
                    """
                    One JSON value.\
                    """,
            errorsAndEdgeCases =
                    """
                    Malformed output is rejected by the engine.\
                    """,
            security =
                    """
                    Test-only agent tool.\
                    """,
            examples = {"{\"output\":\"{}\"}", "{\"output\":\"[]\"}", "{\"output\":\"42\"}"},
            returnExamples = {"{}", "[]", "42"})
    private static class JsonAgentTool extends AgentTool<JsonAgentArgs> {
        public @NonNull ToolCapability getCapability() {
            return ToolCapability.LOOP_CONTROL;
        }

        @Override
        public @NonNull String getName() {
            return "json_agent";
        }

        @Override
        public @NonNull Class<JsonAgentArgs> getArgsClass() {
            return JsonAgentArgs.class;
        }

        @Override
        public @NonNull String execute(@NonNull JsonAgentArgs args) {
            return args.output();
        }
    }

    private static final class UndeclaredAgentTool extends JsonAgentTool {
        @Override
        public @NonNull ToolCapability getCapability() {
            return ToolCapability.AGENT_CONTROL;
        }
    }

    private static final class WrongBoundaryAgentTool extends JsonAgentTool {
        @Override
        public @NonNull ToolCapability getCapability() {
            return ToolCapability.PLUGIN_LOCAL;
        }
    }

    private static final class RawDependencyAgentTool extends JsonAgentTool {
        private final @NonNull ObjectMapper rawService = new ObjectMapper();
    }

    @Test
    void toolDocumentationAndSiblingArgumentsHaveIndependentSources() {
        var tool = new JsonAgentTool();
        var definition =
                AgentToolDefinition.from(
                        tool.getName(), tool.getClass(), tool.getArgsClass(), tool.getCapability());
        assertEquals("Returns JSON for boundary tests.", definition.description());
        assertEquals(
                List.of("{\"output\":\"{}\"}", "{\"output\":\"[]\"}", "{\"output\":\"42\"}"),
                definition.examples());
        assertEquals(List.of("{}", "[]", "42"), definition.returnExamples());
        assertEquals(List.of(ToolResultFormat.JSON), definition.resultFormats());
        assertEquals("Returns the supplied output.", definition.documentation().behavior());
        assertEquals("One JSON value.", definition.documentation().resultContract());
        assertEquals(
                definition.documentation(),
                ToolDocs.documentationOf(new UndeclaredAgentTool().getClass()));
        assertNull(ToolDocs.toolDocOf(tool.getArgsClass()));
        assertEquals(
                ToolSchemaCompiler.compileFromRecord(tool.getArgsClass()),
                definition.inputSchema());
        assertDoesNotThrow(() -> ToolContractValidator.validateHandler(tool, definition));
    }

    @Test
    void registrationRejectsUndeclaredCapability() {
        var failure = registrationFailure(new UndeclaredAgentTool());
        assertTrue(String.valueOf(failure.getMessage()).contains("AGENT_CONTROL"));
    }

    @Test
    void registrationAcceptsTrustedHandlersWithoutCapabilityMarkerInterfaces() {
        var tool = new WrongBoundaryAgentTool();
        assertDoesNotThrow(
                () ->
                        ToolContractValidator.validateHandler(
                                tool,
                                AgentToolDefinition.from(
                                        tool.getName(),
                                        tool.getClass(),
                                        tool.getArgsClass(),
                                        tool.getCapability())));
    }

    @Test
    void handlerCapabilityMustMatchItsRegisteredDefinition() {
        var tool = new JsonAgentTool();
        var wrongDefinition =
                AgentToolDefinition.from(
                        tool.getName(),
                        tool.getClass(),
                        tool.getArgsClass(),
                        ToolCapability.PLUGIN_LOCAL);
        var failure =
                assertThrows(
                        IllegalArgumentException.class,
                        () -> ToolContractValidator.validateHandler(tool, wrongDefinition));
        assertTrue(
                String.valueOf(failure.getMessage()).contains("handler capability does not match"));
    }

    @Test
    void registrationDoesNotPretendToSandboxTrustedHandlerFields() {
        var tool = new RawDependencyAgentTool();
        assertDoesNotThrow(
                () ->
                        ToolContractValidator.validateHandler(
                                tool,
                                AgentToolDefinition.from(
                                        tool.getName(),
                                        tool.getClass(),
                                        tool.getArgsClass(),
                                        tool.getCapability())));
    }

    private static @NonNull IllegalArgumentException registrationFailure(
            @NonNull AgentTool<?> tool) {
        var context = mock(ApplicationContext.class);
        when(context.getBeansOfType(AgentTool.class)).thenReturn(Map.of("invalid", tool));
        var engine =
                new ToolEngineImpl(
                        new ObjectMapper(),
                        List.of(),
                        context,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        return assertThrows(IllegalArgumentException.class, engine::init);
    }

    @ParameterizedTest
    @ValueSource(strings = {"context", "empty", "callId", "capability", "agent", "user", "session"})
    void agentExecutionRejectsUnboundOrMismatchedAuthorization(@NonNull String mismatch)
            throws Exception {
        ApplicationContext appCtx = mock(ApplicationContext.class);
        var tool = new JsonAgentTool();
        when(appCtx.getBeansOfType(AgentTool.class)).thenReturn(Map.of("jsonAgentTool", tool));
        ToolEngineImpl engine =
                new ToolEngineImpl(
                        new ObjectMapper(),
                        List.of(),
                        appCtx,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.init();
        ToolDefinition definition = definition(engine, "json_agent");
        ToolCall screened = new ToolCall("json_agent", Map.of("output", "{}"), "screened-call");
        ToolDefinition screenedDefinition =
                mismatch.equals("capability")
                        ? AgentToolDefinition.from(
                                "json_agent",
                                tool.getClass(),
                                JsonAgentArgs.class,
                                ToolCapability.PLUGIN_LOCAL)
                        : definition;
        ToolExecutionPermit permit =
                ToolExecutionPermit.capture(
                                screened,
                                screenedDefinition,
                                Workspace.single(Path.of("."), PathMode.REAL))
                        .withCaller("test-agent", TEST_USER, null);
        if (!mismatch.equals("context")) {
            ToolCallContextHolder.set(
                    new ToolCallContext(
                            mismatch.equals("agent") ? "other-agent" : "test-agent",
                            mismatch.equals("user") ? UUID.randomUUID() : TEST_USER,
                            mismatch.equals("session") ? UUID.randomUUID() : null,
                            ToolResultPresentationMode.BASIC,
                            mismatch.equals("empty") ? ToolExecutionPermit.empty() : permit));
        }
        try {
            ToolCall dispatched =
                    mismatch.equals("callId")
                            ? new ToolCall("json_agent", screened.args(), "replayed-call")
                            : screened;
            ToolResult result = engine.execute(dispatched, definition);
            assertFalse(result.success(), result.content());
            assertTrue(
                    result.content().contains("not authorized for the current session")
                            || result.content().contains("tool is unavailable"),
                    result.content());
        } finally {
            ToolCallContextHolder.clear();
        }
    }

    @Test
    void oversizedJsonDoesNotBecomeSuccessfulMalformedJson() throws Exception {
        ToolResult result = executeJsonOutput("{\"data\":\"" + "x".repeat(1_000_000) + "\"}");
        assertFalse(result.success());
        assertEquals(ToolResultFormat.PLAINTEXT, result.format());
        assertEquals(ToolErrorCode.RESULT.TOOL_RESULT_TOO_LARGE, result.errorCode());
        assertTrue(result.content().length() < 1_000);
    }

    private @NonNull ToolResult executeJsonOutput(@NonNull String output) throws Exception {
        ObjectMapper mapper = new ObjectMapper();
        ApplicationContext appCtx = mock(ApplicationContext.class);
        when(appCtx.getBeansOfType(AgentTool.class))
                .thenReturn(Map.of("jsonAgentTool", new JsonAgentTool()));
        ToolEngineImpl engine =
                new ToolEngineImpl(
                        mapper,
                        List.of(),
                        appCtx,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.init();
        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall("json_agent", Map.of("output", output), "cid-json"),
                        definition(engine, "json_agent"),
                        Path.of("."));
        // Strict result validation must not change the shared LLM mapper's tolerance.
        assertEquals(2, mapper.readTree("{\"x\":1,\"x\":2} trailing").path("x").asInt());
        return result;
    }

    @ParameterizedTest
    @ValueSource(strings = {"{} {}", "{} trailing", "{\"x\":1,\"x\":2}", " "})
    void rejectsAmbiguousOrMissingDeclaredJsonOutput(@NonNull String output) throws Exception {
        ToolResult result = executeJsonOutput(output);
        assertFalse(result.success());
        assertTrue(result.content().contains("declared json"), result.content());
    }

    @ParameterizedTest
    @ValueSource(strings = {"{}", "[]", "null", "true", "42", "\"text\"", " {} \n"})
    void preservesEveryKindOfValidDeclaredJsonOutput(@NonNull String output) throws Exception {
        ToolResult result = executeJsonOutput(output);
        assertTrue(result.success(), result.content());
        assertEquals(output, result.content());
    }

    @ToolDoc(
            description =
                    """
                    Fails for protocol testing.\
                    """,
            resultFormats = {ToolResultFormat.PLAINTEXT},
            behavior =
                    """
                    Always reports the requested protocol failure.\
                    """,
            whenToUse =
                    """
                    Use in protocol failure tests.\
                    """,
            whenNotToUse =
                    """
                    Do not use outside tests.\
                    """,
            resultContract =
                    """
                    Plain text.\
                    """,
            errorsAndEdgeCases =
                    """
                    The supplied reason is returned as a failure.\
                    """,
            security =
                    """
                    Test-only agent tool.\
                    """,
            examples = {
                "{\"reason\":\"bad input\"}",
                "{\"reason\":\"missing field\"}",
                "{\"reason\":\"timeout\"}"
            },
            returnExamples = {"ok", "ok", "ok"})
    private static final class FailingAgentTool extends AgentTool<FailingAgentArgs> {

        @Override
        public @NonNull ToolCapability getCapability() {
            return ToolCapability.LOOP_CONTROL;
        }

        @Override
        public @NonNull String getName() {
            return "failing_agent";
        }

        @Override
        public @NonNull Class<FailingAgentArgs> getArgsClass() {
            return FailingAgentArgs.class;
        }

        @Override
        public @NonNull String execute(@NonNull FailingAgentArgs args) throws InterruptedException {
            return ToolErrors.failure(ToolErrorCode.GENERIC.TOOL_FAILURE, args.reason());
        }
    }

    private @NonNull ToolEngineImpl newEngine() {
        var fixture =
                new ProcessHostFixture(
                        TestSandboxFactory.uncontainedSubprocesses(),
                        List.of(
                                new ViewFileTool(),
                                new ListDirTool(),
                                new WriteToFileTool(),
                                new ReplaceFileContentTool(),
                                new GrepSearchTool()),
                        false);
        PROCESS_FIXTURES.put(fixture.engine, fixture);
        return fixture.engine;
    }

    private @NonNull WindowsSandboxFixture newWindowsSandboxFixture() {
        var fixture = new ProcessHostFixture(TestSandboxFactory.platformSandbox(), List.of(), true);
        PROCESS_FIXTURES.put(fixture.engine, fixture);
        return new WindowsSandboxFixture(fixture.engine, fixture, new ObjectMapper());
    }

    private record WindowsSandboxFixture(
            @NonNull ToolEngineImpl engine,
            @NonNull ProcessHostFixture processes,
            @NonNull ObjectMapper mapper) {}

    private static @NonNull ToolDefinition definition(
            @NonNull ToolEngineImpl engine, @NonNull String toolName) {
        ToolDefinition definition = engine.resolveDefinition(toolName);
        if (definition == null) throw new AssertionError("missing tool definition: " + toolName);
        return definition;
    }

    private static @NonNull ToolResult executeAuthorized(
            @NonNull ToolEngineImpl engine,
            @NonNull ToolCall call,
            @NonNull ToolDefinition definition,
            @NonNull Path workspaceRoot) {
        var fixture = PROCESS_FIXTURES.get(engine);
        if (fixture != null) {
            var permit =
                    fixture.permit(
                            call, definition, Workspace.single(workspaceRoot, PathMode.REAL));
            ToolCallContextHolder.set(
                    new ToolCallContext(
                            fixture.agent,
                            fixture.userId,
                            fixture.session,
                            ToolResultPresentationMode.BASIC,
                            permit));
            try {
                return engine.execute(call, definition);
            } finally {
                ToolCallContextHolder.clear();
            }
        }
        UUID sessionId = UUID.randomUUID();
        ToolExecutionPermit permit =
                ToolExecutionPermit.capture(
                        call, definition, Workspace.single(workspaceRoot, PathMode.REAL));
        ToolCallContextHolder.set(
                new ToolCallContext(
                        "test-agent",
                        TEST_USER,
                        sessionId,
                        ToolResultPresentationMode.BASIC,
                        permit.withCaller("test-agent", TEST_USER, sessionId)));
        try {
            ToolResult result = engine.execute(call, definition);
            return result;
        } finally {
            ToolCallContextHolder.clear();
        }
    }

    /** Installs caller/session authority while deliberately leaving preparation unexecuted. */
    private static @NonNull ToolResult executeWithCapturedPermit(
            @NonNull ToolEngineImpl engine,
            @NonNull ToolCall call,
            @NonNull ToolDefinition definition,
            @NonNull Path workspaceRoot) {
        var fixture = PROCESS_FIXTURES.get(engine);
        if (fixture == null) throw new AssertionError("missing process fixture");
        var permit =
                ToolExecutionPermit.capture(
                                call, definition, Workspace.single(workspaceRoot, PathMode.REAL))
                        .withCaller(fixture.agent, fixture.userId, fixture.session);
        ToolCallContextHolder.set(
                new ToolCallContext(
                        fixture.agent,
                        fixture.userId,
                        fixture.session,
                        ToolResultPresentationMode.BASIC,
                        permit));
        try {
            return engine.execute(call, definition);
        } finally {
            ToolCallContextHolder.clear();
        }
    }

    @Test
    void deploymentLimitsBothPublicationAndExplicitToolSelection() {
        var configuration = new DeployerPolicyConfiguration();
        configuration.setAllowedCapabilities(Set.of(ToolCapability.WORKSPACE_READ));
        var engine =
                new ToolEngineImpl(
                        new ObjectMapper(),
                        List.of(new ViewFileTool(), new WriteToFileTool()),
                        null,
                        mock(SessionPlugins.class),
                        mock(EventManager.class),
                        configuration);
        configuration.setAllowedCapabilities(Set.of(ToolCapability.WORKSPACE_WRITE));
        engine.init();
        assertTrue(engine.resolveDefinition("view_file") != null);
        assertNull(engine.resolveDefinition("write_to_file"));
        assertEquals(
                List.of("view_file"),
                engine.getActiveTools(Set.of("write_to_file", "view_file")).stream()
                        .map(ToolDefinition::name)
                        .toList());
    }

    @Test
    void isolatedCatalogRejectsMixedCapabilities() {
        assertThrows(
                SecurityException.class,
                () ->
                        ToolEngineImpl.isolated(
                                new ObjectMapper(),
                                List.of(new ViewFileTool(), new WriteToFileTool()),
                                mock(SessionPlugins.class),
                                mock(EventManager.class),
                                ToolCapability.WORKSPACE_READ));
    }

    @Test
    void activeToolsIncludesNativesAndAlwaysOnAgents() {
        ToolEngineImpl engine = newEngine();
        List<ToolDefinition> active = engine.getActiveTools(null);
        // 6 native tools; agent tools are discovered via ApplicationContext (none in this test)
        assertEquals(6, active.size());
    }

    @Test
    void refusesAnotherRegisteredToolDefinition(@TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        ToolCall call =
                new ToolCall(
                        "view_file",
                        Map.of("absolutePath", tempDir.toString()),
                        "mismatched-definition");
        assertThrows(
                SecurityException.class,
                () -> executeAuthorized(engine, call, definition(engine, "list_dir"), tempDir));
    }

    @Test
    void refusesUnregisteredDefinitionEvenWhenItsNameMatches(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        Path file = tempDir.resolve("sample.txt");
        Files.writeString(file, "content that should not be read");
        NativeToolDefinition registered = (NativeToolDefinition) definition(engine, "view_file");
        NativeToolDefinition forged =
                new NativeToolDefinition(
                        registered.name(),
                        registered.description(),
                        registered.capability(),
                        registered.defaultDanger(),
                        registered.requiresSemanticScreening(),
                        registered.toolClass(),
                        registered.argsClass(),
                        registered.paramHints());
        ToolCall call =
                new ToolCall(
                        "view_file", Map.of("absolutePath", file.toString()), "forged-definition");
        assertThrows(
                SecurityException.class, () -> executeAuthorized(engine, call, forged, tempDir));
    }

    @Test
    void checkedToolInterruptionRetainsCancellationClassification() throws Exception {
        var tool = spy(new FailingAgentTool());
        doThrow(new InterruptedException("cancelled"))
                .when(tool)
                .execute(any(FailingAgentArgs.class));
        var context = mock(ApplicationContext.class);
        when(context.getBeansOfType(AgentTool.class)).thenReturn(Map.of("failingAgentTool", tool));
        var engine =
                new ToolEngineImpl(
                        new ObjectMapper(),
                        List.of(),
                        context,
                        mock(SessionPlugins.class),
                        mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.init();
        try {
            var result =
                    executeAuthorized(
                            engine,
                            new ToolCall(
                                    "failing_agent", Map.of("reason", "cancelled"), "interrupted"),
                            definition(engine, "failing_agent"),
                            Path.of("."));
            assertEquals(ToolResultStatus.CANCELLED, result.status());
            assertEquals(ToolErrorCode.LIFECYCLE.TOOL_INTERRUPTED, result.errorCode());
            assertTrue(Thread.currentThread().isInterrupted());
        } finally {
            assertTrue(Thread.interrupted(), "test must clear its retained cancellation signal");
        }
    }

    @Test
    void agentFailureUsesPlainDiagnosticAndSuccessFalse() {
        ObjectMapper mapper =
                new ObjectMapper()
                        .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false);
        ApplicationContext appCtx = mock(ApplicationContext.class);
        when(appCtx.getBeansOfType(AgentTool.class))
                .thenReturn(Map.of("failingAgentTool", new FailingAgentTool()));
        ToolEngineImpl engine =
                new ToolEngineImpl(
                        mapper,
                        List.of(),
                        appCtx,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.init();

        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "failing_agent", Map.of("reason", "bad input"), "cid-agent-error"),
                        definition(engine, "failing_agent"),
                        Path.of("."));

        assertFalse(result.success());
        assertEquals("bad input", result.content());
        assertFalse(result.content().stripLeading().startsWith("{"));
    }

    @Test
    void missingRequiredAgentArgumentIsRejectedBeforeHandlerExecution() throws Exception {
        ObjectMapper mapper =
                new ObjectMapper()
                        .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false);
        FailingAgentTool tool = spy(new FailingAgentTool());
        ApplicationContext appCtx = mock(ApplicationContext.class);
        when(appCtx.getBeansOfType(AgentTool.class)).thenReturn(Map.of("failingAgentTool", tool));
        ToolEngineImpl engine =
                new ToolEngineImpl(
                        mapper,
                        List.of(),
                        appCtx,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.init();

        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall("failing_agent", Map.of(), "cid-agent-missing"),
                        definition(engine, "failing_agent"),
                        Path.of("."));

        assertFalse(result.success());
        assertTrue(
                result.content().contains("missing required parameter 'reason'"), result.content());
        verify(tool, never()).execute(any(FailingAgentArgs.class));
    }

    @Test
    void whitelistFiltersNativesKeepsAgents() {
        ToolEngineImpl engine = newEngine();
        List<ToolDefinition> active = engine.getActiveTools(Set.of("view_file"));
        // view_file (native, whitelisted); no agent beans in this test
        assertEquals(1, active.size());
    }

    @Test
    void resolveDefinitionDistinguishesFlavours() {
        ToolEngineImpl engine = newEngine();
        assertInstanceOf(NativeToolDefinition.class, definition(engine, "view_file"));
    }

    @Test
    void executeNativeReadsFile(@TempDir @NonNull Path tempDir) throws Exception {
        ToolEngineImpl engine = newEngine();
        Path file = tempDir.resolve("hello.txt");
        Files.writeString(file, "line one\nline two\n");

        ToolDefinition definition = definition(engine, "view_file");
        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall("view_file", Map.of("absolutePath", file.toString()), "cid-1"),
                        definition,
                        tempDir);
        assertTrue(result.success());
        assertTrue(result.content().contains("line one"));
    }

    @Test
    void filesystemExecutionWithoutGatewayPermitFailsClosed(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        Path file = tempDir.resolve("unapproved.txt");
        Files.writeString(file, "must not be read");

        ToolResult result =
                engine.execute(
                        new ToolCall(
                                "view_file", Map.of("absolutePath", file.toString()), "cid-none"),
                        definition(engine, "view_file"));

        assertFalse(result.success(), result.content());
        assertTrue(
                result.content().contains("not authorized for the current session"),
                result.content());
        assertFalse(result.content().contains("must not be read"), result.content());
    }

    @Test
    void filesystemExecutionRejectsArgumentsChangedAfterScreening(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        Path approved = tempDir.resolve("approved.txt");
        Path changed = tempDir.resolve("changed.txt");
        Files.writeString(approved, "approved content");
        Files.writeString(changed, "changed content");
        ToolDefinition definition = definition(engine, "view_file");
        ToolCall screened =
                new ToolCall(
                        "view_file", Map.of("absolutePath", approved.toString()), "cid-screened");
        ToolExecutionPermit permit =
                ToolExecutionPermit.capture(
                        screened, definition, Workspace.single(tempDir, PathMode.REAL));
        ToolCallContextHolder.set(
                new ToolCallContext(
                        "test-agent",
                        TEST_USER,
                        null,
                        ToolResultPresentationMode.BASIC,
                        permit.withCaller("test-agent", TEST_USER, null)));
        try {
            ToolResult result =
                    engine.execute(
                            new ToolCall(
                                    "view_file",
                                    Map.of("absolutePath", changed.toString()),
                                    "cid-changed"),
                            definition);
            assertFalse(result.success(), result.content());
            assertTrue(
                    result.content().contains("not authorized for the current session"),
                    result.content());
            assertFalse(result.content().contains("changed content"), result.content());
        } finally {
            ToolCallContextHolder.clear();
        }
    }

    @Test
    void filesystemToolsExposeOneCanonicalAbsolutePathParameter() {
        ToolEngineImpl engine = newEngine();

        Map<String, Class<?>> filesystemTools =
                Map.of(
                        "view_file", ViewFileTool.Args.class,
                        "list_dir", ListDirTool.Args.class,
                        "grep_search", GrepSearchTool.Args.class,
                        "write_to_file", WriteToFileTool.Args.class,
                        "replace_file_content", ReplaceFileContentTool.Args.class);

        filesystemTools.forEach(
                (toolName, argsClass) -> {
                    var schema = ToolSchemaCompiler.compileFromRecord(argsClass);
                    assertTrue(
                            schema.path("properties").has("absolutePath"),
                            toolName
                                    + " must expose the canonical absolutePath parameter: "
                                    + schema);
                    assertTrue(
                            StreamSupport.stream(schema.path("required").spliterator(), false)
                                    .anyMatch(node -> "absolutePath".equals(node.asText())),
                            toolName + " must require absolutePath: " + schema);
                    assertFalse(
                            schema.path("properties").has("directoryPath"),
                            toolName + " must not expose directoryPath: " + schema);
                    assertFalse(
                            schema.path("properties").has("searchPath"),
                            toolName + " must not expose searchPath: " + schema);
                    assertFalse(
                            schema.path("properties").has("targetFile"),
                            toolName + " must not expose targetFile: " + schema);
                });
    }

    @Test
    void invalidNativeArgumentsNameUnknownAndMissingParametersWithoutRunningTool(
            @TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();

        ToolResult result =
                executeWithCapturedPermit(
                        engine,
                        new ToolCall(
                                "list_dir", Map.of("wrongPath", tempDir.toString()), "cid-invalid"),
                        definition(engine, "list_dir"),
                        tempDir);

        assertFalse(result.success());
        assertTrue(result.content().contains("Invalid arguments for list_dir"), result.content());
        assertTrue(result.content().contains("unknown parameter 'wrongPath'"), result.content());
        assertTrue(
                result.content().contains("missing required parameter 'absolutePath'"),
                result.content());
        assertTrue(
                result.content().contains("Expected parameters: [absolutePath]"), result.content());
        assertFalse(result.content().contains("Tool execution failed: null"), result.content());
    }

    @Test
    void nullRequiredNativeArgumentIsRejectedBeforeDeserialization(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        ToolCall call =
                new ObjectMapper()
                        .readValue(
                                "{\"tool_name\":\"list_dir\",\"args\":{\"absolutePath\":null},"
                                        + "\"call_id\":\"cid-null\"}",
                                ToolCall.class);

        ToolResult result =
                executeWithCapturedPermit(engine, call, definition(engine, "list_dir"), tempDir);

        assertFalse(result.success());
        assertTrue(
                result.content().contains("missing required parameter 'absolutePath'"),
                result.content());
        assertFalse(result.content().contains("Tool execution failed: null"), result.content());
    }

    @Test
    void invalidNativeArgumentsReportNestedCommandFieldsBeforeProcessLaunch(
            @TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();

        ToolResult result =
                executeWithCapturedPermit(
                        engine,
                        new ToolCall(
                                "run_command",
                                Map.of(
                                        "commands",
                                        List.of(Map.of("program", "java", "args", List.of())),
                                        "timeout",
                                        1),
                                "cid-invalid-command"),
                        definition(engine, "run_command"),
                        tempDir);

        assertFalse(result.success());
        assertTrue(
                result.content().contains("unknown parameter 'commands[0].program'"),
                result.content());
        assertTrue(
                result.content().contains("missing required parameter 'commands[0].executable'"),
                result.content());
    }

    @Test
    void executeNativeListDirUsesCanonicalAbsolutePath(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        Files.writeString(tempDir.resolve("visible.txt"), "content");

        ToolDefinition definition = definition(engine, "list_dir");
        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "list_dir", Map.of("absolutePath", tempDir.toString()), "cid-list"),
                        definition,
                        tempDir);

        assertTrue(result.success(), result.content());
        assertTrue(result.content().contains("visible.txt"), result.content());
    }

    @Test
    void grepSearchAppliesIncludeGlobs(@TempDir @NonNull Path tempDir) throws Exception {
        ToolEngineImpl engine = newEngine();
        Files.writeString(tempDir.resolve("Included.java"), "needle\n");
        Files.writeString(tempDir.resolve("excluded.txt"), "needle\n");
        ToolDefinition definition = definition(engine, "grep_search");

        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "grep_search",
                                Map.of(
                                        "absolutePath",
                                        tempDir.toString(),
                                        "query",
                                        "needle",
                                        "includes",
                                        List.of("*.java")),
                                "cid-grep"),
                        definition,
                        tempDir);

        assertTrue(result.success(), result.content());
        assertTrue(result.content().contains("Included.java"), result.content());
        assertFalse(result.content().contains("excluded.txt"), result.content());
    }

    @Test
    void replaceFileContentIsBoundToTheApprovedLineRange(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        Path file = tempDir.resolve("range.txt");
        Files.writeString(file, "same\nkeep\nsame\n");
        ToolDefinition definition = definition(engine, "replace_file_content");

        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "replace_file_content",
                                Map.of(
                                        "absolutePath",
                                        file.toString(),
                                        "startLine",
                                        3,
                                        "endLine",
                                        3,
                                        "targetContent",
                                        "same",
                                        "replacementContent",
                                        "changed"),
                                "cid-range"),
                        definition,
                        tempDir);

        assertTrue(result.success(), result.content());
        assertEquals("same\nkeep\nchanged\n", Files.readString(file));
    }

    @Test
    void replaceFileContentRefusesTargetOutsideSelectedRange(@TempDir @NonNull Path tempDir)
            throws Exception {
        ToolEngineImpl engine = newEngine();
        Path file = tempDir.resolve("outside.txt");
        Files.writeString(file, "target\nkeep\n");
        ToolDefinition definition = definition(engine, "replace_file_content");

        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "replace_file_content",
                                Map.of(
                                        "absolutePath",
                                        file.toString(),
                                        "startLine",
                                        2,
                                        "endLine",
                                        2,
                                        "targetContent",
                                        "target",
                                        "replacementContent",
                                        "changed"),
                                "cid-outside"),
                        definition,
                        tempDir);

        assertFalse(result.success(), result.content());
        assertEquals("target\nkeep\n", Files.readString(file));
    }

    @Test
    void executeNativeListDirOnMissingPathReturnsSpecialPlaintextAndSuccessFalse(
            @TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        // A path under tempDir that does not exist - simulating the agent's "dropped parent
        // segment" bug (e.g. asking for E:\minecraft\versions when versions only exists under
        // E:\minecraft\.minecraft\versions).
        Path missing = tempDir.resolve("nonexistent/child");

        ToolDefinition definition = definition(engine, "list_dir");
        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "list_dir", Map.of("absolutePath", missing.toString()), "cid-x"),
                        definition,
                        tempDir);
        assertFalse(
                result.success(),
                "a native tool failure must use the structural failure channel so the agent does"
                        + " not mistake it for a successful call");
        assertTrue(
                result.content().contains("Not a directory"),
                "the body should be a plain actionable diagnostic: " + result.content());
        assertFalse(result.content().stripLeading().startsWith("{"), result.content());
    }

    @Test
    void executeNativeViewFileOnMissingPathReturnsSpecialPlaintextAndSuccessFalse(
            @TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        Path missing = tempDir.resolve("does-not-exist.txt");

        ToolDefinition definition = definition(engine, "view_file");
        ToolResult result =
                executeAuthorized(
                        engine,
                        new ToolCall(
                                "view_file", Map.of("absolutePath", missing.toString()), "cid-y"),
                        definition,
                        tempDir);
        assertFalse(
                result.success(),
                "view_file on a missing path must surface success=false through the dedicated"
                        + " failure channel");
        assertTrue(result.content().contains("Not a regular file"));
        assertFalse(result.content().stripLeading().startsWith("{"), result.content());
    }

    @Test
    void executeRunCommandRoutesThroughSubstrateNoShell(@TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        // Use the JDK's own java binary (guaranteed present) — argv[] direct exec, no shell.
        String exe =
                System.getProperty("os.name").toLowerCase().contains("win") ? "java.exe" : "java";
        String javaBin = Path.of(System.getProperty("java.home"), "bin", exe).toString();
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", javaBin, "args", List.of("-version"))),
                                "connect",
                                "STOP_ON_FAILURE",
                                "timeout",
                                30),
                        "cid-2");
        ToolDefinition definition = definition(engine, "run_command");
        ToolResult result = executeAuthorized(engine, call, definition, tempDir);
        assertTrue(result.success(), "java -version should exit 0");
        assertNotNull(result.content());
    }

    @Test
    void runCommandUsesTheSessionSelectedWorkspaceRoot(@TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        Path first = tempDir.resolve("first");
        Path selected = tempDir.resolve("selected");
        assertDoesNotThrow(() -> Files.createDirectories(first));
        assertDoesNotThrow(() -> Files.createDirectories(selected));
        Workspace workspace =
                new Workspace(
                        List.of(
                                WorkspaceRoot.of(first, TrustMarker.OWNED),
                                WorkspaceRoot.of(selected, TrustMarker.OWNED)),
                        PathMode.REAL,
                        1);
        String exe =
                System.getProperty("os.name").toLowerCase().contains("win") ? "java.exe" : "java";
        String javaBin = Path.of(System.getProperty("java.home"), "bin", exe).toString();
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                javaBin,
                                                "args",
                                                List.of("-XshowSettings:properties", "-version"))),
                                "timeout",
                                30),
                        "cid-selected-root");
        ToolDefinition definition = definition(engine, "run_command");
        var fixture = PROCESS_FIXTURES.get(engine);
        if (fixture == null) throw new AssertionError();
        ToolExecutionPermit permit = fixture.permit(call, definition, workspace);
        ToolCallContextHolder.set(
                new ToolCallContext(
                        fixture.agent,
                        fixture.userId,
                        fixture.session,
                        ToolResultPresentationMode.BASIC,
                        permit));
        try {
            ToolResult result = engine.execute(call, definition);
            assertTrue(result.success(), result.content());
            assertTrue(
                    result.content().contains(selected.toAbsolutePath().normalize().toString()),
                    result.content());
        } finally {
            ToolCallContextHolder.clear();
        }
    }

    @Test
    void runCommandRejectsModelSuppliedWorkingDirectory(@TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        ToolResult result =
                executeWithCapturedPermit(
                        engine,
                        new ToolCall(
                                "run_command",
                                Map.of(
                                        "commands",
                                        List.of(
                                                Map.of(
                                                        "executable",
                                                        "java",
                                                        "args",
                                                        List.of("-version"))),
                                        "cwd",
                                        tempDir.toString(),
                                        "timeout",
                                        30),
                                "cid-model-cwd"),
                        definition(engine, "run_command"),
                        tempDir);

        assertFalse(result.success());
        assertTrue(result.content().contains("unknown parameter 'cwd'"), result.content());
    }

    @Test
    @EnabledOnOs(OS.WINDOWS)
    void agentRunCommandAndRunTaskUseTheProductionWindowsSandbox(@TempDir @NonNull Path tempDir)
            throws Exception {
        WindowsSandboxFixture fixture = newWindowsSandboxFixture();
        try {
            List<String> probeArgs = List.of("/d", "/c", "echo", "agent-appcontainer-ok");
            Map<String, Object> command = Map.of("executable", "cmd", "args", probeArgs);

            ToolCall runCommand =
                    new ToolCall(
                            "run_command",
                            Map.of(
                                    "commands",
                                    List.of(command),
                                    "connect",
                                    "STOP_ON_FAILURE",
                                    "timeout",
                                    30),
                            "agent-runcmd");
            ToolResult commandResult =
                    executeAuthorized(
                            fixture.engine(),
                            runCommand,
                            definition(fixture.engine(), "run_command"),
                            tempDir);
            assertTrue(commandResult.success(), commandResult.content());
            assertTrue(
                    commandResult.content().contains("agent-appcontainer-ok"),
                    commandResult.content());

            ToolCall runTask =
                    new ToolCall(
                            "run_task",
                            Map.of("commands", List.of(command), "timeout", 30),
                            "agent-runtask");
            ToolResult started =
                    executeAuthorized(
                            fixture.engine(),
                            runTask,
                            definition(fixture.engine(), "run_task"),
                            tempDir);
            assertTrue(started.success(), started.content());
            JsonNode startedJson = fixture.mapper().readTree(started.content());
            assertEquals("started", startedJson.path("status").asText());
            String taskId = startedJson.path("taskId").asText();
            assertFalse(taskId.isBlank());

            JsonNode status = null;
            for (int i = 0; i < 200; i++) {
                ToolCall viewTask =
                        new ToolCall("view_task", Map.of("taskId", taskId), "agent-viewtask-" + i);
                ToolResult viewed =
                        executeAuthorized(
                                fixture.engine(),
                                viewTask,
                                definition(fixture.engine(), "view_task"),
                                tempDir);
                assertTrue(viewed.success(), viewed.content());
                status = fixture.mapper().readTree(viewed.content());
                if (!status.path("alive").asBoolean(true)) {
                    break;
                }
                Thread.sleep(50);
            }
            if (status == null) {
                throw new AssertionError("view_task returned no status");
            }
            assertFalse(status.path("alive").asBoolean(true), status.toString());
            assertEquals(0, status.path("exitCode").asInt(-1), status.toString());
            assertTrue(
                    status.path("recentOutput").asText().contains("agent-appcontainer-ok"),
                    status.toString());

            ToolCall stopTask =
                    new ToolCall("stop_task", Map.of("taskId", taskId), "agent-stoptask");
            ToolResult stopped =
                    executeAuthorized(
                            fixture.engine(),
                            stopTask,
                            definition(fixture.engine(), "stop_task"),
                            tempDir);
            assertTrue(stopped.success(), stopped.content());
            assertEquals(
                    "already_exited",
                    fixture.mapper().readTree(stopped.content()).path("status").asText());
        } finally {
            fixture.processes().close();
        }
    }

    @Test
    void processExecutionRejectsCommandChangedAfterScreening(@TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        String executable =
                Path.of(
                                System.getProperty("java.home"),
                                "bin",
                                System.getProperty("os.name").toLowerCase().contains("win")
                                        ? "java.exe"
                                        : "java")
                        .toString();
        ToolDefinition definition = definition(engine, "run_command");
        ToolCall screened =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                executable,
                                                "args",
                                                List.of("-version"))),
                                "timeout",
                                30),
                        "cid-screened-command");
        var fixture = PROCESS_FIXTURES.get(engine);
        if (fixture == null) throw new AssertionError("Missing process fixture");
        ToolExecutionPermit permit =
                fixture.permit(screened, definition, Workspace.single(tempDir, PathMode.REAL));
        ToolCallContextHolder.set(
                new ToolCallContext(
                        fixture.agent,
                        fixture.userId,
                        fixture.session,
                        ToolResultPresentationMode.BASIC,
                        permit));
        try {
            ToolCall changed =
                    new ToolCall(
                            "run_command",
                            Map.of(
                                    "commands",
                                    List.of(
                                            Map.of(
                                                    "executable",
                                                    executable,
                                                    "args",
                                                    List.of("-help"))),
                                    "timeout",
                                    30),
                            "cid-changed-command");
            ToolResult result = engine.execute(changed, definition);
            assertFalse(result.success(), result.content());
            assertTrue(
                    result.content().contains("not authorized for the current session"),
                    result.content());
        } finally {
            ToolCallContextHolder.clear();
        }
    }

    @Test
    void runCommandWithoutTimeoutIsRejected(@TempDir @NonNull Path tempDir) {
        ToolEngineImpl engine = newEngine();
        ToolResult result =
                executeWithCapturedPermit(
                        engine,
                        new ToolCall(
                                "run_command",
                                Map.of(
                                        "commands",
                                        List.of(
                                                Map.of(
                                                        "executable",
                                                        "java",
                                                        "args",
                                                        List.of("-version")))),
                                "cid-no-timeout"),
                        definition(engine, "run_command"),
                        tempDir);
        assertFalse(result.success(), "run_command without an explicit timeout must fail");
        assertTrue(result.content().contains("timeout"), "error must name the missing timeout");
    }

    @Test
    void discoveredRemoteToolExecutesOverSseTransport() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(
                "/mcp",
                exchange -> {
                    String request =
                            new String(
                                    exchange.getRequestBody().readAllBytes(),
                                    StandardCharsets.UTF_8);
                    String result =
                            request.contains("tools/list")
                                    ? "{\"tools\":[{\"name\":\"lookup_event\",\"description\":\"Look"
                                            + " up an"
                                            + " event\",\"inputSchema\":{\"type\":\"object\",\"properties\":{\"event_id\":{\"type\":\"string\"}},\"required\":[\"event_id\"]}}]}"
                                    : "{\"content\":[{\"type\":\"text\",\"text\":\"event"
                                            + " found\"}],\"isError\":false}";
                    byte[] response =
                            ("data: {\"jsonrpc\":\"2.0\",\"id\":1,\"result\":" + result + "}\n\n")
                                    .getBytes(StandardCharsets.UTF_8);
                    exchange.getResponseHeaders().set("Content-Type", "text/event-stream");
                    exchange.sendResponseHeaders(200, response.length);
                    exchange.getResponseBody().write(response);
                    exchange.close();
                });
        server.start();
        try {
            ToolEngineImpl engine = newEngine();
            String endpoint = "http://127.0.0.1:" + server.getAddress().getPort() + "/mcp";
            var definitions =
                    engine.discoverAndRegister(new McpTransport.SseMcpTransport(endpoint, ""));

            assertEquals(1, definitions.size());
            ToolCall call = new ToolCall("lookup_event", Map.of("event_id", "event-1"), "remote-1");
            ToolDefinition definition = definition(engine, "lookup_event");
            ToolResult result =
                    executeAuthorized(engine, call, definition, Path.of(".").toAbsolutePath());

            assertTrue(result.success(), result.content());
            assertEquals("event found", result.content());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void failedBuiltinInitializationPublishesNoPartialCatalog() {
        var context = mock(ApplicationContext.class);
        var engine =
                new ToolEngineImpl(
                        new ObjectMapper(),
                        List.of(new ViewFileTool()),
                        context,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        when(context.getBeansOfType(AgentTool.class))
                .thenAnswer(
                        invocation -> {
                            assertNull(
                                    engine.resolveDefinition("view_file"),
                                    "native tools must remain staged during agent discovery");
                            return Map.of("invalid", new UndeclaredAgentTool());
                        });
        assertThrows(IllegalArgumentException.class, engine::init);
        assertTrue(engine.getActiveTools(null).isEmpty());
        assertEquals(0, engine.catalogGeneration());
        when(context.getBeansOfType(AgentTool.class)).thenReturn(Map.of());
        engine.init();
        assertEquals("view_file", definition(engine, "view_file").name());
        assertEquals(1, engine.catalogGeneration());
    }

    @Test
    void duplicateBuiltinBatchCannotPublishOrReplaceAnExistingDefinition() {
        var context = mock(ApplicationContext.class);
        when(context.getBeansOfType(AgentTool.class)).thenReturn(Map.of());
        var engine =
                new ToolEngineImpl(
                        new ObjectMapper(),
                        List.of(new ViewFileTool(), new ViewFileTool()),
                        context,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        assertThrows(IllegalArgumentException.class, engine::init);
        assertNull(engine.resolveDefinition("view_file"));
        assertEquals(0, engine.catalogGeneration());
        var valid = newEngine();
        var before = definition(valid, "view_file");
        assertThrows(IllegalStateException.class, valid::init);
        assertSame(before, definition(valid, "view_file"));
        assertEquals(1, valid.catalogGeneration());
    }

    @Test
    void failedRemoteBatchPreservesCatalogAndExistingBindings() throws Exception {
        var payload =
                new java.util.concurrent.atomic.AtomicReference<String>(
                        "{\"tools\":[{\"name\":\"unique_tool\",\"inputSchema\":{\"type\":\"object\"}},{\"name\":\"view_file\",\"inputSchema\":{\"type\":\"object\"}}]}");
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(
                "/mcp",
                exchange -> {
                    exchange.getRequestBody().readAllBytes();
                    byte[] response =
                            ("{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":" + payload.get() + "}")
                                    .getBytes(StandardCharsets.UTF_8);
                    exchange.getResponseHeaders().set("Content-Type", "application/json");
                    exchange.sendResponseHeaders(200, response.length);
                    exchange.getResponseBody().write(response);
                    exchange.close();
                });
        server.start();
        try {
            var engine = newEngine();
            var original = definition(engine, "view_file");
            var snapshot = engine.getActiveTools(null);
            var transport =
                    new McpTransport.SseMcpTransport(
                            "http://127.0.0.1:" + server.getAddress().getPort() + "/mcp", "");
            assertThrows(
                    IllegalArgumentException.class, () -> engine.discoverAndRegister(transport));
            assertNull(engine.resolveDefinition("unique_tool"));
            assertSame(original, definition(engine, "view_file"));
            assertEquals(1, engine.catalogGeneration());
            payload.set(
                    "{\"tools\":[{\"name\":\"Lookup.Event/v1\",\"inputSchema\":{\"type\":\"object\"}}]}");
            assertEquals(1, engine.discoverAndRegister(transport).size());
            var remote = definition(engine, "Lookup.Event/v1");
            assertEquals(2, engine.catalogGeneration());
            assertEquals(6, snapshot.size());
            assertEquals(7, engine.getActiveTools(null).size());
            assertThrows(UnsupportedOperationException.class, snapshot::clear);
            assertSame(original, definition(engine, "view_file"));
            assertThrows(
                    IllegalArgumentException.class, () -> engine.discoverAndRegister(transport));
            assertSame(remote, definition(engine, "Lookup.Event/v1"));
            assertEquals(2, engine.catalogGeneration());
        } finally {
            server.stop(0);
        }
    }
}
