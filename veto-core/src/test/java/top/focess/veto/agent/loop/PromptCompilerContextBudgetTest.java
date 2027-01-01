package top.focess.veto.agent.loop;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.mock;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.jspecify.annotations.NonNull;
import org.jspecify.annotations.Nullable;
import org.junit.jupiter.api.Test;
import top.focess.veto.agent.TurnRecord;
import top.focess.veto.agent.TurnType;
import top.focess.veto.agent.identity.AgentPersona;
import top.focess.veto.agent.identity.Role;
import top.focess.veto.agent.identity.SystemPromptResolver;
import top.focess.veto.agent.translation.CapabilityTranslator;
import top.focess.veto.agent.translation.VetoCapabilityTranslator;
import top.focess.veto.agent.workspace.PathMode;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.agent.tool.ToolResult;
import top.focess.veto.api.llm.ChatMessage;
import top.focess.veto.api.llm.LlmOptions;
import top.focess.veto.api.llm.LlmOptions.Invocation;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.ResponseContract;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.api.llm.VetoRequest;
import top.focess.veto.llm.core.*;
import top.focess.veto.llm.core.ToolResultPresenter;

class PromptCompilerContextBudgetTest {
    @Test
    void authoredRuntimeObservationRetainsItsExactTextAndSourcesAfterJsonRoundTrip()
            throws Exception {
        var compiler = compiler(32000);
        var original =
                new TurnRecord(2, TurnType.EXECUTION_ERROR, Map.of("outcome", "INTERRUPTED"), null);
        var recorded = compiler.recordRuntimeSource(original);
        assertTrue(recorded.payload().containsKey("prompt_source"));
        ObjectMapper mapper = new ObjectMapper().registerModule(new JavaTimeModule());
        var restored = mapper.readValue(mapper.writeValueAsString(recorded), TurnRecord.class);
        var messages =
                compiler.resolveRewinds(
                        List.of(TurnRecord.userPrompt(1, "Old task"), restored),
                        ToolResultPresentationMode.BASIC);
        var observation = messages.getLast();
        assertEquals(recorded.payload().get("compiled_observation"), observation.content());
        assertFalse(observation.promptSources().isEmpty());
        assertEquals(List.of(2), observation.sourceTurns());
    }

    @Test
    void retainsInterruptedGuideContentBeforeNewInputWithoutInventingToolCalls() {
        String plan = "{\"guide\":{\"actions\":[{\"type\":\"tool\",\"tool\":\"run_command\"}]}}";
        var thought = TurnRecord.assistantThought(2, plan);
        var interrupted =
                new TurnRecord(3, TurnType.EXECUTION_ERROR, Map.of("outcome", "INTERRUPTED"), null);
        for (List<TurnRecord> history :
                List.of(
                        List.of(
                                TurnRecord.userPrompt(1, "Old task"),
                                thought,
                                TurnRecord.userPrompt(4, "New task only")),
                        List.of(
                                TurnRecord.userPrompt(1, "Old task"),
                                thought,
                                interrupted,
                                TurnRecord.userPrompt(4, "New task only")))) {
            var messages =
                    compiler(32000).resolveRewinds(history, ToolResultPresentationMode.BASIC);
            assertEquals("assistant", messages.get(1).role());
            assertEquals(plan, messages.get(1).content());
            assertEquals(List.of(2), messages.get(1).sourceTurns());
            assertTrue(messages.stream().allMatch(message -> message.callId() == null));
            assertTrue(messages.getLast().content().contains("New task only"));
            if (history.contains(interrupted)) {
                assertTrue(messages.get(2).content().contains("no longer pending"));
                assertEquals(List.of(3), messages.get(2).sourceTurns());
            }
        }
    }

