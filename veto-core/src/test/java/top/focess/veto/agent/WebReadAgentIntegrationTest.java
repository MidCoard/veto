package top.focess.veto.agent;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import java.net.URI;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.mockito.Mockito;
import org.springframework.context.ApplicationContext;
import top.focess.veto.agent.capability.DestinationTestGrants;
import top.focess.veto.agent.capability.NetworkEgressCapabilityImpl;
import top.focess.veto.agent.identity.SystemPromptResolver;
import top.focess.veto.agent.intercept.HitlRegistry;
import top.focess.veto.agent.intercept.IngressDefenseTestSupport;
import top.focess.veto.agent.intercept.VetoOption;
import top.focess.veto.agent.loop.ContextBudgetConfiguration;
import top.focess.veto.agent.loop.PromptCompiler;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.agent.tool.ToolEngineImpl;
import top.focess.veto.agent.translation.VetoCapabilityTranslator;
import top.focess.veto.agent.web.ReaderTestHarness;
import top.focess.veto.api.agent.AgentState;
import top.focess.veto.api.agent.tool.AgentTool;
import top.focess.veto.api.http.ApprovedHttpDestination;
import top.focess.veto.api.http.HttpDocument;
import top.focess.veto.api.llm.LlmBinding;
import top.focess.veto.api.llm.LlmOptions;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.api.llm.VetoRequest;
import top.focess.veto.api.llm.VetoResponse;
import top.focess.veto.builtin.web.WebFetchTool;
import top.focess.veto.bus.SessionActions;
import top.focess.veto.event.EventManager;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.llm.core.ToolResultPresenter;
import top.focess.veto.llm.core.UniformLLMCaller;
import top.focess.veto.memory.TurnLogService;
import top.focess.veto.memory.TurnRecordEntity;
import top.focess.veto.memory.TurnRecordRepository;
import top.focess.veto.model.AgentInstanceRepository;
import top.focess.veto.model.tier.ModelBinding;
import top.focess.veto.model.tier.ModelTier;
import top.focess.veto.model.tier.ModelTierRegistry;
import top.focess.veto.vault.TestUsers;

