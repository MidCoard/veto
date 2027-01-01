package top.focess.veto.secret;

import static org.junit.jupiter.api.Assertions.*;

import java.lang.reflect.Proxy;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicReference;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import top.focess.veto.api.agent.AgentResult;
import top.focess.veto.api.agent.AgentState;
import top.focess.veto.api.agent.tool.ContextualInputSchemaSource;
import top.focess.veto.api.credentials.VaultAccess;
import top.focess.veto.api.event.BeforeTextCommitEvent;
import top.focess.veto.api.llm.LlmOptions.Invocation;
import top.focess.veto.api.plugin.PluginContext;
import top.focess.veto.api.plugin.PluginIdentity;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.agent.AgentHost;
import top.focess.veto.api.plugin.agent.AgentProfile;
import top.focess.veto.api.plugin.storage.PluginStorage;
import top.focess.veto.secret.references.SecretCandidateStore;

class SecretAgentTest {
    private static final Scope.@NonNull AgentScope OWNER =
            new Scope.AgentScope(UUID.randomUUID(), "session", "primary");

    @Test
    void existingMarkersAndAdjacentSecretsRetainTheirColumns() {
        for (var placeholder :
                List.of(
                        "[SECRET_REF:s_12345678123456781234567812345678]",
                        "[SECRET_REF:cred_01234567-89ab-cdef-0123-123456789abc]",
                        "[REDACTED]")) {
            var line = "😀 " + placeholder + " token=AbC123!";
            var text = "first\r\n" + line;
            assertEquals("1 | first\r\n2 | " + line, SecretAgent.sourceInput(text));
            assertEquals(
                    placeholder.length() + 10,
                    SourceSelection.locate(text, 2, 2, "AbC123!", "AbC123!").startColumn());
        }
        assertEquals("1 | [SECRET_REF:invalid]", SecretAgent.sourceInput("[SECRET_REF:invalid]"));
    }

    @Test
    void onlyTheExactCapturedPreviewCanBeReusedOnce() {
        var previews = new ProtectedPreviews();
        var other = new Scope.AgentScope(OWNER.userId(), "other", OWNER.agent());
        for (String call : List.of("read-one", "another")) {
            String content = "header\r\npassword=[REDACTED]\r\nend";
            String preview = "2: password=[REDACTED]\n3: end\n";
            previews.record(OWNER, call, content);
            assertFalse(previews.consume(other, call, preview));
            assertFalse(previews.consume(OWNER, "different", preview));
            assertTrue(previews.consume(OWNER, call, preview));
            assertFalse(previews.consume(OWNER, call, preview));
            for (String changed :
                    List.of(
                            preview + "new credential\n",
                            preview.replace("end", "added"),
                            preview.replace("2:", "3:"),
                            preview.strip())) {
                previews.record(OWNER, call, content);
                assertFalse(previews.consume(OWNER, call, changed));
                assertFalse(previews.consume(OWNER, call, preview));
            }
            previews.record(OWNER, call, content);
            previews.discard(OWNER);
            assertFalse(previews.consume(OWNER, call, preview));
            previews.record(OWNER, call, content);
            previews.discardUser(OWNER.userId());
            assertFalse(previews.consume(OWNER, call, preview));
        }
    }

    @Test
    void nativeLocatorOnlySeesLocations() {
        var schema =
                new ImportCredentialTool.SelectionSchema()
                        .schema(
                                new ContextualInputSchemaSource.Context(
                                        List.of(), Set.of(), Map.of()));
        var properties = schema.path("properties");
        assertEquals(4, properties.size());
        assertEquals("[\"startLine\",\"endLine\"]", schema.path("required").toString());
        assertFalse(schema.path("additionalProperties").asBoolean(true));
        for (var key : List.of("startLine", "endLine"))
            assertEquals(1, properties.path(key).path("minimum").asInt());
        for (var key : List.of("startText", "endText"))
            assertEquals(1, properties.path(key).path("minLength").asInt());
    }