    @Test
    void retainsConsecutiveThoughtsAndAnswerButStillMergesToolReasoning() {
        var first = TurnRecord.assistantThought(1, "first plan");
        var second =
                new TurnRecord(
                        2,
                        TurnType.ASSISTANT_THOUGHT,
                        Map.of("response", "second plan", "reasoning_content", "reasoning"),
                        null);
        var answer = TurnRecord.assistantResponse(3, "answer");
        var messages =
                compiler(32000)
                        .resolveRewinds(
                                List.of(first, second, answer), ToolResultPresentationMode.BASIC);
        assertEquals(
                List.of("first plan", "second plan", "answer"),
                messages.stream().map(ChatMessage::content).toList());
        assertEquals(
                List.of(List.of(1), List.of(2), List.of(3)),
                messages.stream().map(ChatMessage::sourceTurns).toList());
        var call =
                new TurnRecord(
                        4,
                        TurnType.TOOL_CALL,
                        Map.of("call_id", "call", "tool_name", "view_file", "args", Map.of()),
                        null);
        var merged =
                compiler(32000)
                        .resolveRewinds(
                                List.of(
                                        second,
                                        new TurnRecord(
                                                3,
                                                TurnType.TOKEN_USAGE,
                                                Map.of("inputTokens", 10),
                                                null),
                                        call),
                                ToolResultPresentationMode.BASIC);
        assertEquals(1, merged.size());
        assertEquals("second plan", merged.getFirst().content());
        assertEquals("reasoning", merged.getFirst().reasoningContent());
        assertEquals("call", merged.getFirst().callId());
        assertEquals(List.of(2, 4), merged.getFirst().sourceTurns());
    }

    @Test
    void isolatedReaderReservesModelOutputAndKeepsItsConfiguredCeiling() {
        CapabilityTranslator translator = mock(CapabilityTranslator.class);
        var compiler = PromptCompiler.isolated(translator, mapper, "Reader rules", 20000);
        var messages =
                List.of(ChatMessage.system("Reader rules"), ChatMessage.user("读取".repeat(400)));
        var schema = mapper.createObjectNode().put("description", "schema ".repeat(200));
        for (ProviderType provider : List.of(ProviderType.ANTHROPIC, ProviderType.DEEPSEEK)) {
            var fits =
                    new VetoRequest(
                            "Reader rules",
                            "Read",
                            List.of(),
                            provider,
                            "reader",
                            "unused",
                            new LlmOptions(null, null, 1000, null, 12000),
                            messages,
                            null,
                            true,
                            ResponseContract.ordinary());
            assertEquals(messages, compiler.fitRequest(fits).messages());
            var outputHeavy =
                    new VetoRequest(
                            fits.systemPrompt(),
                            fits.userPrompt(),
                            fits.tools(),
                            provider,
                            fits.modelName(),
                            fits.credentialKey(),
                            new LlmOptions(null, null, 11000, null, 12000),
                            messages,
                            null,
                            true,
                            ResponseContract.ordinary());
            assertThrows(IllegalStateException.class, () -> compiler.fitRequest(outputHeavy));
            assertEquals(messages, outputHeavy.messages());
            var localCeiling = PromptCompiler.isolated(translator, mapper, "Reader rules", 1000);
            assertThrows(IllegalStateException.class, () -> localCeiling.fitRequest(fits));
        }
    }

    @Test
    void recoveryObservationConsumesTheConfiguredInputBudget() {
        var persona = new AgentPersona("test", "test", "test", Set.of(), Role.MATE);
        var workspace =
                Workspace.single(Path.of(System.getProperty("user.dir", ".")), PathMode.REAL);
        var history = List.of(TurnRecord.userPrompt(1, "New task"));
        var compiler = compiler(32000);
        assertDoesNotThrow(
                () ->
                        compiler.compile(
                                persona,
                                workspace,
                                null,
                                history,
                                1.1,
                                ToolResultPresentationMode.BASIC,
                                10000L));
        assertThrows(
                IllegalStateException.class,
                () ->
                        compiler.compile(
                                persona,
                                workspace,
                                null,
                                List.of(
                                        history.getFirst(),
                                        TurnRecord.userPrompt(2, "observation ".repeat(50000))),
                                1.1,
                                ToolResultPresentationMode.BASIC,
                                10000L));
    }

