package top.focess.veto.secret.references;

import static org.junit.jupiter.api.Assertions.*;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import top.focess.veto.api.plugin.Scope;

class SecretCandidateStoreTest {
    private static final Scope.@NonNull AgentScope OWNER =
            new Scope.AgentScope(UUID.randomUUID(), "session", "agent");

    @Test
    void capturesOnlyExactSelectionsAndReusesReferencesAcrossRepeatedValues() {
        var store = new SecretCandidateStore();
        String input = "😀 password=alpha token=beta; alpha";
        var first = store.captureExact(OWNER, "source", input, "alpha");
        var ref = first.candidates().getFirst().reference();
        assertEquals(
                "😀 password=[SECRET_REF:" + ref + "] token=beta; [SECRET_REF:" + ref + "]",
                first.text());
        assertEquals(input.indexOf("alpha"), first.candidates().getFirst().start());
        var second = store.captureExact(OWNER, "source", input, "beta");
        assertFalse(second.text().contains("alpha"));
        assertFalse(second.text().contains("beta"));
        assertEquals(ref, second.candidates().getFirst().reference());
        assertThrows(
                IllegalArgumentException.class,
                () -> store.captureExact(OWNER, "source", input, "ALPHA"));
    }

    @Test
    void retainsTheEntireMultilineKeyIncludingDelimiters() {
        var store = new SecretCandidateStore();
        String key = "-----BEGIN PRIVATE KEY-----\r\nAbCdEf123+/=\r\n-----END PRIVATE KEY-----";
        var result = store.captureExact(OWNER, "file", "before\n" + key + "\nafter", key);
        assertEquals(
                key, store.reveal(OWNER, result.candidates().getFirst().reference()).orElseThrow());
        assertTrue(result.text().startsWith("before\n[SECRET_REF:"));
        assertTrue(result.text().endsWith("]\nafter"));
        var file = store.captureExact(OWNER, "file", "before\n" + key + "\nafter", key, true);
        assertEquals(4, file.text().chars().filter(character -> character == '\n').count());
    }

    @Test
    void capacityAndUtf8ByteLimitsRejectBeforeCommittingNewCandidates() {
        var store = new SecretCandidateStore(Clock.systemUTC(), Duration.ofMinutes(1), 1, 4, 4);
        assertThrows(
                IllegalStateException.class, () -> store.captureExact(OWNER, "s", "🔑x", "🔑x"));
        var first = store.captureExact(OWNER, "s", "abcd", "abcd");
        assertThrows(
                IllegalStateException.class, () -> store.captureExact(OWNER, "s", "efgh", "efgh"));
        assertEquals(
                "abcd",
                store.reveal(OWNER, first.candidates().getFirst().reference()).orElseThrow());
        assertEquals(first.text(), store.captureExact(OWNER, "s", "abcd", "abcd").text());
    }

    @Test
    void receiptsRequireLiveOwnershipAndCannotBeRebound() {
        var store = new SecretCandidateStore();
        var ref =
                store.captureExact(OWNER, "s", "secret", "secret")
                        .candidates()
                        .getFirst()
                        .reference();
        var receipt = new SecretCandidateStore.ImportReceipt("cred_example", "service", "label");
        for (var other :
                List.of(
                        new Scope.AgentScope(UUID.randomUUID(), OWNER.session(), OWNER.agent()),
                        new Scope.AgentScope(OWNER.userId(), "other", OWNER.agent()),
                        new Scope.AgentScope(OWNER.userId(), OWNER.session(), "other"))) {
            assertTrue(store.reveal(other, ref).isEmpty());
            assertTrue(store.copyTemporary(other, ref, "github").isEmpty());
            assertThrows(
                    IllegalStateException.class,
                    () -> store.recordImport(other, ref, null, previous -> receipt));
        }
        var copy = store.copyTemporary(OWNER, ref, "github").orElseThrow();
        assertEquals("secret", new String(copy));
        copy[0] = '!';
        assertEquals("secret", store.reveal(OWNER, ref).orElseThrow());
        store.recordImport(OWNER, ref, null, previous -> receipt);
        assertTrue(store.copyTemporary(OWNER, ref, "github").isEmpty());
        assertTrue(store.copyTemporary(OWNER, "cred_example", "github").isEmpty());
        store.recordImport(OWNER, ref, null, previous -> receipt);
        assertEquals("secret", store.reveal(OWNER, "cred_example").orElseThrow());
        assertEquals(
                SecretCandidateStore.State.IMPORTED,
                store.describe(OWNER, ref).orElseThrow().state());
        assertThrows(
                IllegalStateException.class,
                () ->
                        store.recordImport(
                                OWNER,
                                ref,
                                null,
                                previous ->
                                        new SecretCandidateStore.ImportReceipt(
                                                "cred_other", "service", "label")));
        store.discardAgent(OWNER);
        assertTrue(store.reveal(OWNER, ref).isEmpty());
        assertThrows(
                IllegalStateException.class,
                () -> store.recordImport(OWNER, ref, null, previous -> receipt));
    }

