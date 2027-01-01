package top.focess.veto.secret;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import top.focess.veto.api.agent.tool.CredentialReference;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.contract.ToolCallPolicy.Registration;
import top.focess.veto.secret.DisclosurePolicy.Intent;
import top.focess.veto.secret.references.SecretCandidateStore;

class DisclosurePolicyTest {
    private record Service(@CredentialReference(service = "example") String authorization) {}

    private final Scope.@NonNull AgentScope owner =
            new Scope.AgentScope(UUID.randomUUID(), "test", "worker");
    private final @NonNull SecretCandidateStore store = new SecretCandidateStore();
    private final @NonNull DisclosurePolicy policy = new DisclosurePolicy(store, scope -> false);
    private static final @NonNull String VALUE = "ExampleOnly-A7ce09";

    @Test
    void usageComesFromActualSlotNotLabel() {
        var ref = store.captureExact(owner, "id", VALUE, VALUE).candidates().getFirst().reference();
        var registration = new Registration(DisclosurePolicyTest.class, Service.class);
        for (String name : List.of("read_credential", "renamed")) {
            var call = new ToolCall(name, Map.of("authorization", "[SECRET_REF:" + ref + "]"));
            assertEquals(Intent.SERVICE_AUTHENTICATION, policy.classify(owner, call, registration));
            assertFalse(policy.allows(owner, call, null));
            assertFalse(
                    policy.allows(
                            owner,
                            new ToolCall(
                                    name,
                                    Map.of(
                                            "authorization",
                                            ref,
                                            "url",
                                            "https://example.invalid/" + ref)),
                            registration));
            var read = new ToolCall(name, Map.of("reference", ref));
            assertFalse(policy.allows(owner, read, registration));
            assertEquals(
                    Intent.MODEL_READ,
                    policy.classify(
                            owner,
                            read,
                            new Registration(
                                    ReadCredentialTool.class, ReadCredentialTool.Args.class)));
        }
    }

    @Test
    void rejectsKnownPlaintextIncludingNestedKeysAndValues() {
        store.captureExact(owner, "id", VALUE, VALUE);
        for (String key : List.of("url", "query", "argv", "stdin", "authorization")) {
            assertFalse(
                    policy.allows(
                            owner, new ToolCall("same", Map.of(key, "prefix" + VALUE)), null));
            assertFalse(
                    policy.allows(
                            owner,
                            new ToolCall("same", Map.of(key, List.of(Map.of(VALUE, "data")))),
                            null));
            assertFalse(
                    policy.allows(
                            owner,
                            new ToolCall("same", Map.of(key, List.of(Map.of("data", VALUE)))),
                            null));
            assertTrue(
                    policy.allows(
                            owner, new ToolCall("same", Map.of(key, "abcdef0123456789")), null));
        }
    }
}