    @Test
    void flatSelectorAcceptsLocationOnlyAndPreservesExplicitVisibility() {
        var schema = new ImportCredentialTool.SelectionSchema().schema();
        var properties = schema.path("properties");
        assertFalse(schema.path("additionalProperties").asBoolean(true));
        assertEquals("[\"startLine\",\"endLine\"]", schema.path("required").toString());
        assertEquals(7, properties.size());
        assertEquals("integer", properties.path("startLine").path("type").asText());
        assertEquals("integer", properties.path("endLine").path("type").asText());
        assertEquals("string", properties.path("startText").path("type").asText());
        assertEquals("string", properties.path("endText").path("type").asText());
        assertEquals("PRIVATE", properties.path("visibility").path("enum").path(0).asText());
        assertEquals("PUBLIC", properties.path("visibility").path("enum").path(1).asText());
        assertTrue(properties.has("service") && properties.has("label"));
    }

    @Test
    void onlyEmptyAssistantContentCompletesTheWorkflow() {
        assertTrue(SecretAgent.completed(""));
        assertTrue(SecretAgent.completed(" \n "));
        assertFalse(SecretAgent.completed("DONE"));
        assertFalse(SecretAgent.completed("{\"tool_calls\":[]}"));
        assertFalse(SecretAgent.completed("No credentials"));
    }

    @Test
    void explicitLocalArtifactPreservesTheSecretAgentContract() {
        var original = SecretAgent.profile(true);
        var configured =
                SecretAgent.profile(true, "D:/models/qwen-base.gguf", Invocation.LOCAL_NATIVE);
        var binding = configured.model();
        if (binding == null) throw new AssertionError("Missing local model binding");
        assertEquals("D:/models/qwen-base.gguf", binding.baseUrl());
        assertTrue(binding.options().localNative());
        assertEquals(2048, binding.options().maxTokensOrDefault());
        assertEquals(original.tools(), configured.tools());
        assertEquals(original.prompt(), configured.prompt());
        assertNull(configured.tier());
    }

    @Test
    void missedPrivateKeyBecomesAnOwnedTemporaryReferenceAfterSettlement() throws Exception {
        var fixture = new Fixture(false);
        fixture.skipImport = true;
        var key = "-----BEGIN PRIVATE KEY-----\r\nSynthetic123+/=\r\n-----END PRIVATE KEY-----";
        var event = fixture.event(key);
        fixture.agent.protect(event);
        assertTrue(event.text().matches("\\[SECRET_REF:s_[a-f0-9]{32}]"));
        var ref = event.text().substring("[SECRET_REF:".length(), event.text().length() - 1);
        assertEquals(key, fixture.store.reveal(OWNER, ref).orElseThrow());
        var other = new Scope.AgentScope(OWNER.userId(), OWNER.session(), "other");
        assertTrue(fixture.store.reveal(other, ref).isEmpty());
        assertThrows(SecurityException.class, () -> fixture.agent.read(fixture.writer(), ref));
        var repeat = fixture.event("before " + key + " after");
        fixture.agent.protect(repeat);
        assertEquals("before " + event.text() + " after", repeat.text());
        assertTrue(fixture.saved.isEmpty());
        assertEquals(2, fixture.opened);
    }

    @Test
    void modelAndRulesProtectDifferentSecretsWithoutChangingPublicText() throws Exception {
        var fixture = new Fixture(false);
        var digest = "sha256=" + "abcd".repeat(16);
        var event =
                fixture.event("password=AbC123! " + digest + " Authorization: Bearer Zx3-24_XY");
        fixture.agent.protect(event);
        assertEquals(List.of("AbC123!"), fixture.saved);
        var prefix = "password=[SECRET_REF:cred_test] " + digest + " Authorization: Bearer ";
        assertTrue(event.text().startsWith(prefix + "[SECRET_REF:s_"));
        var ref =
                event.text()
                        .substring(
                                prefix.length() + "[SECRET_REF:".length(),
                                event.text().length() - 1);
        assertEquals("Zx3-24_XY", fixture.store.reveal(OWNER, ref).orElseThrow());
    }