    @Test
    void logoutAndRetiredSessionsRejectCaptureAndNeverReviveSecrets() {
        var store = new SecretCandidateStore();
        var ref =
                store.captureExact(OWNER, "s", "secret", "secret")
                        .candidates()
                        .getFirst()
                        .reference();
        store.closeUser(OWNER.userId());
        assertTrue(store.reveal(OWNER, ref).isEmpty());
        assertThrows(
                IllegalStateException.class,
                () -> store.captureExact(OWNER, "s", "secret", "secret"));
        store.openUser(OWNER.userId());
        assertTrue(store.reveal(OWNER, ref).isEmpty());
        store.captureExact(OWNER, "s", "secret", "secret");
        store.retireSession(OWNER.userId(), OWNER.session());
        assertThrows(
                IllegalStateException.class,
                () -> store.captureExact(OWNER, "s", "secret", "secret"));
    }

    @Test
    void rulesUseCredentialContextAcrossDifferentNamesAndPreserveDigests() {
        var value = "0123abcd".repeat(8);
        for (var name :
                List.of("api_key", "SERVICE_API_KEY", "clientSecret", "access-token", "password")) {
            var store = new SecretCandidateStore();
            var source = "{\"" + name + "\": \"" + value + "\"}";
            var masked = store.maskForPublication(OWNER, "input", source, false, Set.of());
            assertTrue(masked.startsWith("{\"" + name + "\": \"[SECRET_REF:s_"));
            assertTrue(masked.endsWith("]\"}"));
            assertFalse(masked.contains(value));
            var repeat = store.maskForPublication(OWNER, "input", masked, false, Set.of());
            assertEquals(masked, repeat);
        }
        var digest = "checksum=" + value;
        assertEquals(
                digest,
                new SecretCandidateStore()
                        .maskForPublication(OWNER, "input", digest, false, Set.of()));
    }

    @Test
    void proseRequiresAnExplicitCredentialLabelAndQuotedValue() {
        for (var label :
                List.of("API key", "access_token", "Session-Token", "password", "client secret")) {
            assertEquals(Set.of("two words"), CredentialRules.find(label + " 'two words'."));
            assertEquals(Set.of("a\\\"b"), CredentialRules.find(label + " is \"a\\\"b\""));
            assertTrue(CredentialRules.find(label + " is needed to continue.").isEmpty());
            assertTrue(CredentialRules.find(label + " reset instructions 'help'").isEmpty());
        }
        var digest = "acde".repeat(16);
        assertTrue(CredentialRules.find("Public checksum '" + digest + "'").isEmpty());
        assertTrue(CredentialRules.find("The parser emits token 'identifier'.").isEmpty());
        assertTrue(CredentialRules.find("password 'unterminated\n'next line'").isEmpty());
        assertEquals(Set.of(digest), CredentialRules.find("Auth token '" + digest + "'"));
    }

    @Test
    void aValidatedVaultMarkerIsOneReferenceWhenProtectedAgain() {
        var store = new SecretCandidateStore();
        var captured = store.captureExact(OWNER, "file", "material", "material");
        var receipt = new SecretCandidateStore.ImportReceipt("cred_opaque", "service", "label");
        store.recordImport(
                OWNER, captured.candidates().getFirst().reference(), null, prior -> receipt);
        for (var source :
                List.of(
                        "token=[SECRET_REF:cred_opaque]",
                        "api_key=\"[SECRET_REF:cred_opaque]\"",
                        "password=cred_opaque")) {
            assertEquals(
                    source,
                    store.maskForPublication(OWNER, "observation", source, false, Set.of()));
        }
        assertThrows(
                IllegalStateException.class,
                () ->
                        store.maskForPublication(
                                OWNER, "file", "token=[SECRET_REF:unknown]", false, Set.of()));
        assertThrows(
                IllegalStateException.class,
                () ->
                        store.maskForPublication(
                                OWNER, "file", "token=prefix-cred_opaque", false, Set.of()));
    }

    @Test
    void quotedSecretsAndRepeatedCredentialsAreMaskedWithoutASecondImport() {
        var store = new SecretCandidateStore();
        var source = "password='two words' Authorization: Basic ZXhhbXBsZQ== / two words";
        var masked = store.maskForPublication(OWNER, "input", source, false, Set.of());
        assertFalse(masked.contains("two words"));
        assertFalse(masked.contains("ZXhhbXBsZQ=="));
        assertEquals(2, store.knownReferences(OWNER, "input", source).size());
        assertEquals(
                masked.substring(masked.indexOf('['), masked.indexOf(']') + 1),
                masked.substring(masked.lastIndexOf('[')));
    }