    @Test
    void approvalReceiptsRemainBoundToResultsAcrossCompilationAndRewind() {
        var persona = new AgentPersona("test", "test", "test", Set.of(), Role.MATE);
        var workspace =
                Workspace.single(Path.of(System.getProperty("user.dir", ".")), PathMode.REAL);
        for (ToolResultPresentationMode mode :
                List.of(ToolResultPresentationMode.BASIC, ToolResultPresentationMode.DETAILED)) {
            var result = ToolResult.success("run_task", "approved-call", "raw output");
            String original = new ToolResultPresenter(mapper).present(result, mode);
            var recorded = TurnRecord.presentedToolResponse(3, result, original, mode);
            Map<@NonNull String, @Nullable Object> payload = new HashMap<>(recorded.payload());
            payload.put(
                    "approval",
                    Map.of("decision", "ACCEPT_COMMAND", "decisionSource", "CLIENT_RESPONSE"));
            var receipt = new TurnRecord(3, TurnType.TOOL_RESPONSE, payload, null);
            List<TurnRecord> history =
                    List.of(
                            TurnRecord.userPrompt(1, "Run the requested task"),
                            TurnRecord.toolCall(
                                    2, new ToolCall("run_task", Map.of(), "approved-call")),
                            receipt,
                            TurnRecord.userPrompt(4, "A different request"));
            var nativeCompiler = compiler(32000);
            var nativeMessages =
                    nativeCompiler.resolveRewinds(history, mode, Invocation.LOCAL_NATIVE);
            assertEquals(
                    List.of("user", "assistant", "tool", "user"),
                    nativeMessages.stream().map(message -> message.role()).toList());
            assertEquals(original, nativeMessages.get(2).content());
            assertTrue(receipt.payload().containsKey("approval"));
            assertEquals(
                    "Custom task",
                    nativeCompiler
                            .linkSystemSource(
                                    persona,
                                    workspace,
                                    "Custom task\n",
                                    mode,
                                    Invocation.LOCAL_NATIVE)
                            .text());
            assertThrows(
                    IllegalArgumentException.class,
                    () ->
                            nativeCompiler.linkSystemSource(
                                    persona, workspace, null, mode, Invocation.LOCAL_NATIVE));
            var compiled = compiler(32000).compile(persona, workspace, null, history, 1.1, mode);
            var messages = compiled.messages();
            var response =
                    messages.stream()
                            .filter(m -> "tool".equals(m.role()))
                            .findFirst()
                            .orElseThrow();
            assertEquals(original, response.content());
            assertEquals("approved-call", response.callId());
            int index = messages.indexOf(response);
            var observation = messages.get(index + 1);
            assertEquals("user", observation.role());
            assertTrue(observation.content().contains("CLIENT_RESPONSE"));
            assertTrue(observation.content().contains("approved-call"));
            assertEquals(List.of(3), observation.sourceTurns());
            assertEquals("A different request", messages.get(index + 2).content());

            var rewound =
                    compiler(32000)
                            .resolveRewinds(
                                    List.of(
                                            history.get(0),
                                            history.get(1),
                                            receipt,
                                            TurnRecord.rewind(4, 0)),
                                    mode);
            assertTrue(
                    rewound.stream()
                            .noneMatch(m -> m.content().contains("Runtime approval observation")));
            payload.put(
                    "approval",
                    Map.of("decision", "INVENTED", "decisionSource", "CLIENT_RESPONSE"));
            var invalid = new TurnRecord(3, TurnType.TOOL_RESPONSE, payload, null);
            assertEquals(1, compiler(32000).resolveRewinds(List.of(invalid), mode).size());
            assertEquals(1, compiler(32000).resolveRewinds(List.of(recorded), mode).size());
        }
    }

    private final @NonNull ObjectMapper mapper = new ObjectMapper();