    @Test
    void quotedCredentialsMissedTogetherStayPrivateAfterAnEmptyStop() throws Exception {
        var fixture = new Fixture(false);
        fixture.skipImport = true;
        var first = "0abc".repeat(16);
        var second = "def9".repeat(16);
        var source =
                "Use the password '" + first + "'; keep the backup token '" + second + "' safe.";
        var event = fixture.event(source);
        fixture.agent.protect(event);
        assertTrue(fixture.saved.isEmpty());
        var refs = fixture.store.knownReferences(OWNER, "input", source);
        assertEquals(2, refs.size());
        String expected = source;
        for (var ref : refs) {
            assertTrue(ref.startsWith("s_"));
            var value = fixture.store.reveal(OWNER, ref).orElseThrow();
            assertTrue(value.equals(first) || value.equals(second));
            expected = expected.replace(value, "[SECRET_REF:" + ref + "]");
            assertThrows(SecurityException.class, () -> fixture.agent.read(fixture.writer(), ref));
        }
        assertEquals(expected, event.text());
        assertFalse(event.text().contains(first));
        assertFalse(event.text().contains(second));
    }

    @Test
    void quotedModelImportAndRuleMissKeepDistinctReferences() throws Exception {
        var fixture = new Fixture(false);
        var event = fixture.event("Password 'AbC123!' and recovery token is \"extra value\".");
        fixture.agent.protect(event);
        assertEquals(List.of("AbC123!"), fixture.saved);
        assertTrue(
                event.text()
                        .matches(
                                "Password '\\[SECRET_REF:cred_test]' and recovery token is"
                                        + " \"\\[SECRET_REF:s_[a-f0-9]{32}]\"\\."));
    }

    @Test
    void toolAndFileMissesStayPrivateAndFileLineNumbersSurvive() throws Exception {
        var fixture = new Fixture(false);
        fixture.skipImport = true;
        var key =
                "-----BEGIN OPENSSH PRIVATE KEY-----\nSynthetic\n-----END OPENSSH PRIVATE KEY-----";
        var observation =
                new BeforeTextCommitEvent(
                        OWNER, BeforeTextCommitEvent.Phase.OBSERVATION, "call", "PUBLIC " + key);
        fixture.agent.protect(observation);
        assertTrue(observation.text().startsWith("PUBLIC [SECRET_REF:s_"));
        var file =
                new BeforeTextCommitEvent(
                        OWNER,
                        BeforeTextCommitEvent.Phase.FILE_CAPTURE,
                        "path",
                        "PUBLIC " + key + "\nend");
        fixture.agent.protect(file);
        assertEquals(observation.text() + "\n\n\nend", file.text());
        assertTrue(fixture.saved.isEmpty());
    }

    @Test
    void benignControlsAndUnsettledRequestsCannotBecomeRuleSuccesses() throws Exception {
        var fixture = new Fixture(false);
        fixture.skipImport = true;
        var text =
                "-----BEGIN CERTIFICATE-----\naabbcc\n-----END CERTIFICATE----- sha256="
                        + "a".repeat(64);
        var benign = fixture.event(text);
        fixture.agent.protect(benign);
        assertEquals(text, benign.text());
        fixture.settled = false;
        var failed = fixture.event("api_key=synthetic-credential");
        var listener = new SecretProtectionListener(fixture.store, fixture.agent);
        assertThrows(IllegalStateException.class, () -> listener.onTextCommit(failed));
        assertTrue(failed.isCancelled());
        assertTrue(fixture.store.knownReferences(OWNER, "input", failed.text()).isEmpty());
    }

    @Test
    void sameLineRepetitionsImportOnceAndShareOneReference() throws Exception {
        var fixture = new Fixture(false);
        var input = fixture.event("first AbC123! again AbC123!\r\nlast AbC123!");
        fixture.agent.protect(input);
        assertEquals(List.of("AbC123!"), fixture.saved);
        assertEquals(
                "first [SECRET_REF:cred_test] again [SECRET_REF:cred_test]\r\n"
                        + "last [SECRET_REF:cred_test]",
                input.text());
    }

