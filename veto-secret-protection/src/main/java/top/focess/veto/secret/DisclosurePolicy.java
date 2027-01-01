package top.focess.veto.secret;

import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Predicate;
import java.util.regex.Pattern;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.tool.CredentialReference;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.contract.ToolCallPolicy;
import top.focess.veto.secret.references.SecretCandidateStore;

/** Classifies observable proposed use. Only the host can authorize an actual read or lease. */
final class DisclosurePolicy implements ToolCallPolicy {
    enum Intent {
        NO_KNOWN_VALUE,
        LOCAL_IMPORT,
        MODEL_READ,
        SERVICE_AUTHENTICATION,
        MISPLACED_REFERENCE,
        PLAINTEXT_DISCLOSURE
    }

    private static final System.@NonNull Logger log =
            System.getLogger("top.focess.veto.secret.DisclosurePolicy");
    private static final @NonNull Pattern REFERENCE = Pattern.compile(CredentialReference.ID);
    private final @NonNull SecretCandidateStore candidates;
    private final @NonNull Predicate<Scope.@NonNull AgentScope> importer;

    DisclosurePolicy(
            @NonNull SecretCandidateStore candidates,
            @NonNull Predicate<Scope.@NonNull AgentScope> importer) {
        this.candidates = candidates;
        this.importer = importer;
    }

    @Override
    public boolean allows(
            Scope.@NonNull AgentScope owner, @NonNull ToolCall call, Registration registration) {
        var intent = classify(owner, call, registration);
        if (intent != Intent.NO_KNOWN_VALUE)
            log.log(
                    System.Logger.Level.INFO,
                    "Proposed tool use {0} agent={1}",
                    intent.name(),
                    owner.agent());
        return switch (intent) {
            case PLAINTEXT_DISCLOSURE, MISPLACED_REFERENCE -> false;
            case LOCAL_IMPORT, MODEL_READ, SERVICE_AUTHENTICATION, NO_KNOWN_VALUE -> true;
        };
    }

    @NonNull Intent classify(
            Scope.@NonNull AgentScope owner, @NonNull ToolCall call, Registration registration) {
        if (registration != null
                && registration.implementation() == ImportCredentialTool.class
                && importer.test(owner)) return Intent.LOCAL_IMPORT;
        var user = owner.userId();
        var intent = inspect(user, call.toolName());
        if (intent != Intent.NO_KNOWN_VALUE) return intent;
        intent = inspect(user, call.callId());
        if (intent != Intent.NO_KNOWN_VALUE) return intent;
        for (var entry : call.args().entrySet()) {
            var key = entry.getKey();
            var keyRisk = inspect(user, key);
            if (keyRisk != Intent.NO_KNOWN_VALUE) return keyRisk;
            var value = entry.getValue();
            var risk = inspect(user, value);
            if (risk == Intent.NO_KNOWN_VALUE) continue;
            if (risk == Intent.PLAINTEXT_DISCLOSURE
                    || !(value instanceof String text)
                    || !text.matches(CredentialReference.PATTERN)
                    || registration == null) return risk;
            if (registration.implementation() == ReadCredentialTool.class
                    && key.equals("reference")) {
                intent = Intent.MODEL_READ;
            } else if (isServiceArgument(registration.arguments(), key)) {
                intent = Intent.SERVICE_AUTHENTICATION;
            } else return Intent.MISPLACED_REFERENCE;
        }
        return intent;
    }

    private static boolean isServiceArgument(@NonNull Class<?> schema, @NonNull String name) {
        if (!schema.isRecord()) return false;
        for (var field : schema.getRecordComponents()) {
            if (field.getName().equals(name)
                    && field.getType() == String.class
                    && field.isAnnotationPresent(CredentialReference.class)) return true;
        }
        return false;
    }

    private @NonNull Intent inspect(@NonNull UUID user, Object value) {
        if (value instanceof Map<?, ?> fields) {
            for (var entry : fields.entrySet()) {
                var risk = inspect(user, entry.getKey());
                if (risk != Intent.NO_KNOWN_VALUE) return risk;
                risk = inspect(user, entry.getValue());
                if (risk != Intent.NO_KNOWN_VALUE) return risk;
            }
        } else if (value instanceof List<?> parts) {
            for (var part : parts) {
                var risk = inspect(user, part);
                if (risk != Intent.NO_KNOWN_VALUE) return risk;
            }
        } else if (value instanceof String || value instanceof Number) {
            var text = String.valueOf(value);
            if (candidates.containsValue(user, text)) return Intent.PLAINTEXT_DISCLOSURE;
            if (REFERENCE.matcher(text).find()) return Intent.MISPLACED_REFERENCE;
        }
        return Intent.NO_KNOWN_VALUE;
    }
}
