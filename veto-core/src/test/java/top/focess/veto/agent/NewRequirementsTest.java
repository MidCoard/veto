package top.focess.veto.agent;

import static org.junit.jupiter.api.Assertions.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.Mockito;
import top.focess.veto.agent.identity.SystemPromptResolver;
import top.focess.veto.agent.intercept.HitlRegistry;
import top.focess.veto.agent.intercept.IngressDefenseTestSupport;
import top.focess.veto.agent.loop.ContextBudgetConfiguration;
import top.focess.veto.agent.loop.PromptCompiler;
import top.focess.veto.agent.screening.DangerComputation;
import top.focess.veto.agent.screening.DeployerPolicy;
import top.focess.veto.agent.screening.ProtectedSet;
import top.focess.veto.agent.tool.NativeToolDefinition;
import top.focess.veto.agent.tool.ToolDefinition;
import top.focess.veto.agent.tool.ToolEngine;
import top.focess.veto.agent.translation.VetoCapabilityTranslator;
import top.focess.veto.agent.workspace.PathMode;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.agent.AgentResult;
import top.focess.veto.api.agent.AgentState;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.tool.ParamCategory;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.agent.tool.ToolResult;
import top.focess.veto.api.llm.LlmBinding;
import top.focess.veto.api.llm.LlmOptions;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.llm.VetoResponse;
import top.focess.veto.api.llm.exceptions.LlmException;
import top.focess.veto.api.process.Command;
import top.focess.veto.bus.SessionActions;
import top.focess.veto.llm.core.ToolResultPresenter;
import top.focess.veto.llm.core.UniformLLMCaller;
import top.focess.veto.vault.TestUsers;

@SuppressWarnings("initialization.field.uninitialized")
class NewRequirementsTest {

    @TempDir @NonNull Path root;

    @BeforeEach
    void canonicalizeRoot() throws Exception {
        root = root.toRealPath();
    }

    private @NonNull NativeToolDefinition execDef() {
        return new NativeToolDefinition(
                "run_command",
                "exec",
                ToolCapability.PROCESS_EXECUTION,
                Danger.ELEVATED,
                false,
                Object.class,
                ExecArgs.class,
                Map.of());
    }

    private @NonNull NativeToolDefinition readDef() {
        return new NativeToolDefinition(
                "view_file",
                "read",
                ToolCapability.WORKSPACE_READ,
                Danger.SAFE,
                false,
                Object.class,
                ReadArgs.class,
                Map.of("path", ParamCategory.FILESYSTEM_PATH));
    }

    public record ExecArgs(List<Command> commands, String cwd) {}

    public record ReadArgs(String path) {}

    private static class TestToolEngine implements ToolEngine {
        private final @NonNull Map<String, ToolDefinition> tools = new HashMap<>();
        private final @NonNull List<String> executed = new ArrayList<>();

        public void register(@NonNull ToolDefinition def) {
            tools.put(def.name(), def);
        }

        @Override
        public @NonNull List<ToolDefinition> getActiveTools(Set<String> whitelist) {
            return new ArrayList<>(tools.values());
        }

        @Override
        public ToolDefinition resolveDefinition(@NonNull String toolName) {
            return tools.get(toolName);
        }

        @Override
        public @NonNull ToolResult execute(@NonNull ToolCall call, @NonNull ToolDefinition def) {
            executed.add(call.callId());
            return ToolResult.success(call.toolName(), call.callId(), "success");
        }
    }

    private static @NonNull UniformLLMCaller scripted(
            @NonNull VetoResponse @NonNull ... responses) {
        ArrayDeque<VetoResponse> queue = new ArrayDeque<>(List.of(responses));
        return (request, modelSessionId) -> {
            VetoResponse r = queue.poll();
            if (r == null) {
                throw new IllegalStateException("scripted caller exhausted");
            }
            return r;
        };
    }

