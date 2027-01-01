package top.focess.veto.secret;

import java.time.Duration;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.tool.CredentialReference;
import top.focess.veto.api.agent.tool.ToolPreparation;
import top.focess.veto.api.credentials.VaultAccess;
import top.focess.veto.api.event.BeforeTextCommitEvent;
import top.focess.veto.api.llm.LlmBinding;
import top.focess.veto.api.llm.LlmOptions;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.plugin.PluginContext;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.agent.AgentHost;
import top.focess.veto.api.plugin.agent.AgentProfile;
import top.focess.veto.api.plugin.contract.AgentConfiguration;
import top.focess.veto.api.plugin.contract.JsonValue;
import top.focess.veto.api.plugin.storage.PluginStorage;
import top.focess.veto.secret.references.SecretCandidateStore;

/**
 * Runs secret imports through an ordinary plugin-owned Agent before primary-context publication.
 */
public final class SecretAgent {
    static final @NonNull String PROCESSOR = "top.focess.secret-protection";
    static final @NonNull String DEFAULT_MODEL_PATH = "./models/veto-secret-agent.gguf";
    private final @NonNull String modelPath;
    private final LlmOptions.@NonNull Invocation invocation;
    private final @NonNull PluginContext context;
    private final @NonNull SecretCandidateStore candidates;
    private final @NonNull Map<String, Pending> pending = new ConcurrentHashMap<>();
    private final @NonNull ProtectedPreviews previews = new ProtectedPreviews();
    private final @NonNull Map<String, Access> access = new ConcurrentHashMap<>();

    private static final class Pending {
        final Scope.@NonNull AgentScope owner;
        final @NonNull String source;
        final @NonNull String original;
        final @NonNull Set<@NonNull String> requiredReferences = new HashSet<>();
        final @NonNull Set<@NonNull String> declined = new HashSet<>();
        final @NonNull Set<@NonNull String> unresolved = ConcurrentHashMap.newKeySet();

        @NonNull Set<@NonNull String> redactions() {
            var values = new HashSet<@NonNull String>(unresolved);
            values.addAll(declined);
            return values;
        }

        final boolean userInput;
        final boolean preserveLines;

        Pending(
                Scope.@NonNull AgentScope owner,
                @NonNull String source,
                @NonNull String original,
                boolean userInput,
                boolean preserveLines) {
            this.owner = owner;
            this.source = source;
            this.original = original;
            this.userInput = userInput;
            this.preserveLines = preserveLines;
        }
    }

    private record Access(
            Scope.@NonNull AgentScope owner,
            @NonNull String candidate,
            @NonNull String credential,
            boolean modelReadable,
            boolean serviceSpecified) {}

    SecretAgent(
            @NonNull PluginContext context,
            @NonNull SecretCandidateStore candidates,
            @NonNull String modelPath,
            LlmOptions.@NonNull Invocation invocation) {
        this.invocation = invocation;
        this.context = context;
        this.candidates = candidates;
        this.modelPath = modelPath;
    }

    boolean ownsImport(Scope.@NonNull AgentScope caller) {
        var work = pending.get(caller.agent());
        return work != null
                && work.owner.userId().equals(caller.userId())
                && work.owner.session().equals(caller.session());
    }

    static boolean completed(@NonNull String message) {
        return message.isBlank();
    }