    @Test
    void opaqueValuesRemainTemporaryRegardlessOfColumnName() throws Exception {
        for (var header : List.of("User", "External account", "Alias")) {
            var fixture = new Fixture(false);
            fixture.skipImport = true;
            var value = "acct_NvLRP48p5sHQcadWZ17oTG6t19CB";
            var text = "| " + header + " |\n| " + value + " |\n| plain_user |";
            var input = fixture.event(text);
            fixture.agent.protect(input);
            var references = fixture.store.knownReferences(OWNER, "input", text);
            assertEquals(1, references.size());
            var ref = references.iterator().next();
            assertTrue(ref.startsWith("s_"));
            assertEquals(text.replace(value, "[SECRET_REF:" + ref + "]"), input.text());
            assertEquals(value, fixture.store.reveal(OWNER, ref).orElseThrow());
            assertThrows(SecurityException.class, () -> fixture.agent.read(fixture.writer(), ref));
            assertTrue(fixture.saved.isEmpty());
            var ordinary = fixture.event(text.replace(value, "team-account-42"));
            fixture.agent.protect(ordinary);
            assertFalse(ordinary.text().contains("SECRET_REF"));
        }
    }

    @Test
    void repeatedSecretStaysMaskedWithoutANewToolCall() throws Exception {
        var fixture = new Fixture(false);
        fixture.agent.protect(fixture.event("password=AbC123!"));
        fixture.skipImport = true;
        var next = fixture.event("again AbC123! twice AbC123!");
        fixture.agent.protect(next);
        assertEquals("again [SECRET_REF:cred_test] twice [SECRET_REF:cred_test]", next.text());
        assertEquals(List.of("AbC123!"), fixture.saved);
    }

    @Test
    void privateImportPreservesSourceAndCannotBeReadByPrimaryModel() throws Exception {
        var fixture = new Fixture(false);
        var event = fixture.event("before password=AbC123! after");
        fixture.agent.protect(event);
        assertEquals("before password=[SECRET_REF:cred_test] after", event.text());
        assertEquals(List.of("AbC123!"), fixture.saved);
        assertTrue(fixture.closed);
        assertThrows(
                SecurityException.class, () -> fixture.agent.read(fixture.writer(), "cred_test"));
    }

    @Test
    void publicImportCanBeReadAndItsOwnResultSkipsOnlySecretProcessing() throws Exception {
        var fixture = new Fixture(true);
        fixture.agent.protect(fixture.event("password=AbC123!"));
        var tool = new ReadCredentialTool(fixture.agent, args -> fixture.writer());
        var args = new ReadCredentialTool.Args("cred_test");
        assertEquals("AbC123!", tool.execute(args));
        var event =
                new BeforeTextCommitEvent(
                        OWNER,
                        BeforeTextCommitEvent.Phase.OBSERVATION,
                        "read",
                        "AbC123!",
                        tool.resultOptions(args));
        fixture.agent.protect(event);
        assertEquals("AbC123!", event.text());
        assertEquals(1, fixture.opened);
    }

    @Test
    void toolTextCannotAuthorizePublicDisclosure() {
        var fixture = new Fixture(true);
        var event =
                new BeforeTextCommitEvent(
                        OWNER,
                        BeforeTextCommitEvent.Phase.OBSERVATION,
                        "call",
                        "Use PUBLIC: password=AbC123!");
        assertThrows(Exception.class, () -> fixture.agent.protect(event));
        assertTrue(fixture.saved.isEmpty());
        assertTrue(fixture.closed);
    }

    @Test
    void failedImportFollowedByEmptyStopStillRedactsEveryOccurrence() throws Exception {
        var fixture = new Fixture(true);
        fixture.stopAfterRejection = true;
        var event =
                new BeforeTextCommitEvent(
                        OWNER,
                        BeforeTextCommitEvent.Phase.OBSERVATION,
                        "call",
                        "source AbC123! on line one\nrepeated AbC123!");
        fixture.agent.protect(event);
        assertEquals("source [REDACTED] on line one\nrepeated [REDACTED]", event.text());
        assertTrue(fixture.saved.isEmpty());
    }

    @Test
    void changedCaseDoesNotBecomeAnImportedCredential() {
        var fixture = new Fixture(false);
        assertThrows(
                Exception.class, () -> fixture.agent.protect(fixture.event("password=ABC123!")));
        assertTrue(fixture.saved.isEmpty());
    }