    @Test
    void executionFailureRemainsOutOfTheNextProviderConversation() {
        var history =
                List.of(
                        TurnRecord.userPrompt(1, "First request"),
                        new TurnRecord(
                                2,
                                TurnType.EXECUTION_ERROR,
                                Map.of("content", "private failure detail"),
                                null),
                        TurnRecord.userPrompt(3, "Try again"));
        var persona = new AgentPersona("test", "test", "test", Set.of(), Role.STANDALONE);
        var workspace =
                Workspace.single(Path.of(System.getProperty("user.dir", ".")), PathMode.REAL);
        var compiled = compiler(32000).compile(persona, workspace, null, history, 1.1);
        assertFalse(
                compiled.messages().stream()
                        .anyMatch(message -> "private failure detail".equals(message.content())));
    }

    @Test
    void replayedCancellationSeparatesRequestsWithoutExposingFailureDetails() {
        var persona = new AgentPersona("test", "test", "test", Set.of(), Role.STANDALONE);
        var workspace =
                Workspace.single(Path.of(System.getProperty("user.dir", ".")), PathMode.REAL);
        for (boolean started : List.of(true, false)) {
            Map<String, Object> payload = new HashMap<>();
            payload.put("content", "private provider detail");
            payload.put("outcome", "CANCELLED");
            if (started) payload.put("requestId", "cancelled-request");
            List<TurnRecord> history =
                    List.of(
                            TurnRecord.userPrompt(1, "Old work"),
                            new TurnRecord(2, TurnType.EXECUTION_ERROR, payload, null),
                            TurnRecord.userPrompt(3, "New work"));
            var compiled = compiler(32000).compile(persona, workspace, null, history, 1.1);
            assertEquals(
                    started,
                    compiled.messages().stream()
                            .anyMatch(
                                    message ->
                                            message.content().contains("[Runtime cancellation]")));
            assertFalse(
                    compiled.messages().stream()
                            .anyMatch(
                                    message ->
                                            message.content().contains("private provider detail")));
            if (started) {
                var boundary =
                        compiled.messages().stream()
                                .filter(
                                        message ->
                                                message.content()
                                                        .contains("[Runtime cancellation]"))
                                .findFirst()
                                .orElseThrow()
                                .content();
                assertTrue(boundary.contains("At this point in the recorded history"));
                assertTrue(boundary.contains("does not describe any later request"));
            }
        }
    }

    @Test
    void explicitTierWindowReachesSubmissionBudgetWithoutRaisingTheFallbackLimit() {
        String system = "word ".repeat(40000);
        var fallback =
                request(
                        system,
                        List.of(ChatMessage.system(system), ChatMessage.user("Explain TCP")));
        var configured =
                new VetoRequest(
                        system,
                        fallback.userPrompt(),
                        fallback.tools(),
                        fallback.providerType(),
                        fallback.modelName(),
                        fallback.credentialKey(),
                        new LlmOptions(0.2, null, 7000, null, 128000),
                        fallback.messages(),
                        fallback.baseUrl(),
                        true,
                        ResponseContract.ordinary());
        var compiler = compiler(32000);
        assertSame(configured, compiler.fitRequest(configured));
        assertThrows(IllegalStateException.class, () -> compiler.fitRequest(fallback));
        var small =
                new VetoRequest(
                        system,
                        configured.userPrompt(),
                        configured.tools(),
                        configured.providerType(),
                        configured.modelName(),
                        configured.credentialKey(),
                        new LlmOptions(0.2, null, 7000, null, 32000),
                        configured.messages(),
                        configured.baseUrl(),
                        true,
                        ResponseContract.ordinary());
        assertThrows(IllegalStateException.class, () -> compiler.fitRequest(small));
        assertEquals(fallback.messages(), configured.messages());
    }