    void protect(@NonNull BeforeTextCommitEvent event) throws Exception {
        if (event.options().bypassedProcessors().contains(PROCESSOR)) {
            event.setText(event.text());
            return;
        }
        // The child identity is registered before admission can emit its input event.
        if (pending.containsKey(event.scope().agent())) {
            event.setText(event.text());
            return;
        }
        var storage = context.service(PluginStorage.class).orElseThrow();
        var host = context.service(AgentHost.class).orElseThrow();
        var session = host.session(storage.currentSession());
        if (!session.primaryAgentId().equals(event.scope().agent())) {
            event.setText(event.text());
            return;
        }
        if (event.phase() == BeforeTextCommitEvent.Phase.OBSERVATION
                && previews.consume(event.scope(), event.sourceId(), event.text())) {
            event.setText(event.text());
            return;
        }
        if (event.text().isBlank()) return;
        if (event.text().length() > 16384)
            throw new IllegalArgumentException("Secret Agent input exceeds its context allowance");
        var childId = UUID.randomUUID().toString();
        var work =
                new Pending(
                        event.scope(),
                        event.sourceId(),
                        event.text(),
                        event.phase() == BeforeTextCommitEvent.Phase.INPUT,
                        event.phase() == BeforeTextCommitEvent.Phase.FILE_CAPTURE);
        work.requiredReferences.addAll(
                candidates.knownReferences(work.owner, work.source, work.original));
        synchronized (pending) {
            if (pending.size() >= 16)
                throw new IllegalStateException("Secret Agent capacity exceeded");
            pending.put(childId, work);
        }
        AgentHost.Child child = null;
        Throwable primaryFailure = null;
        try {
            child =
                    session.open(
                            childId,
                            event.scope().agent(),
                            profile(work.userInput, modelPath, invocation));
            var request = child.submit(sourceInput(work.original));
            var result = request.result().get(120, TimeUnit.SECONDS);
            if (!result.success() || !completed(result.message()))
                throw new IllegalStateException(
                        "Secret Agent did not complete its import contract");
            if (!Boolean.TRUE.equals(request.settled().get(10, TimeUnit.SECONDS)))
                throw new IllegalStateException("Secret Agent did not settle");
            event.setText(
                    candidates.maskForPublication(
                            work.owner,
                            work.source,
                            work.original,
                            work.preserveLines,
                            work.requiredReferences,
                            work.redactions()));
            if (work.preserveLines) previews.record(work.owner, work.source, event.text());
        } catch (Throwable failure) {
            primaryFailure = failure;
            throw failure;
        } finally {
            boolean interrupted =
                    Thread.interrupted() || primaryFailure instanceof InterruptedException;
            try {
                if (child != null) {
                    child.close();
                    if (!child.awaitTermination(Duration.ofSeconds(10)))
                        throw new IllegalStateException("Secret Agent cleanup has not completed");
                }
            } catch (Throwable cleanupFailure) {
                if (cleanupFailure instanceof InterruptedException) interrupted = true;
                if (primaryFailure != null) primaryFailure.addSuppressed(cleanupFailure);
                else throw cleanupFailure;
            } finally {
                pending.remove(childId);
                if (interrupted) Thread.currentThread().interrupt();
            }
        }
    }

    ToolPreparation.@NonNull CredentialImport prepareImport(
            PluginHost.@NonNull Invocation caller, ImportCredentialTool.@NonNull Args args) {
        var work = pending.get(caller.agentId());
        if (work == null
                || !work.owner.userId().equals(caller.userId())
                || !work.owner.session().equals(caller.sessionId()))
            throw new SecurityException("Credential imports require the active Secret Agent");
        var selection =
                SourceSelection.locate(
                        work.original,
                        args.startLine(),
                        args.endLine(),
                        args.startText(),
                        args.endText());
        if (selection.value().matches(CredentialReference.PATTERN)
                || selection.value().equals("[REDACTED]"))
            throw new IllegalArgumentException("A protected marker cannot be imported");
        // A later tool error can still be followed by a valid empty model stop.
        work.unresolved.add(selection.value());
        return new ToolPreparation.CredentialImport(
                args.startLine(),
                args.endLine(),
                selection.startColumn(),
                selection.endColumn(),
                args.visibility() == ImportCredentialTool.Visibility.PUBLIC);
    }

    synchronized @NonNull String importValue(
            VaultAccess.@NonNull Handle vault, ImportCredentialTool.@NonNull Args selection) {
        var caller = vault.scope();
        var work = pending.get(caller.agent());
        if (work == null
                || !work.owner.userId().equals(caller.userId())
                || !work.owner.session().equals(caller.session()))
            throw new SecurityException("Credential imports require the active Secret Agent");
        boolean modelReadable = selection.visibility() == ImportCredentialTool.Visibility.PUBLIC;
        var decision = vault.importDecision();
        var value =
                SourceSelection.resolve(
                        work.original,
                        selection.startLine(),
                        selection.endLine(),
                        selection.startText(),
                        selection.endText());
        work.unresolved.add(value);
        if (decision == VaultAccess.ImportDecision.DECLINE) {
            work.declined.add(value);
            return "Declined";
        }
        if (work.declined.contains(value)) throw new SecurityException("Import already declined");
        if (modelReadable && !work.userInput)
            throw new SecurityException("Tool content cannot authorize credential disclosure");
        if (decision == VaultAccess.ImportDecision.PERMANENT && !vault.isUnlocked())
            throw new SecurityException("Vault is locked");
        String service = selection.service() == null ? "local" : selection.service();
        String label = selection.label() == null ? "Imported credential" : selection.label();
        if (service.isBlank()
                || service.length() > 80
                || label.isBlank()
                || label.length() > 80
                || label.contains(value)
                || service.contains(value))
            throw new IllegalArgumentException("Invalid credential metadata");
        var captured =
                candidates.captureExact(
                        work.owner, work.source, work.original, value, work.preserveLines);
        var descriptor =
                captured.candidates().stream()
                        .filter(
                                item ->
                                        candidates
                                                .reveal(work.owner, item.reference())
                                                .filter(value::equals)
                                                .isPresent())
                        .findFirst()
                        .orElseThrow();
        var ref = descriptor.reference();
        if (decision == VaultAccess.ImportDecision.TEMPORARY) {
            candidates.saveTemporary(work.owner, ref, selection.service());
            work.requiredReferences.add(ref);
            work.unresolved.remove(value);
            return ref;
        }
        if (access.size() >= 1024 && !access.containsKey(ref))
            throw new IllegalStateException("Credential access capacity exceeded");
        var existing = access.get(ref);
        if (existing != null
                && (existing.modelReadable() != modelReadable
                        || existing.serviceSpecified() != (selection.service() != null)))
            throw new IllegalArgumentException(
                    "Credential visibility or service binding cannot be changed by re-import");
        var receipt =
                candidates.recordImport(
                        work.owner,
                        ref,
                        selection.service(),
                        previous -> {
                            if (previous.isPresent()) {
                                var prior = previous.orElseThrow();
                                if (existing == null
                                        || !existing.credential().equals(prior.credentialRef())
                                        || !service.equals(prior.service())
                                        || !label.equals(prior.label()))
                                    throw new IllegalStateException("Credential receipt changed");
                                return prior;
                            }
                            Map<@NonNull String, @NonNull String> attributes =
                                    new LinkedHashMap<>();
                            attributes.put("veto.import.id", ref);
                            attributes.put("veto.import.service", service);
                            attributes.put("veto.import.label", label);
                            attributes.put(
                                    "veto.import.visibility", modelReadable ? "public" : "private");
                            if (selection.service() == null) {
                                attributes.put("veto.import.retention", "permanent");
                            }
                            var created =
                                    vault.createSecureNote("veto.import." + ref, attributes, value);
                            return new SecretCandidateStore.ImportReceipt(created, service, label);
                        });
        var credential = receipt.credentialRef();
        access.put(
                ref,
                new Access(
                        work.owner, ref, credential, modelReadable, selection.service() != null));
        work.requiredReferences.add(ref);
        work.unresolved.remove(value);
        return credential;
    }