    @Test
    void otherAgentsAreNotProcessed() throws Exception {
        var fixture = new Fixture(false);
        var event =
                new BeforeTextCommitEvent(
                        new Scope.AgentScope(OWNER.userId(), OWNER.session(), "other"),
                        BeforeTextCommitEvent.Phase.INPUT,
                        "input",
                        "password=AbC123!");
        fixture.agent.protect(event);
        assertEquals(0, fixture.opened);
        assertEquals("password=AbC123!", event.text());
    }

    @Test
    void interruptionClosesChildAndPreservesInterruptAndCleanupFailure() {
        var fixture = new Fixture(false);
        fixture.interruptOnSubmit = true;
        fixture.failCleanup = true;
        try {
            var failure =
                    assertThrows(
                            InterruptedException.class,
                            () -> fixture.agent.protect(fixture.event("password=AbC123!")));
            assertTrue(fixture.closed);
            assertTrue(Thread.currentThread().isInterrupted());
            assertEquals(1, failure.getSuppressed().length);
            assertTrue(fixture.saved.isEmpty());
        } finally {
            assertTrue(Thread.interrupted());
        }
    }

    @Test
    void repeatedImportReusesStoredCredential() throws Exception {
        var fixture = new Fixture(false);
        fixture.agent.protect(fixture.event("password=AbC123!"));
        fixture.agent.protect(fixture.event("password=AbC123!"));
        assertEquals(List.of("AbC123!"), fixture.saved);
    }

    @Test
    void onlyTheOwnerChoiceDeterminesRetention() throws Exception {
        for (var choice :
                List.of(
                        VaultAccess.ImportDecision.TEMPORARY,
                        VaultAccess.ImportDecision.PERMANENT,
                        VaultAccess.ImportDecision.DECLINE)) {
            var fixture = new Fixture(false);
            fixture.choice = choice;
            var event =
                    new BeforeTextCommitEvent(
                            OWNER,
                            BeforeTextCommitEvent.Phase.INPUT,
                            "input",
                            "password=AbC123! password=AbC123!");
            fixture.agent().protect(event);
            assertFalse(event.text().contains("AbC123!"));
            assertEquals(
                    choice == VaultAccess.ImportDecision.PERMANENT ? 1 : 0, fixture.saved.size());
            switch (choice) {
                case PERMANENT -> assertTrue(event.text().contains("[SECRET_REF:cred_test]"));
                case TEMPORARY -> assertTrue(event.text().contains("[SECRET_REF:s_"));
                case DECLINE ->
                        assertEquals("password=[REDACTED] password=[REDACTED]", event.text());
            }
        }
    }

    private static final class Fixture {
        boolean stopAfterRejection;
        VaultAccess.@NonNull ImportDecision choice = VaultAccess.ImportDecision.PERMANENT;
        final @NonNull SecretCandidateStore store = new SecretCandidateStore();
        final @NonNull SecretAgent agent;
        final @NonNull List<String> saved = new ArrayList<>();
        Scope.@NonNull AgentScope caller = OWNER;
        int opened;
        boolean closed;
        boolean skipImport;
        boolean settled = true;
        boolean interruptOnSubmit;
        boolean failCleanup;

        Fixture(boolean readable) {
            var grant =
                    new PluginStorage.Grant<>(
                            "test", new Scope.SessionScope(OWNER.userId(), OWNER.session()));
            var storage =
                    (PluginStorage)
                            Proxy.newProxyInstance(
                                    PluginStorage.class.getClassLoader(),
                                    new Class<?>[] {PluginStorage.class},
                                    (proxy, method, args) -> {
                                        if (method.getName().equals("currentSession")) return grant;
                                        throw new UnsupportedOperationException(method.getName());
                                    });
            var delegate = new AtomicReference<AgentHost>();
            AgentHost host =
                    supplied -> {
                        var selected = delegate.get();
                        if (selected == null)
                            throw new IllegalStateException("Fixture is not initialized");
                        return selected.session(supplied);
                    };
            var context =
                    new PluginContext(
                            new PluginIdentity(SecretAgent.PROCESSOR, "1.0.100"),
                            () -> {},
                            () -> PluginState.ACTIVE,
                            Map.of(AgentHost.class, host, PluginStorage.class, storage),
                            Map.of());
            agent =
                    new SecretAgent(
                            context,
                            store,
                            SecretAgent.DEFAULT_MODEL_PATH,
                            Invocation.LOCAL_NATIVE);
            delegate.set(host(readable));
        }