    @Test
    void refusedHoldsBatchAndDisplaysNotice() throws Exception {
        TestToolEngine mcpEngine = new TestToolEngine();
        mcpEngine.register(execDef());
        mcpEngine.register(readDef());

        AtomicReference<String> streamedMessage = new AtomicReference<>();
        HitlRegistry hitlRegistry = new HitlRegistry(null, Mockito.mock(SessionActions.class));

        ToolCall ncCall =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                        List.of(Map.of("executable", "nc", "args", List.of("-l"))),
                                "cwd", root.toString()),
                        "call-nc");

        UniformLLMCaller caller =
                scripted(
                        new VetoResponse(
                                "I will start netcat.",
                                List.of(
                                        ncCall,
                                        new ToolCall(
                                                "view_file",
                                                Map.of(
                                                        "path",
                                                        root.resolve("after.txt").toString()),
                                                "call-after")),
                                "Starting..."));

        ObjectMapper mapper = new ObjectMapper();
        PromptCompiler compiler =
                new PromptCompiler(
                        new VetoCapabilityTranslator(),
                        new SystemPromptResolver(),
                        mapper,
                        new ToolResultPresenter(mapper),
                        "FULL_ACCESS",
                        new ContextBudgetConfiguration(),
                        32000,
                        0.9);

        AgentService service =
                AgentServiceTestSupport.create(
                        new AgentServiceTestSupport.Dependencies(),
                        mcpEngine,
                        hitlRegistry,
                        IngressDefenseTestSupport.inMemory(),
                        compiler,
                        caller,
                        mapper,
                        List.of(),
                        "REAL",
                        50L,
                        "FULL_ACCESS",
                        "STRICT",
                        null,
                        null);

        String agentKey = "refused-test";
        CompletableFuture<AgentResult> resultFuture =
                CompletableFuture.supplyAsync(
                        () -> {
                            try {
                                return service.submit(
                                        agentKey,
                                        "Run netcat",
                                        new LlmBinding(
                                                ProviderType.DEEPSEEK,
                                                "stub",
                                                "key",
                                                LlmOptions.defaults(),
                                                "system"),
                                        Duration.ofSeconds(10),
                                        msg -> {
                                            System.out.println(
                                                    "TEST DEBUG: streamedMessage set called with"
                                                            + " message: "
                                                            + msg);
                                            streamedMessage.set(msg);
                                        },
                                        TestUsers.OWNER);
                            } catch (Exception e) {
                                System.out.println("TEST DEBUG: exception in submit thread: " + e);
                                e.printStackTrace();
                                throw new RuntimeException(e);
                            }
                        });

        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        VetoAgent agent = null;
        while (System.nanoTime() < deadline) {
            agent = service.agent(agentKey);
            if (agent != null && agent.state() == AgentState.INTERCEPTED) {
                System.out.println("TEST DEBUG: found agent in INTERCEPTED state");
                break;
            }
            Thread.sleep(10);
        }

        if (agent == null) throw new AssertionError("agent should not be null");
        System.out.println("TEST DEBUG: agent final checked state: " + agent.state());
        System.out.println("TEST DEBUG: agent history: " + agent.history());
        System.out.println("TEST DEBUG: streamedMessage current value: " + streamedMessage.get());

        assertEquals(AgentState.INTERCEPTED, agent.state());
        String streamed = streamedMessage.get();
        if (streamed == null) throw new AssertionError("streamed message should not be null");
        assertTrue(streamed.contains("CRITICAL"));

        long pendingDeadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        while (hitlRegistry.pendingFor(agent.id()).isEmpty() && System.nanoTime() < pendingDeadline)
            Thread.sleep(10);
        var pending = hitlRegistry.pendingFor(agent.id());
        assertEquals(1, pending.size());
        assertEquals("call-nc", pending.getFirst().callId());
        assertEquals(Danger.CRITICAL, pending.getFirst().danger());
        assertEquals(List.of("EXEC_DECLINE"), pending.getFirst().options());
        // An unoffered approval must only end the hold as refusal, never authorize execution.
        assertTrue(hitlRegistry.resolveOption(agent.id(), "call-nc", "ACCEPT_COMMAND"));
        AgentResult result = resultFuture.get(5, TimeUnit.SECONDS);
        assertFalse(result.success());
        long idleDeadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        while (agent.state() != AgentState.IDLE && System.nanoTime() < idleDeadline)
            Thread.sleep(10);
        assertEquals(AgentState.IDLE, agent.state());
        assertTrue(mcpEngine.executed.isEmpty(), "Refusal must prevent every call in the batch");
        assertTrue(hitlRegistry.pendingFor(agent.id()).isEmpty());
    }

    @Test
    void fullAccessClassifiesSensitiveAndUnresolvableDevicePaths() throws Exception {
        DangerComputation dc = new DangerComputation();
        Workspace ws = Workspace.single(root, PathMode.REAL);

        ToolCall callSsh =
                new ToolCall("view_file", Map.of("path", root.resolve(".ssh/id_rsa").toString()));
        Danger dangerSsh =
                dc.compute(
                        readDef(), callSsh, ws, DeployerPolicy.FULL_ACCESS, ProtectedSet.empty());
        assertEquals(Danger.DANGEROUS, dangerSsh);

        boolean windows =
                System.getProperty("os.name", "").toLowerCase(Locale.ROOT).startsWith("windows");
        String devPath = windows ? "\\\\.\\PhysicalDrive0" : "/dev/null";
        ToolCall callDev = new ToolCall("view_file", Map.of("path", devPath));
        Danger dangerDev =
                dc.compute(
                        readDef(), callDev, ws, DeployerPolicy.FULL_ACCESS, ProtectedSet.empty());
        // A Windows device namespace path has no canonical workspace target.
        assertEquals(windows ? Danger.CRITICAL : Danger.DANGEROUS, dangerDev);
    }

    @Test
    void nativeBridgeDisconnectTriggersIdle() throws Exception {
        TestToolEngine mcpEngine = new TestToolEngine();

        UniformLLMCaller caller =
                (request, modelSessionId) -> {
                    throw new LlmException(
                            "Local SLM process disconnected unexpectedly.", false) {};
                };

        ObjectMapper mapper = new ObjectMapper();
        PromptCompiler compiler =
                new PromptCompiler(
                        new VetoCapabilityTranslator(),
                        new SystemPromptResolver(),
                        mapper,
                        new ToolResultPresenter(mapper),
                        "FULL_ACCESS",
                        new ContextBudgetConfiguration(),
                        32000,
                        0.9);

        AgentService service =
                AgentServiceTestSupport.create(
                        new AgentServiceTestSupport.Dependencies(),
                        mcpEngine,
                        new HitlRegistry(null, Mockito.mock(SessionActions.class)),
                        IngressDefenseTestSupport.inMemory(),
                        compiler,
                        caller,
                        mapper,
                        List.of(),
                        "REAL",
                        50L,
                        "FULL_ACCESS",
                        "STRICT",
                        null,
                        null);

        String agentKey = "disconnect-test";
        AgentResult result =
                service.submit(
                        agentKey,
                        "Hello assistant",
                        new LlmBinding(
                                ProviderType.DEEPSEEK,
                                "stub",
                                "key",
                                LlmOptions.defaults(),
                                "system"),
                        Duration.ofSeconds(2),
                        msg -> {},
                        TestUsers.OWNER);

        assertFalse(result.success());
        VetoAgent agent = service.agent(agentKey);
        if (agent == null) throw new AssertionError("expected agent");
        long idleDeadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        while (agent.state() != AgentState.IDLE && System.nanoTime() < idleDeadline)
            Thread.sleep(10);
        assertEquals(AgentState.IDLE, agent.state());
    }
}