class WebReadAgentIntegrationTest {
    @ParameterizedTest
    @CsvSource({
        "BASIC,false,5",
        "DETAILED,false,5",
        "BASIC,true,5",
        "DETAILED,true,5",
        "BASIC,false,3",
        "DETAILED,true,3",
        "BASIC,false,4",
        "DETAILED,true,4"
    })
    void parentContextAndReplayedHistoryContainOnlyTerminalEvidence(
            @NonNull ToolResultPresentationMode presentation, boolean usePlan, int maxRounds)
            throws Exception {
        ObjectMapper mapper = new ObjectMapper();
        mapper.registerModule(new JavaTimeModule());
        SessionAgentRegistry registry =
                new SessionAgentRegistry(
                        Mockito.mock(AgentInstanceRepository.class),
                        Mockito.mock(TurnRecordRepository.class),
                        Mockito.mock(SessionActions.class));
        UUID sessionId = UUID.randomUUID();
        List<VetoRequest> childRequests = new ArrayList<>();
        List<VetoAgent> childAgents = new ArrayList<>();
        AtomicInteger childTurn = new AtomicInteger();
        UniformLLMCaller childCaller =
                (request, modelSessionId) -> {
                    childRequests.add(request);
                    var active = registry.agents(sessionId);
                    assertEquals(2, active.size());
                    assertEquals(
                            AgentState.WAITING,
                            active.stream()
                                    .filter(entry -> entry.parentAgentId() == null)
                                    .findFirst()
                                    .orElseThrow()
                                    .agent()
                                    .state());
                    var child =
                            active.stream()
                                    .filter(entry -> entry.parentAgentId() != null)
                                    .findFirst()
                                    .orElseThrow();
                    assertTrue(child.parentCallId() != null);
                    if (childAgents.isEmpty()) childAgents.add(child.agent());
                    assertFalse(child.agent().userInteractionEnabled());
                    return switch (childTurn.getAndIncrement()) {
                        case 0 -> call("fetch_page", Map.of());
                        case 1 -> call("read_sections", Map.of("ids", List.of("s1", "s2")));
                        case 2, 3 ->
                                call(
                                        "finish_read",
                                        Map.of(
                                                "outcome",
                                                maxRounds == 3 ? "partial" : "complete",
                                                "answer",
                                                maxRounds == 4 && childTurn.get() == 3 && !usePlan
                                                        ? "x".repeat(4001)
                                                        : "Timeout is 30 seconds.",
                                                "evidenceIds",
                                                maxRounds == 4 && childTurn.get() == 3 && !usePlan
                                                        ? Collections.nCopies(15, "s1")
                                                        : List.of("s1"),
                                                "limitations",
                                                maxRounds == 4 && childTurn.get() == 3 && usePlan
                                                        ? List.of(List.of("Malformed nested entry"))
                                                        : maxRounds == 4 && childTurn.get() == 3
                                                                ? Collections.nCopies(9, "Gap")
                                                                : maxRounds == 3
                                                                        ? List.of(
                                                                                "Other timeout"
                                                                                        + " behavior is"
                                                                                        + " not established"
                                                                                        + " by the"
                                                                                        + " inspected"
                                                                                        + " evidence.")
                                                                        : List.of()));
                        default -> throw new AssertionError("Reader unexpectedly restarted");
                    };
                };
        var models = mock(ModelTierRegistry.class);
        when(models.resolve(TestUsers.OWNER, ModelTier.LOW))
                .thenReturn(
                        new ModelBinding(
                                ProviderType.DEEPSEEK, "isolated-reader", "reader-key", 0, 2048));
        TurnRecordRepository turnRepository = mock(TurnRecordRepository.class);
        var reader =
                ReaderTestHarness.create(
                        mapper,
                        childCaller,
                        models,
                        new VetoCapabilityTranslator(),
                        registry,
                        new TurnLogService(
                                turnRepository, mapper, Mockito.mock(SessionActions.class)),
                        maxRounds,
                        15,
                        32000,
                        2048,
                        () -> {});
        var access = mock(ApprovedHttpDestination.class);
        when(access.fetch())
                .thenReturn(
                        new HttpDocument(
                                URI.create("https://example.com/docs"),
                                200,
                                "text/html",
                                "<main><p>Timeout is 30"
                                        + " seconds.</p><p>RAW_CHILD_PAGE_SENTINEL</p></main>",
                                false,
                                10000));

        var network = mock(NetworkEgressCapabilityImpl.class);
        when(network.openApprovedDestination("url"))
                .thenAnswer(invocation -> DestinationTestGrants.wrap(access, () -> {}));
        var context = mock(ApplicationContext.class);
        when(context.getBeansOfType(AgentTool.class))
                .thenReturn(
                        Map.of(
                                "submit_plan",
                                new top.focess.veto.builtin.planning.SubmitPlanTool()));
        ToolEngineImpl engine =
                new ToolEngineImpl(
                        mapper,
                        List.of(new WebFetchTool(reader, network)),
                        context,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.afterSingletonsInstantiated();
        List<VetoRequest> parentRequests = new ArrayList<>();
        AtomicInteger parentTurn = new AtomicInteger();
        UniformLLMCaller parentCaller =
                (request, modelSessionId) -> {
                    parentRequests.add(request);
                    if (parentTurn.getAndIncrement() > 0)
                        return new VetoResponse(null, null, "Timeout is 30 seconds.");
                    if (!usePlan)
                        return new VetoResponse(
                                null,
                                List.of(
                                        new ToolCall(
                                                "web_fetch",
                                                Map.of(
                                                        "url",
                                                        "https://example.com/docs",
                                                        "objective",
                                                        "Find timeout units."))),
                                null);
                    try {
                        return new VetoResponse(
                                null,
                                java.util.List.of(
                                        new ToolCall(
                                                "submit_plan",
                                                Map.of(
                                                        "actions",
                                                        mapper.readTree(
                                                                """
                        [{"id":"read","label":"Read","type":"tool","tool":"web_fetch","inputs":{"url":"https://example.com/docs","objective":"Find timeout units."},"outputs":{"reading":"content"}},
                         {"id":"answer","label":"Answer","type":"generate","prompt":"Answer from $reading","inputs":{"reading":"$reading"},"outputs":{"answer":"message"}},
                         {"id":"done","label":"Done","type":"STOP","result_binding":"answer"}]
                        """)))),
                                null);
                    } catch (Exception error) {
                        throw new AssertionError(error);
                    }
                };
        HitlRegistry hitl = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        AgentService service =
                service(
                        engine,
                        parentCaller,
                        mapper,
                        hitl,
                        new AgentServiceTestSupport.Dependencies().registry(registry));
        var binding =
                new LlmBinding(
                        ProviderType.DEEPSEEK,
                        "parent-model",
                        "parent-key",
                        LlmOptions.defaults(),
                        null);
        String session = sessionId.toString();
        UUID user = TestUsers.OWNER;
        service.getOrCreateAgent(
                session,
                UUID.randomUUID().toString(),
                binding,
                List.of(),
                user,
                "D:/IdeaProjects/veto",
                0,
                presentation);
        var result =
                service.submit(
                        session,
                        "MAIN_PRIVATE_CONTEXT_SENTINEL: Read the timeout documentation.",
                        binding,
                        Duration.ofSeconds(20),
                        null,
                        prompt -> {
                            VetoOption option =
                                    prompt.options().stream()
                                            .filter(value -> !value.isRefusal())
                                            .findFirst()
                                            .orElseThrow();
                            assertTrue(
                                    hitl.resolveOption(
                                            prompt.agentId(), prompt.callId(), option.name()));
                        },
                        TestUsers.OWNER);
        assertTrue(result.success(), result.message());
        assertEquals("Timeout is 30 seconds.", result.message());
        assertEquals(maxRounds == 4 ? 4 : 3, childRequests.size());
        var finalRequest = childRequests.getLast();
        assertEquals(
                maxRounds <= 4 ? 1 : 4,
                finalRequest.tools().size(),
                () ->
                        "contract="
                                + finalRequest.responseContract()
                                + ", sources="
                                + finalRequest.messages().getLast().promptSources()
                                + ", toolCounts="
                                + childRequests.stream()
                                        .map(value -> value.tools().size())
                                        .toList());
        if (maxRounds <= 4) {
            assertEquals("finish_read", finalRequest.tools().getFirst().name());
            assertTrue(
                    finalRequest
                            .messages()
                            .getLast()
                            .content()
                            .contains("final allowed model call"));
        }
        if (maxRounds == 4) {
            assertEquals(
                    List.of("finish_read"),
                    childRequests.get(2).tools().stream().map(tool -> tool.name()).toList());
            assertTrue(
                    mapper.writeValueAsString(finalRequest)
                            .contains(
                                    usePlan
                                            ? "schema violation"
                                            : "parameter 'answer' is too long"));
            if (!usePlan) {
                String correction = mapper.writeValueAsString(finalRequest);
                assertTrue(correction.contains("parameter 'evidenceIds' has too many items"));
                assertTrue(correction.contains("parameter 'limitations' has too many items"));
            }
        }
        var childHistory = childAgents.getFirst().history();
        assertFalse(
                childHistory.stream().anyMatch(turn -> turn.type() == TurnType.ASSISTANT_RESPONSE));
        var finishCall =
                childHistory.stream()
                        .filter(
                                turn ->
                                        turn.type() == TurnType.TOOL_CALL
                                                && "finish_read"
                                                        .equals(turn.payload().get("tool_name")))
                        .findFirst()
                        .orElseThrow();
        assertTrue(
                childHistory.stream()
                        .anyMatch(
                                turn ->
                                        turn.type() == TurnType.TOOL_RESPONSE
                                                && Objects.equals(
                                                        finishCall.payload().get("call_id"),
                                                        turn.payload().get("call_id"))));
        String childSystem = childRequests.getFirst().systemPrompt();
        assertTrue(childSystem.contains("## Read with a purpose"));
        assertTrue(childSystem.contains("## Task instructions"));
        assertTrue(childSystem.contains("## Your tools"));
        assertTrue(childSystem.contains("Call one tool per turn"));
        assertTrue(childSystem.contains("Finish through finish_read"));
        for (String name : List.of("fetch_page", "find_sections", "read_sections", "finish_read")) {
            assertTrue(childSystem.contains("### `" + name + "`"));
        }
        assertFalse(childSystem.contains("### `run_command`"));
        assertFalse(childSystem.contains("## Workspace"));
        assertFalse(childSystem.contains("## How to delegate"));
        assertFalse(childSystem.contains("{{TASK_INSTRUCTIONS}}"));
        assertFalse(childSystem.contains("{{TOOLS}}"));
        ArgumentCaptor<@NonNull TurnRecordEntity> captured = ArgumentCaptor.captor();
        verify(turnRepository, atLeastOnce()).save(captured.capture());
        var savedTurns = captured.getAllValues();
        assertTrue(
                savedTurns.stream()
                        .allMatch(row -> sessionId.toString().equals(row.getSessionId())));
        assertTrue(savedTurns.stream().allMatch(row -> user.equals(row.getUserId())));
        assertEquals(1, savedTurns.stream().map(TurnRecordEntity::getAgentId).distinct().count());
        assertTrue(
                savedTurns.stream()
                        .anyMatch(row -> row.getPayload().contains("RAW_CHILD_PAGE_SENTINEL")));
        assertTrue(savedTurns.stream().anyMatch(row -> row.getType().equals("AGENT_INIT")));
        assertTrue(mapper.writeValueAsString(childRequests).contains("RAW_CHILD_PAGE_SENTINEL"));
        assertFalse(
                mapper.writeValueAsString(childRequests).contains("MAIN_PRIVATE_CONTEXT_SENTINEL"));
        assertTrue(parentRequests.size() >= 2);
        String afterRead = mapper.writeValueAsString(parentRequests.get(1));
        assertTrue(afterRead.contains("Timeout is 30 seconds."));
        assertTrue(afterRead.contains("https://example.com/docs"));
        assertFalse(afterRead.contains("RAW_CHILD_PAGE_SENTINEL"));
        assertFalse(afterRead.contains("CHILD_THOUGHT_SENTINEL"));
        assertFalse(afterRead.contains("[Runtime budget]"));
        if (maxRounds == 3) {
            assertTrue(afterRead.contains("partial"));
            assertTrue(afterRead.contains("Other timeout behavior is not established"));
        }
        assertFalse(afterRead.contains("\"toolName\":\"read_sections\""));
        var agent = service.agent(session);
        if (agent == null) throw new AssertionError("Missing parent agent");
        var history = agent.history();
        assertFalse(mapper.writeValueAsString(history).contains("RAW_CHILD_PAGE_SENTINEL"));

        AgentService resumed =
                service(
                        engine,
                        parentCaller,
                        mapper,
                        new HitlRegistry(null, Mockito.mock(SessionActions.class)),
                        new AgentServiceTestSupport.Dependencies());
        String resumedSession = UUID.randomUUID().toString();
        resumed.getOrCreateAgent(
                resumedSession,
                UUID.randomUUID().toString(),
                binding,
                history,
                user,
                "D:/IdeaProjects/veto",
                0,
                presentation);
        var resumedResult =
                resumed.submit(
                        resumedSession,
                        "Repeat the documented timeout.",
                        binding,
                        Duration.ofSeconds(10),
                        TestUsers.OWNER);
        assertTrue(resumedResult.success(), resumedResult.message());
        String replayed = mapper.writeValueAsString(parentRequests.getLast());
        assertTrue(replayed.contains("Timeout is 30 seconds."));
        assertFalse(replayed.contains("RAW_CHILD_PAGE_SENTINEL"));
        assertFalse(replayed.contains("CHILD_THOUGHT_SENTINEL"));
        assertEquals(maxRounds == 4 ? 4 : 3, childRequests.size());
        assertEquals(1, registry.agents(sessionId).size());
        service.remove(session);
        resumed.remove(resumedSession);
        assertTrue(registry.agents(sessionId).isEmpty());
        verify(access).close();
    }

    @ParameterizedTest
    @ValueSource(strings = {"session", "task", "approval", "stubborn"})
    void cancellationClosesReaderAndPreservesParentWhenRequested(@NonNull String mode)
            throws Exception {
        ObjectMapper mapper = new ObjectMapper();
        SessionAgentRegistry registry =
                spy(
                        new SessionAgentRegistry(
                                Mockito.mock(AgentInstanceRepository.class),
                                Mockito.mock(TurnRecordRepository.class),
                                Mockito.mock(SessionActions.class)));
        doAnswer(
                        invocation -> {
                            assertFalse(
                                    Thread.currentThread().isInterrupted(),
                                    "Reader stop must be able to persist its lifecycle without"
                                            + " closing DB sockets");
                            return invocation.callRealMethod();
                        })
                .when(registry)
                .stop(anyString());
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch interrupted = new CountDownLatch(1);
        CountDownLatch accessClosed = new CountDownLatch(1);
        CountDownLatch approval = new CountDownLatch(1);
        CountDownLatch releaseChild = new CountDownLatch(1);
        AtomicReference<Thread> readerThread = new AtomicReference<>();
        UniformLLMCaller childCaller =
                (request, modelSessionId) -> {
                    readerThread.set(Thread.currentThread());
                    entered.countDown();
                    while (releaseChild.getCount() != 0) {
                        try {
                            releaseChild.await();
                        } catch (InterruptedException error) {
                            interrupted.countDown();
                            if (!mode.equals("stubborn")) {
                                Thread.currentThread().interrupt();
                                throw new IllegalStateException("Reader canceled", error);
                            }
                        }
                    }
                    throw new IllegalStateException("Reader released");
                };
        var models = mock(ModelTierRegistry.class);
        when(models.resolve(TestUsers.OWNER, ModelTier.LOW))
                .thenReturn(new ModelBinding(ProviderType.DEEPSEEK, "reader", "key", 0, 2048));
        TurnRecordRepository turnRepository = mock(TurnRecordRepository.class);
        var reader =
                ReaderTestHarness.create(
                        mapper,
                        childCaller,
                        models,
                        new VetoCapabilityTranslator(),
                        registry,
                        new TurnLogService(
                                turnRepository, mapper, Mockito.mock(SessionActions.class)),
                        5,
                        30,
                        32000,
                        2048,
                        () -> {});
        var access = mock(ApprovedHttpDestination.class);
        doAnswer(
                        invocation -> {
                            accessClosed.countDown();
                            return null;
                        })
                .when(access)
                .close();
        var network = mock(NetworkEgressCapabilityImpl.class);
        when(network.openApprovedDestination("url"))
                .thenAnswer(invocation -> DestinationTestGrants.wrap(access, () -> {}));
        var context = mock(ApplicationContext.class);
        when(context.getBeansOfType(AgentTool.class))
                .thenReturn(
                        Map.of(
                                "submit_plan",
                                new top.focess.veto.builtin.planning.SubmitPlanTool()));
        ToolEngineImpl engine =
                new ToolEngineImpl(
                        mapper,
                        List.of(new WebFetchTool(reader, network)),
                        context,
                        Mockito.mock(SessionPlugins.class),
                        Mockito.mock(EventManager.class),
                        new DeployerPolicyConfiguration());
        engine.afterSingletonsInstantiated();
        AtomicInteger parentCalls = new AtomicInteger();
        UniformLLMCaller parentCaller =
                (request, modelSessionId) ->
                        parentCalls.incrementAndGet() > 1
                                ? new VetoResponse(null, null, "Next task complete")
                                : call(
                                        "web_fetch",
                                        Map.of(
                                                "url",
                                                "https://example.com/docs",
                                                "objective",
                                                "Find timeout."));
        HitlRegistry hitl = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        AtomicInteger persistedCancellations = new AtomicInteger();
        TurnLogService parentLog = mock(TurnLogService.class);
        doAnswer(
                        invocation -> {
                            TurnRecord turn = invocation.getArgument(0);
                            if (turn != null && "CANCELLED".equals(turn.payload().get("outcome"))) {
                                assertFalse(
                                        Thread.currentThread().isInterrupted(),
                                        "Cancellation history must be written without a pending"
                                                + " interrupt");
                                persistedCancellations.incrementAndGet();
                            }
                            return null;
                        })
                .when(parentLog)
                .log(any(), any(), any(), anyString());
        AgentService service =
                service(
                        engine,
                        parentCaller,
                        mapper,
                        hitl,
                        new AgentServiceTestSupport.Dependencies()
                                .registry(registry)
                                .history(parentLog));
        UUID sessionId = UUID.randomUUID();
        String session = sessionId.toString();
        LlmBinding binding =
                new LlmBinding(ProviderType.DEEPSEEK, "parent", "key", LlmOptions.defaults(), null);
        service.getOrCreateAgent(
                session,
                UUID.randomUUID().toString(),
                binding,
                List.of(),
                TestUsers.OWNER,
                "D:/IdeaProjects/veto",
                0,
                ToolResultPresentationMode.BASIC);
        var parent = service.agent(session);
        if (parent == null) throw new AssertionError("Parent missing");
        parent.addVetoListener(
                prompt -> {
                    approval.countDown();
                    if (mode.equals("approval")) return;
                    VetoOption option =
                            prompt.options().stream()
                                    .filter(value -> !value.isRefusal())
                                    .findFirst()
                                    .orElseThrow();
                    assertTrue(
                            hitl.resolveOption(prompt.agentId(), prompt.callId(), option.name()));
                });
        var task = parent.submitRequest("Read the page");
        try {
            assertTrue(approval.await(5, TimeUnit.SECONDS));
            if (mode.equals("approval")) {
                assertTrue(parent.cancelTask(task, Duration.ofSeconds(3)));
                assertFalse(task.result().get().success());
                assertTrue(hitl.pendingFor(parent.id()).isEmpty());
                assertEquals(1, entered.getCount(), "Unapproved reader must never start");
                verify(network, never()).openApprovedDestination(any());
                assertTrue(
                        parent.submitRequest("Next task").await(Duration.ofSeconds(3)).success());
                return;
            }
            assertTrue(entered.await(5, TimeUnit.SECONDS));
            assertEquals(2, registry.agents(sessionId).size());
            var child =
                    registry.agents(sessionId).stream()
                            .filter(entry -> entry.parentAgentId() != null)
                            .findFirst()
                            .orElseThrow()
                            .agent();
            if (mode.equals("session")) service.remove(session);
            else {
                if (mode.equals("stubborn")) {
                    assertFalse(parent.cancelTask(task, Duration.ofMillis(100)));
                    assertTrue(interrupted.await(3, TimeUnit.SECONDS));
                    assertEquals(
                            1,
                            accessClosed.getCount(),
                            "Reader capability remains owned while child executes");
                    releaseChild.countDown();
                }
                assertTrue(parent.cancelTask(task, Duration.ofSeconds(3)));
                assertFalse(task.result().get().success());
                assertEquals(1, persistedCancellations.get());
            }
            assertTrue(interrupted.await(3, TimeUnit.SECONDS));
            assertFalse(task.result().get(3, TimeUnit.SECONDS).success());
            Thread worker = readerThread.get();
            if (worker == null) throw new AssertionError("Reader was not started");
            worker.join(3000);
            assertFalse(worker.isAlive());
            assertEquals(AgentState.TERMINATED, child.state());
            assertTrue(
                    child.history().stream()
                            .anyMatch(turn -> turn.type() == TurnType.EXECUTION_ERROR),
                    "Interrupted child must record its execution failure");
            assertThrows(
                    IllegalStateException.class, () -> child.submitRequest("Must not restart"));
            if (mode.equals("session")) {
                assertTrue(registry.agents(sessionId).isEmpty());
                assertNull(service.agent(session));
            } else {
                assertNotEquals(AgentState.TERMINATED, parent.state());
                assertTrue(
                        parent.submitRequest("Next task").await(Duration.ofSeconds(3)).success());
            }
            // Cancellation completes the submission future before the parent tool unwinds.
            assertTrue(accessClosed.await(3, TimeUnit.SECONDS), "Reader capability was not closed");
            verify(access).close();
        } finally {
            releaseChild.countDown();
            service.remove(session);
        }
    }

    private static @NonNull AgentService service(
            @NonNull ToolEngineImpl engine,
            @NonNull UniformLLMCaller caller,
            @NonNull ObjectMapper mapper,
            @NonNull HitlRegistry hitl,
            AgentServiceTestSupport.@NonNull Dependencies dependencies) {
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
        return AgentServiceTestSupport.create(
                dependencies,
                engine,
                hitl,
                IngressDefenseTestSupport.inMemory(),
                compiler,
                caller,
                mapper,
                List.of(),
                "REAL",
                50,
                "FULL_ACCESS",
                "STRICT",
                null,
                null);
    }

    private static @NonNull VetoResponse call(
            @NonNull String name, @NonNull Map<@NonNull String, Object> args) {
        return new VetoResponse("CHILD_THOUGHT_SENTINEL", List.of(new ToolCall(name, args)), null);
    }
}