    @Test
    void partialModelSelectionCannotHideTheFullKeyFromTheSecondPass() {
        var store = new SecretCandidateStore();
        var body = "PartialSelection";
        var key = "-----BEGIN RSA PRIVATE KEY-----\n" + body + "\n-----END RSA PRIVATE KEY-----";
        var partial = store.captureExact(OWNER, "tool", key, body).candidates().getFirst();
        var masked =
                store.maskForPublication(OWNER, "tool", key, false, Set.of(partial.reference()));
        assertTrue(masked.matches("\\[SECRET_REF:s_[a-f0-9]{32}]"));
        var ref = masked.substring("[SECRET_REF:".length(), masked.length() - 1);
        assertEquals(key, store.reveal(OWNER, ref).orElseThrow());
        assertEquals("rule-detected", store.describe(OWNER, ref).orElseThrow().category());
    }

    @Test
    void expiryDuringInferenceAndPartialOverlapsFailClosed() {
        var clock = new MutableClock();
        var store = new SecretCandidateStore(clock, Duration.ofSeconds(1), 4, 64, 32);
        var source = "password=abcdef";
        store.captureExact(OWNER, "s", source, "word=abc");
        var refs = store.knownReferences(OWNER, "s", source);
        assertThrows(
                IllegalStateException.class,
                () -> store.maskForPublication(OWNER, "s", source, false, refs));
        clock.current = Instant.EPOCH.plusSeconds(1);
        assertThrows(
                IllegalStateException.class,
                () -> store.maskForPublication(OWNER, "s", source, false, refs));
    }

    @Test
    void expiresValuesAtTheDeadline() {
        var clock = new MutableClock();
        var store = new SecretCandidateStore(clock, Duration.ofSeconds(1), 4, 64, 32);
        var ref =
                store.captureExact(OWNER, "s", "secret", "secret")
                        .candidates()
                        .getFirst()
                        .reference();
        clock.current = Instant.EPOCH.plusSeconds(1);
        assertThrows(
                IllegalStateException.class,
                () ->
                        store.recordImport(
                                OWNER,
                                ref,
                                null,
                                previous -> {
                                    throw new AssertionError("Expired import reached vault");
                                }));
        assertTrue(store.reveal(OWNER, ref).isEmpty());
        assertEquals(
                SecretCandidateStore.State.EXPIRED,
                store.describe(OWNER, ref).orElseThrow().state());
    }

    @Test
    void explicitTemporaryChoiceSurvivesExpiryAndAgentReplacementButNotSessionEnd() {
        var clock = new MutableClock();
        var store = new SecretCandidateStore(clock, Duration.ofSeconds(1), 8, 1024, 512);
        var ref =
                store.captureExact(OWNER, "source", "synthetic", "synthetic")
                        .candidates()
                        .getFirst()
                        .reference();
        store.saveTemporary(OWNER, ref, "github");
        clock.current = Instant.EPOCH.plusSeconds(3600);
        store.discardAgent(OWNER);
        var peer = new Scope.AgentScope(OWNER.userId(), OWNER.session(), "replacement");
        assertEquals(
                "synthetic", new String(store.copyTemporary(peer, ref, "github").orElseThrow()));
        assertTrue(store.copyTemporary(peer, ref, "other").isEmpty());
        assertThrows(
                IllegalArgumentException.class,
                () ->
                        store.recordImport(
                                peer,
                                ref,
                                null,
                                previous -> {
                                    throw new AssertionError("Changed service reached vault");
                                }));
        assertTrue(
                store.copyTemporary(
                                new Scope.AgentScope(OWNER.userId(), "other", OWNER.agent()),
                                ref,
                                "github")
                        .isEmpty());
        assertTrue(
                store.copyTemporary(
                                new Scope.AgentScope(
                                        UUID.randomUUID(), OWNER.session(), OWNER.agent()),
                                ref,
                                "github")
                        .isEmpty());
        store.retireSession(OWNER.userId(), OWNER.session());
        assertTrue(store.reveal(peer, ref).isEmpty());
    }

    private static final class MutableClock extends Clock {
        private @NonNull Instant current = Instant.EPOCH;

        public @NonNull ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        public @NonNull Clock withZone(@NonNull ZoneId zone) {
            return Clock.fixed(current, zone);
        }

        public @NonNull Instant instant() {
            return current;
        }
    }
}