    @Test
    void compilationKeepsThePriorTopicWithTheConfiguredModelBudget() {
        var config = new ContextBudgetConfiguration();
        config.setModelInputTokens(Map.of("DEEPSEEK/test-model", 128000));
        var compiler = compiler(32000, config);
        var history =
                List.of(
                        TurnRecord.agentInit(
                                1, "standalone", "s".repeat(83423), "DEEPSEEK", "test-model"),
                        TurnRecord.userPrompt(2, "Explain TCP"),
                        TurnRecord.assistantResponse(3, "TCP handshake " + "a".repeat(2124)),
                        TurnRecord.userPrompt(4, "Can you draw a diagram?"));
        var persona = new AgentPersona("test", "test", "test", Set.of(), Role.STANDALONE);
        var workspace =
                Workspace.single(Path.of(System.getProperty("user.dir", ".")), PathMode.REAL);
        var compiled = compiler.compile(persona, workspace, null, history, 1.1);
        assertEquals(0, compiled.trimmedTurns());
        assertEquals(4, compiled.messages().size());
        assertEquals("Explain TCP", compiled.messages().get(1).content());
        assertTrue(compiled.messages().get(2).content().startsWith("TCP handshake"));
        assertThrows(
                IllegalStateException.class,
                () -> compiler(32000).compile(persona, workspace, null, history, 1.1));
        assertEquals(4, history.size());
    }

    private @NonNull PromptCompiler compiler(int limit) {
        return compiler(limit, new ContextBudgetConfiguration());
    }

    private @NonNull PromptCompiler compiler(
            int limit, @NonNull ContextBudgetConfiguration configuration) {
        var compiler =
                new PromptCompiler(
                        new VetoCapabilityTranslator(),
                        new SystemPromptResolver(),
                        mapper,
                        new ToolResultPresenter(mapper),
                        "FULL_ACCESS",
                        configuration,
                        limit,
                        0.9);
        return compiler;
    }

    private @NonNull VetoRequest request(
            @NonNull String system, @NonNull List<ChatMessage> messages) {
        return new VetoRequest(
                system,
                messages.getLast().content(),
                List.of(),
                ProviderType.DEEPSEEK,
                "test-model",
                "unused",
                LlmOptions.defaults(),
                messages,
                null,
                true,
                ResponseContract.ordinary());
    }

    @Test
    void preservesTopicAndAnswerOrRejectsInsteadOfDroppingThem() {
        var compiler = compiler(1000);
        var messages =
                List.of(
                        ChatMessage.system("s".repeat(1700)),
                        ChatMessage.user("Explain TCP"),
                        ChatMessage.assistant("a".repeat(500)),
                        ChatMessage.user("Can you draw a diagram?"));
        var request = request(messages.getFirst().content(), messages);
        assertSame(request, compiler.fitRequest(request, 0.5));
        var error =
                assertThrows(IllegalStateException.class, () -> compiler.fitRequest(request, 1.2));
        assertTrue(
                String.valueOf(error.getMessage()).contains("No conversation history was removed"));
        assertEquals(messages, request.messages());
    }

    @Test
    void systemAloneCannotSilentlyExceedTheBudget() {
        var request = request("x".repeat(4000), List.of(ChatMessage.user("hello")));
        assertThrows(IllegalStateException.class, () -> compiler(1000).fitRequest(request));
    }

    @Test
    void countsToolArguments() {
        var toolHistory =
                List.of(
                        ChatMessage.user("read"),
                        ChatMessage.assistantToolCall("c1", "read", "x".repeat(4000), "", null),
                        ChatMessage.toolResult("c1", "done"),
                        ChatMessage.user("continue"));
        assertThrows(
                IllegalStateException.class,
                () -> compiler(1000).fitRequest(request("system", toolHistory)));
    }

    @Test
    void explicitModelBudgetDoesNotRaiseUnknownModelsFallback() {
        var config = new ContextBudgetConfiguration();
        config.setModelInputTokens(Map.of("DEEPSEEK/test-model", 8000));
        var compiler = compiler(1000, config);
        var request = request("x".repeat(4000), List.of(ChatMessage.user("hello")));
        assertSame(request, compiler.fitRequest(request));
        var other =
                new VetoRequest(
                        request.systemPrompt(),
                        request.userPrompt(),
                        request.tools(),
                        ProviderType.OPENAI,
                        request.modelName(),
                        "unused",
                        request.options(),
                        request.messages(),
                        null,
                        true,
                        ResponseContract.ordinary());
        assertThrows(IllegalStateException.class, () -> compiler.fitRequest(other));
        assertThrows(
                IllegalArgumentException.class,
                () -> config.setModelInputTokens(Map.of("DEEPSEEK/test-model", 0)));
    }
}