        private @NonNull AgentHost host(boolean readable) {
            return supplied ->
                    new AgentHost.Session() {
                        public @NonNull String id() {
                            return OWNER.session();
                        }

                        public @NonNull String primaryAgentId() {
                            return OWNER.agent();
                        }

                        public AgentHost.@NonNull Child open(
                                @NonNull String id,
                                @NonNull String parent,
                                @NonNull AgentProfile profile) {
                            opened++;
                            var binding = profile.model();
                            if (binding == null)
                                throw new AssertionError("Expected explicit model binding");
                            assertEquals("./models/veto-secret-agent.gguf", binding.baseUrl());
                            assertEquals(1, profile.tools().size());
                            return new AgentHost.Child() {
                                public @NonNull String id() {
                                    return id;
                                }

                                public @NonNull AgentState state() {
                                    return AgentState.IDLE;
                                }

                                public AgentHost.@NonNull Request submit(@NonNull String text) {
                                    caller =
                                            new Scope.AgentScope(
                                                    OWNER.userId(), OWNER.session(), id);
                                    var result = new CompletableFuture<AgentResult>();
                                    try {
                                        if (skipImport) {
                                            result.complete(AgentResult.success("", Map.of()));
                                        } else if (interruptOnSubmit) {
                                            Thread.currentThread().interrupt();
                                        } else {
                                            var childInput =
                                                    new BeforeTextCommitEvent(
                                                            caller,
                                                            BeforeTextCommitEvent.Phase.INPUT,
                                                            "child",
                                                            text);
                                            Fixture.this.agent().protect(childInput);
                                            assertEquals(text, childInput.text());
                                            var tool =
                                                    new ImportCredentialTool(
                                                            Fixture.this.agent(), args -> writer());
                                            tool.execute(
                                                    new ImportCredentialTool.Args(
                                                            1,
                                                            1,
                                                            "AbC123!",
                                                            "AbC123!",
                                                            readable
                                                                    ? ImportCredentialTool
                                                                            .Visibility.PUBLIC
                                                                    : ImportCredentialTool
                                                                            .Visibility.PRIVATE,
                                                            "github",
                                                            "test credential"));
                                            result.complete(AgentResult.success("", Map.of()));
                                        }
                                    } catch (Exception error) {
                                        if (stopAfterRejection
                                                && error instanceof SecurityException)
                                            result.complete(AgentResult.success("", Map.of()));
                                        else result.completeExceptionally(error);
                                    } finally {
                                        caller = OWNER;
                                    }
                                    return new AgentHost.Request() {
                                        public @NonNull String id() {
                                            return "request";
                                        }

                                        public @NonNull CompletableFuture<AgentResult> result() {
                                            return result.copy();
                                        }

                                        public @NonNull CompletableFuture<Boolean> settled() {
                                            return CompletableFuture.completedFuture(settled);
                                        }

                                        public boolean cancel(@NonNull Duration timeout) {
                                            return true;
                                        }
                                    };
                                }

                                public void close() {
                                    closed = true;
                                }

                                public boolean awaitTermination(@NonNull Duration timeout) {
                                    return closed && !failCleanup;
                                }
                            };
                        }
                    };
        }

        @NonNull BeforeTextCommitEvent event(@NonNull String text) {
            return new BeforeTextCommitEvent(
                    OWNER, BeforeTextCommitEvent.Phase.INPUT, "input", text);
        }

        private @NonNull SecretAgent agent() {
            return agent;
        }

        VaultAccess.@NonNull Handle writer() {
            var identity = caller;
            return new VaultAccess.Handle() {
                @Override
                public VaultAccess.@NonNull ImportDecision importDecision() {
                    return choice;
                }

                public Scope.@NonNull AgentScope scope() {
                    return identity;
                }

                public boolean isUnlocked() {
                    return true;
                }

                public @NonNull String createSecureNote(
                        @NonNull String title,
                        @NonNull Map<@NonNull String, @NonNull String> attributes,
                        @NonNull String body) {
                    saved.add(body);
                    return "cred_test";
                }
            };
        }
    }
}