    @NonNull String read(VaultAccess.@NonNull Handle vault, @NonNull String reference) {
        var scope = vault.scope();
        var allowed =
                access.values().stream()
                        .filter(
                                item ->
                                        item.credential().equals(reference)
                                                && item.owner().equals(scope))
                        .findFirst()
                        .orElse(null);
        if (allowed == null
                || !allowed.owner().equals(scope)
                || !allowed.modelReadable()
                || !vault.isUnlocked())
            throw new SecurityException("Credential is not model-readable");
        return candidates
                .reveal(scope, allowed.candidate())
                .orElseThrow(() -> new IllegalStateException("Credential reference expired"));
    }

    void discard(Scope.@NonNull AgentScope scope) {
        previews.discard(scope);
        access.entrySet().removeIf(entry -> entry.getValue().owner().equals(scope));
    }

    void discardUser(@NonNull UUID userId) {
        previews.discardUser(userId);
        access.entrySet().removeIf(entry -> entry.getValue().owner().userId().equals(userId));
    }

    void discardSession(Scope.@NonNull SessionScope scope) {
        access.entrySet()
                .removeIf(
                        entry ->
                                entry.getValue().owner().userId().equals(scope.userId())
                                        && entry.getValue()
                                                .owner()
                                                .session()
                                                .equals(scope.session()));
    }

    AgentConfiguration.Intent configure(AgentConfiguration.@NonNull Context configuration) {
        var work = pending.get(configuration.agentId());
        return work == null
                ? null
                : new AgentConfiguration.Intent(
                        profile(work.userInput, modelPath, invocation), null);
    }

    /** Only lossless line numbering belongs in the untrusted user message. */
    public static @NonNull String sourceInput(@NonNull String source) {
        return SourceSelection.numbered(source);
    }

    /** Shared runtime and offline-export contract; source origin is supplied by the host. */
    public static @NonNull AgentProfile profile(boolean userInput) {
        return profile(userInput, DEFAULT_MODEL_PATH, LlmOptions.Invocation.LOCAL_NATIVE);
    }

    /** Uses the operator-selected local artifact without changing the import contract. */
    static @NonNull AgentProfile profile(
            boolean userInput,
            @NonNull String modelPath,
            LlmOptions.@NonNull Invocation invocation) {
        return new AgentProfile(
                "secret-import",
                "Import credentials from incoming content",
                "SECRET",
                Set.of("import_credential"),
                null,
                new AgentProfile.Prompt(
                        "secret-agent",
                        new JsonValue.ObjectValue(
                                Map.of(
                                        "source_kind",
                                        new JsonValue.StringValue(
                                                userInput ? "user input" : "tool result")))),
                Map.of(),
                new LlmBinding(
                        ProviderType.LOCAL,
                        "veto-secret-agent",
                        "",
                        new LlmOptions(0.0, null, 2048, Duration.ofSeconds(60), 16384, invocation),
                        modelPath));
    }
}
