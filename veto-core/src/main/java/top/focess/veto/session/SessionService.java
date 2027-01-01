package top.focess.veto.session;

import java.io.IOException;
import java.nio.file.FileAlreadyExistsException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.locks.ReentrantLock;
import org.jspecify.annotations.NonNull;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import top.focess.veto.agent.Agent;
import top.focess.veto.agent.AgentService;
import top.focess.veto.agent.HistoryProjection;
import top.focess.veto.agent.RecordRecovery;
import top.focess.veto.agent.SessionAgentRegistry;
import top.focess.veto.agent.TurnRecord;
import top.focess.veto.agent.continuation.RequestContinuationStore;
import top.focess.veto.agent.intercept.HitlRecordRepository;
import top.focess.veto.agent.workspace.WorkspaceAdmissionPolicy;
import top.focess.veto.agent.workspace.WorkspaceBinding;
import top.focess.veto.api.event.SessionDeletedEvent;
import top.focess.veto.api.llm.LlmBinding;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.controller.SessionController;
import top.focess.veto.event.EventManager;
import top.focess.veto.i18n.Msg;
import top.focess.veto.integration.plugins.PluginDataCleanup;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.integration.plugins.storage.ScopedPluginStorage;
import top.focess.veto.model.AgentEntity;
import top.focess.veto.model.AgentInstanceRepository;
import top.focess.veto.model.AgentPatternEntity;
import top.focess.veto.model.AgentPatternRepository;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.model.tier.ModelBinding;
import top.focess.veto.model.tier.ModelTierRegistry;
import top.focess.veto.security.HostPathInput;
import top.focess.veto.vault.UserAdminService;

/**
 * Owns the session lifecycle: create/list/activate/deactivate, plus the per-terminal active-session
 * map and LLM-config resolution. An interface (terminal or web frontend) attaches to one active
 * session; the session's primary agent is get-or-created in {@link AgentService} with replayed
 * history loaded by {@link SessionHistoryLoader}.
 *
 * <p>Plugin-owned data uses host-issued storage scopes. The scope carries the account's persisted,
 * incarnation-specific storage identity rather than a username-derived identifier.
 *
 * <p>Concurrent create requests are serialized through commit or rollback so workspace ownership
 * checks observe the previous committed claim. This protects one backend host; independent hosts
 * require database-level coordination. Active-terminal mappings support concurrent access.
 */
@Service
public class SessionService {
    private static final @NonNull Logger log =
            LoggerFactory.getLogger("top.focess.veto.session.SessionService");
    private final @NonNull ScopedPluginStorage pluginStorage;
    private final @NonNull HitlRecordRepository hitlRecords;
    private final @NonNull PluginManager pluginManager;
    private final @NonNull EventManager eventManager;
    private final @NonNull PluginDataCleanup pluginDataCleanup;
    private final @NonNull RequestContinuationStore continuations;

    private final @NonNull SessionRepository sessions;
    private final @NonNull AgentInstanceRepository agents;
    private final @NonNull AgentPatternRepository patterns;
    private final @NonNull AgentService agentService;
    private final @NonNull SessionAgentRegistry sessionAgents;
    private final @NonNull SessionHistoryLoader historyLoader;
    private final @NonNull ModelTierRegistry tierRegistry;
    private final @NonNull WorkspaceAdmissionPolicy workspaceAdmissionPolicy;

    /** Serializes workspace claims through transaction completion on this backend host. */
    private final @NonNull ReentrantLock sessionCreation = new ReentrantLock();

    private final @NonNull AgentSessions runtime;

    /** Creates the service with its persistence, execution, admission and cleanup dependencies. */
    public SessionService(
            @NonNull SessionRepository sessions,
            @NonNull AgentInstanceRepository agents,
            @NonNull AgentPatternRepository patterns,
            @NonNull AgentService agentService,
            @NonNull SessionAgentRegistry sessionAgents,
            @NonNull SessionHistoryLoader historyLoader,
            @NonNull ModelTierRegistry tierRegistry,
            @NonNull WorkspaceAdmissionPolicy workspaceAdmissionPolicy,
            @NonNull ScopedPluginStorage pluginStorage,
            @NonNull HitlRecordRepository hitlRecords,
            @NonNull PluginManager pluginManager,
            @NonNull EventManager eventManager,
            @NonNull PluginDataCleanup pluginDataCleanup,
            @NonNull RequestContinuationStore continuations,
            @NonNull AgentSessions runtime) {
        this.runtime = runtime;
        this.sessions = sessions;
        this.agents = agents;
        this.patterns = patterns;
        this.agentService = agentService;
        this.sessionAgents = sessionAgents;
        this.historyLoader = historyLoader;
        this.tierRegistry = tierRegistry;
        this.workspaceAdmissionPolicy = workspaceAdmissionPolicy;
        this.pluginStorage = pluginStorage;
        this.hitlRecords = hitlRecords;
        this.pluginManager = pluginManager;
        this.eventManager = eventManager;
        this.pluginDataCleanup = pluginDataCleanup;
        this.continuations = continuations;
    }

    /**
     * Creates a session + its primary agent from a pattern, with an auto-generated unique name.
     * Does NOT auto-activate. The workspace defaults to the JVM working dir, translated to the
     * user's logical path under TENANT.
     */
    @Transactional
    public @NonNull SessionEntity createSession(@NonNull UUID userId, @NonNull String patternName) {
        return createSession(userId, patternName, null);
    }

    /**
     * Creates a session + its primary agent from a pattern. Does NOT auto-activate. The session's
     * workspace defaults to the JVM working dir, mapped to a client path before admission.
     *
     * @param userId the account ID
     * @param patternName the pattern to instantiate the primary agent from
     * @param sessionName the desired session name; null/empty generates a workspace-unique name
     *     prefixed by the pattern name
     */
    @Transactional
    public @NonNull SessionEntity createSession(
            @NonNull UUID userId, @NonNull String patternName, String sessionName) {
        var roots = List.<@NonNull String>of();
        if (!workspaceAdmissionPolicy.workspaceDisabled()) {
            var cwd =
                    HostPathInput.canonicalForCreation(
                            Path.of(System.getProperty("user.dir", ".")), "backend cwd");
            if (workspaceAdmissionPolicy.tenant()
                    && workspaceAdmissionPolicy.browseBases(userId).stream()
                            .noneMatch(base -> base.equals(cwd.getParent()))) {
                throw new IllegalArgumentException("An explicit tenant workspace is required");
            }
            roots = List.of(workspaceAdmissionPolicy.toClientPath(userId, cwd));
        }
        return createSession(
                userId,
                patternName,
                sessionName,
                roots,
                0,
                ToolResultPresentationMode.BASIC,
                List.of());
    }

    /**
     * Creates a session + its primary agent from a pattern with the session's workspace. Does NOT
     * auto-activate. The {@code workspaceRoots} list is validated and persisted on the session so
     * every agent the session spawns resolves paths against these roots. Never {@code null} - an
     * empty list is valid only when workspace access is disabled.
     *
     * @param userId the account ID
     * @param patternName the pattern to instantiate the primary agent from
     * @param sessionName the desired session name; null/empty triggers an auto-generated name of
     *     the form {@code <patternName>-xxxxxxxx} (8 lowercase hex digits) that is unique within
     *     this workspace. An explicit name is still validated for workspace-scoped uniqueness.
     * @param workspaceRoots explicit client paths or an empty list for an unmounted deployment
     */
    @Transactional
    public @NonNull SessionEntity createSession(
            @NonNull UUID userId,
            @NonNull String patternName,
            String sessionName,
            @NonNull List<@NonNull String> workspaceRoots) {
        return createSession(
                userId,
                patternName,
                sessionName,
                workspaceRoots,
                0,
                ToolResultPresentationMode.BASIC,
                List.of());
    }

    /** Creates a session with an explicit tool-result presentation mode; the root index is 0. */
    @Transactional
    public @NonNull SessionEntity createSession(
            @NonNull UUID userId,
            @NonNull String patternName,
            String sessionName,
            @NonNull List<@NonNull String> workspaceRoots,
            @NonNull ToolResultPresentationMode toolResultPresentation) {
        return createSession(
                userId,
                patternName,
                sessionName,
                workspaceRoots,
                0,
                toolResultPresentation,
                List.of());
    }

    /** Creates a session with an explicit current workspace-root index and no plugins selected. */
    @Transactional
    public @NonNull SessionEntity createSession(
            @NonNull UUID userId,
            @NonNull String patternName,
            String sessionName,
            @NonNull List<@NonNull String> workspaceRoots,
            int currentWorkspaceRootIndex,
            @NonNull ToolResultPresentationMode toolResultPresentation) {
        return createSession(
                userId,
                patternName,
                sessionName,
                workspaceRoots,
                currentWorkspaceRootIndex,
                toolResultPresentation,
                List.of());
    }

    /**
     * Full session-creation path. Validates, checks ownership availability and materializes the
     * workspace roots, resolves the session name (auto-generated and workspace-unique when
     * null/empty, otherwise uniqueness-checked), applies the explicit plugin selection, and
     * persists the session with its primary agent instantiated from the pattern. Does NOT
     * auto-activate.
     *
     * @throws IllegalArgumentException if the pattern is unknown, the workspace is rejected, the
     *     root index is out of range, or the name is already taken in this workspace
     */
    @Transactional
    public @NonNull SessionEntity createSession(
            @NonNull UUID userId,
            @NonNull String patternName,
            String sessionName,
            @NonNull List<@NonNull String> workspaceRoots,
            int currentWorkspaceRootIndex,
            @NonNull ToolResultPresentationMode toolResultPresentation,
            @NonNull List<@NonNull String> pluginIds) {
        AgentPatternEntity pattern =
                patterns.findByNameAndUserId(patternName, userId)
                        .orElseThrow(
                                () ->
                                        new IllegalArgumentException(
                                                Msg.get(
                                                        "error.session.patternNotFound",
                                                        patternName)));

        // Validate scope and protected paths before the locked ownership check and directory
        // creation.
        List<@NonNull Path> declaredRoots;
        try {
            declaredRoots = workspaceAdmissionPolicy.validateRoots(userId, workspaceRoots);
        } catch (RuntimeException e) {
            throw new IllegalArgumentException(
                    Msg.get(
                            "error.session.workspaceInvalid",
                            workspaceRoots,
                            e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage()),
                    e);
        }
        if (declaredRoots.isEmpty() && currentWorkspaceRootIndex != 0)
            throw new IllegalArgumentException("Unmounted workspace requires index zero");
        if (!declaredRoots.isEmpty()
                && (currentWorkspaceRootIndex < 0
                        || currentWorkspaceRootIndex >= declaredRoots.size())) {
            throw new IllegalArgumentException(
                    "currentWorkspaceRootIndex must be between 0 and "
                            + (declaredRoots.size() - 1));
        }
        String admittedWorkspaceRoots =
                String.join(",", declaredRoots.stream().map(Path::toString).toList());

        var selectedPlugins = pluginManager.selection(pluginIds);
        ModelBinding cache = tierRegistry.resolve(userId, pattern.getTier());
        List<@NonNull Path> createdDirectories = new ArrayList<>();
        sessionCreation.lock();
        boolean releaseHere = true;
        boolean completed = false;
        try {
            if (TransactionSynchronizationManager.isActualTransactionActive()) {
                TransactionSynchronizationManager.registerSynchronization(
                        new TransactionSynchronization() {
                            @Override
                            public void afterCompletion(int status) {
                                try {
                                    if (status == STATUS_ROLLED_BACK)
                                        removeUncommittedDirectories(createdDirectories);
                                } finally {
                                    sessionCreation.unlock();
                                }
                            }
                        });
                releaseHere = false;
            }
            if (!declaredRoots.isEmpty()) requireWorkspaceAvailable(userId, declaredRoots);
            String resolvedName;
            if (sessionName == null || sessionName.isEmpty()) {
                // Implicit session name: always produce a workspace-unique name so `/session create
                // ds`
                // succeeds even when another `ds` session exists in this workspace. The generated
                // name
                // keeps the pattern name as a human-readable prefix.
                resolvedName =
                        generateUniqueSessionName(userId, patternName, admittedWorkspaceRoots);
            } else {
                resolvedName = sessionName;
                // Uniqueness is scoped to (userId, name, workspaceRoots): the same name is allowed
                // in a
                // different workspace. The match is an exact CSV-string compare; a legacy row with
                // workspace_roots = NULL is a distinct workspace from any new row (SQL NULL !=
                // 'X'), so
                // it does not block creation in a concrete workspace.
                if (sessions.findByUserIdAndNameAndWorkspaceRoots(
                                userId, resolvedName, admittedWorkspaceRoots)
                        .isPresent()) {
                    throw new IllegalArgumentException(
                            Msg.get("error.session.nameExists", resolvedName, workspaceRoots));
                }
            }

            for (Path admittedRoot : declaredRoots) {
                try {
                    if (!workspaceAdmissionPolicy.creationDisabled())
                        createWorkspaceParents(admittedRoot, createdDirectories);
                } catch (Exception e) {
                    throw new IllegalArgumentException(
                            Msg.get(
                                    "error.session.workspaceInvalid",
                                    workspaceAdmissionPolicy.toClientPath(userId, admittedRoot),
                                    workspaceAdmissionPolicy.tenant()
                                            ? "directory cannot be created"
                                            : e.getMessage() == null
                                                    ? e.getClass().getSimpleName()
                                                    : e.getMessage()),
                            e);
                }
            }

            SessionEntity session =
                    new SessionEntity(
                            userId,
                            resolvedName,
                            admittedWorkspaceRoots,
                            currentWorkspaceRootIndex,
                            toolResultPresentation);
            session.setPluginBindings(selectedPlugins);
            session = sessions.save(session);
            AgentEntity agent =
                    new AgentEntity(
                            session.getId(),
                            pattern.getId(),
                            AgentEntity.Role.PRIMARY,
                            resolvedName,
                            pattern.getTier(),
                            cache);
            agent = agents.save(agent);
            session.setPrimaryAgentId(agent.getId());
            var saved = sessions.save(session);
            completed = true;
            return saved;
        } finally {
            if (releaseHere) {
                try {
                    if (!completed) removeUncommittedDirectories(createdDirectories);
                } finally {
                    sessionCreation.unlock();
                }
            }
        }
    }

    private static void createWorkspaceParents(
            @NonNull Path directory, @NonNull List<@NonNull Path> created) throws IOException {
        if (Files.isDirectory(directory, LinkOption.NOFOLLOW_LINKS)) return;
        var parent = directory.getParent();
        if (parent != null) createWorkspaceParents(parent, created);
        try {
            created.add(Files.createDirectory(directory));
        } catch (FileAlreadyExistsException exists) {
            if (!Files.isDirectory(directory, LinkOption.NOFOLLOW_LINKS)) throw exists;
        }
    }

    private static void removeUncommittedDirectories(@NonNull List<@NonNull Path> created) {
        for (Path directory : created.reversed()) {
            try {
                if (Files.isDirectory(directory, LinkOption.NOFOLLOW_LINKS)
                        && !Files.deleteIfExists(directory))
                    log.debug("Uncommitted workspace directory was already removed");
            } catch (IOException | SecurityException failure) {
                log.warn("Unable to remove an uncommitted workspace directory", failure);
            }
        }
    }

    /** Returns the effective workspace roots claimed by other users' sessions. */
    public @NonNull List<@NonNull Path> claimedWorkspaceRootsExcept(@NonNull UUID userId) {
        return WorkspaceAdmissionPolicy.claimedRoots(
                sessions.findMountedWorkspaceBindingsExcept(userId), agentService.workspace());
    }

    /** Checks canonical overlap with persisted claims while the creation lock is held. */
    private void requireWorkspaceAvailable(
            @NonNull UUID userId, @NonNull List<@NonNull Path> roots) {
        var occupied = claimedWorkspaceRootsExcept(userId);
        for (Path root : roots) {
            if (occupied.stream()
                    .anyMatch(path -> root.startsWith(path) || path.startsWith(root))) {
                throw new IllegalArgumentException("workspace overlaps another user's session");
            }
        }
    }

    /** Creates a directory without racing a session's persisted workspace claim on this host. */
    public @NonNull Path createWorkspaceDirectory(
            @NonNull UUID userId, @NonNull Path parent, @NonNull String name) throws IOException {
        if (workspaceAdmissionPolicy.browsingDisabled()
                || workspaceAdmissionPolicy.creationDisabled())
            throw new SecurityException("Workspace creation is disabled");
        if (name.isBlank()
                || name.length() > 255
                || !name.equals(name.strip())
                || name.endsWith(".")
                || name.chars().anyMatch(c -> c < 32 || "/\\:<>\"|?*,".indexOf(c) >= 0)) {
            throw new IllegalArgumentException("directory name must be a single path segment");
        }
        sessionCreation.lock();
        try {
            var canonicalParent = HostPathInput.canonicalForCreation(parent, "directory parent");
            var target =
                    HostPathInput.canonicalForCreation(
                            canonicalParent.resolve(name), "directory target");
            if (!canonicalParent.equals(target.getParent())) {
                throw new SecurityException("directory must be a direct child of its parent");
            }
            var occupied = claimedWorkspaceRootsExcept(userId);
            if (!workspaceAdmissionPolicy.canBrowse(userId, canonicalParent, occupied)
                    || !workspaceAdmissionPolicy.canSelect(userId, target, occupied)) {
                throw new SecurityException("directory is outside the available workspace scope");
            }
            if (workspaceAdmissionPolicy.tenant()) Files.createDirectories(canonicalParent);
            return Files.createDirectory(target);
        } finally {
            sessionCreation.unlock();
        }
    }

    /**
     * Generates a session name of the form {@code baseName-xxxxxxxx} that is not already used by
     * {@code userId} in {@code workspaceRoots}. The suffix is 8 lowercase hex digits from a
     * ThreadLocalRandom source; the lookup loop protects against an astronomically unlikely
     * collision.
     */
    private @NonNull String generateUniqueSessionName(
            @NonNull UUID userId, @NonNull String baseName, @NonNull String workspaceRoots) {
        for (int attempt = 0; attempt < 16; attempt++) {
            String suffix = String.format("%08x", ThreadLocalRandom.current().nextInt());
            String candidate = baseName + "-" + suffix;
            if (sessions.findByUserIdAndNameAndWorkspaceRoots(userId, candidate, workspaceRoots)
                    .isEmpty()) {
                return candidate;
            }
        }
        // Fall back to a full timestamped suffix if random space is exhausted.
        return baseName + "-" + System.currentTimeMillis();
    }

    /**
     * Returns every session owned by {@code userId}, irrespective of workspace binding. Used by the
     * REST facade ({@link SessionController#list}) where there is no terminal cwd to scope to — the
     * web UI is expected to group / filter as it wishes.
     */
    public @NonNull List<SessionEntity> listSessions(@NonNull UUID userId) {
        return sessions.findByUserId(userId);
    }

    /**
     * Returns the user's sessions whose {@link SessionEntity#getWorkspaceRoots()} contains the
     * terminal's {@code cwd} (at-or-under one of the roots). {@code cwd} is the terminal's current
     * working directory — the session's bound workspace is fixed at creation, so a terminal outside
     * that scope sees an empty list. The strict binding is what makes sessions "belong" to a
     * workspace; different workspaces show different sessions.
     *
     * <p>A mounted session matches its CSV roots. Unmounted sessions do not match a terminal
     * directory. Legacy bindings match any terminal directory.
     *
     * @param userId the account ID
     * @param cwd the terminal's current working directory; never {@code null} (the terminal always
     *     reports its working directory in the {@code Hello} handshake)
     */
    public @NonNull List<SessionEntity> listSessions(@NonNull UUID userId, @NonNull String cwd) {
        return sessions.findByUserId(userId).stream()
                .filter(s -> isInWorkspace(s.getWorkspaceRoots(), cwd))
                .toList();
    }

    /**
     * Attaches the terminal to an existing session. Get-or-creates the primary agent (seeding
     * replayed history) and returns its LLM config. Sets the terminal's active session on success.
     *
     * <p>Strict workspace binding: the session's {@code workspaceRoots} (its creation-time cwd)
     * must contain the terminal's current {@code cwd} — the terminal is expected to be at-or-under
     * one of the session's roots. A terminal in a different workspace cannot activate the session;
     * it gets a clear error pointing at the session's binding. Different workspaces show different
     * sessions in {@link #listSessions}; the auto-resume path uses the same scope.
     */
    @Transactional
    public @NonNull Optional<LlmConfig> activate(
            @NonNull String terminalId,
            @NonNull UUID sessionId,
            @NonNull UUID userId,
            @NonNull String cwd) {
        return activateSession(terminalId, requireInWorkspace(sessionId, userId, cwd), userId);
    }

    private @NonNull Optional<LlmConfig> activateSession(
            @NonNull String terminalId, @NonNull SessionEntity session, @NonNull UUID userId) {
        AgentEntity agent = primaryAgent(session);
        if (agent == null) {
            return Optional.empty();
        }

        ModelBinding resolved = tierRegistry.resolve(userId, agent.getTier());
        LlmBinding binding = standaloneBinding(resolved);
        List<TurnRecord> history = historyLoader.load(session.getId(), agent.getId());
        agentService.getOrCreateAgent(
                session.getId(),
                agent.getId(),
                binding,
                history,
                userId,
                session.getWorkspaceRoots(),
                session.getCurrentWorkspaceRootIndex(),
                session.getToolResultPresentation());
        session.touch();
        sessions.save(session);
        runtime.select(terminalId, new Scope.SessionScope(userId, session.getId()));

        return Optional.of(llmConfig(resolved));
    }

    private @NonNull SessionEntity requireInWorkspace(
            @NonNull UUID sessionId, @NonNull UUID userId, @NonNull String cwd) {
        var session =
                sessions.findById(sessionId.toString())
                        .filter(value -> userId.equals(value.getUserId()))
                        .orElseThrow(
                                () ->
                                        new IllegalArgumentException(
                                                Msg.get(
                                                        "error.session.notFound",
                                                        sessionId.toString())));
        if (!isInWorkspace(session.getWorkspaceRoots(), cwd))
            throw new IllegalArgumentException(
                    workspaceMismatchMessage(session.getName(), session.getWorkspaceRoots(), cwd));
        return session;
    }

    /**
     * Auto-resumes the user's most-recently-active session in the terminal's current {@code cwd}
     * after a server restart or terminal reconnect (the in-memory active-session map is wiped on
     * restart). Replays durable history for the selected session. Returns empty if the userId has
     * no in-workspace session, or the most-recent in-workspace session has no primary agent —
     * out-of-workspace sessions are intentionally skipped so a terminal never silently resumes into
     * a session that operates on a different directory tree.
     */
    @Transactional
    public @NonNull Optional<LlmConfig> resumeLastSession(
            @NonNull String terminalId, @NonNull UUID userId, @NonNull String cwd) {
        return sessions.findByUserId(userId).stream()
                .filter(s -> isInWorkspace(s.getWorkspaceRoots(), cwd))
                .max(SessionService::compareLastActiveAscending)
                .flatMap(session -> activateSession(terminalId, session, userId));
    }

    /** Detaches the terminal from its active session; the session itself persists. */
    public void deactivate(@NonNull String terminalId) {
        runtime.detach(terminalId);
    }

    /**
     * Detaches every terminal currently attached to one of the user's sessions. Used by the unified
     * logout path ({@code AuthLifecycleManager}) - the sessions themselves persist in the DB and
     * can be re-activated on re-login, but no terminal remains attached.
     */
    public void deactivateUser(@NonNull UUID userId) {
        runtime.detachUser(userId);
    }

    /**
     * Deletes a session and cascades: detaches any terminal attached to it, terminates the
     * in-memory agent, and removes the session's agent instances + the session row. Mirrors the
     * per-session slice of {@link UserAdminService#deleteUser}.
     *
     * <p>The immutable session ID selects exactly one owned session, even when names are shared
     * across workspaces. Returns {@code false} when the session does not exist or belongs to
     * another user.
     */
    @Transactional
    public boolean delete(@NonNull UUID userId, @NonNull String sessionId) {
        SessionEntity session = sessions.findById(sessionId).orElse(null);
        if (session == null || !userId.equals(session.getUserId())) {
            return false;
        }
        pluginDataCleanup.beforeSessionDeleted(userId, sessionId);
        Runnable stop =
                () -> {
                    runtime.close(new Scope.SessionScope(userId, sessionId));
                    eventManager.submit(
                            new SessionDeletedEvent(new Scope.SessionScope(userId, sessionId)));
                    sessionAgents.stopSession(UUID.fromString(sessionId));
                };
        if (TransactionSynchronizationManager.isSynchronizationActive())
            TransactionSynchronizationManager.registerSynchronization(
                    new TransactionSynchronization() {
                        @Override
                        public void afterCommit() {
                            stop.run();
                        }
                    });
        else stop.run();
        continuations.deleteSession(sessionId);
        hitlRecords.deleteBySessionId(sessionId);
        agents.deleteBySessionId(sessionId);
        pluginStorage.deleteSession(sessionId);
        sessions.delete(session);
        return true;
    }

    public @NonNull AgentSession runtimeSession(@NonNull String sessionId, @NonNull UUID user) {
        return runtime.requireOwned(sessionId, user);
    }

    /** The id of the terminal's active session, if attached to one. */
    public @NonNull Optional<String> activeSession(@NonNull String terminalId) {
        return Optional.ofNullable(runtime.selected(terminalId));
    }

    /**
     * Reads an owned in-workspace session's effective primary history without starting an agent.
     *
     * @param sessionId immutable ID of a session in the caller's current workspace
     * @param userId authenticated account whose sessions may be read
     * @param cwd terminal working directory used to disambiguate equal session names
     * @return durable primary-agent records surviving REWIND, in recorded turn order
     * @throws IllegalStateException when the session has no primary agent or its history is corrupt
     * @throws IllegalArgumentException when no matching owned session exists in this workspace
     */
    public @NonNull List<TurnRecord> history(
            @NonNull UUID sessionId, @NonNull UUID userId, @NonNull String cwd) {
        SessionEntity session = requireInWorkspace(sessionId, userId, cwd);
        String primaryId = session.getPrimaryAgentId();
        if (primaryId == null) throw new IllegalStateException("Session has no primary agent.");
        return HistoryProjection.effective(historyLoader.load(session.getId(), primaryId));
    }

    /**
     * Resolves the LLM config for the terminal's active session, re-resolved from the user's
     * current tier profile on every call. Empty when the terminal, session, or primary agent is
     * gone.
     */
    public @NonNull Optional<LlmConfig> resolveLlmConfig(@NonNull String terminalId) {
        String sessionId = runtime.selected(terminalId);
        if (sessionId == null) return Optional.empty();
        SessionEntity session = sessions.findById(sessionId).orElse(null);
        if (session == null) return Optional.empty();
        AgentEntity agent = primaryAgent(session);
        if (agent == null) return Optional.empty();
        return Optional.of(llmConfig(tierRegistry.resolve(session.getUserId(), agent.getTier())));
    }

    /**
     * Finds an owned session without loading an agent or resolving a model configuration.
     *
     * @param sessionId immutable session identity
     * @param userId authenticated account whose sessions may be read
     * @return the matching durable session, or empty when unavailable to the caller
     */
    public @NonNull Optional<SessionEntity> findOwned(
            @NonNull String sessionId, @NonNull UUID userId) {
        return sessions.findByIdAndUserId(sessionId, userId);
    }

    /** A resolved session's identity, model configuration and tool presentation. */
    public record SessionConfig(
            @NonNull String sessionId,
            @NonNull LlmConfig config,
            @NonNull ToolResultPresentationMode toolResultPresentation) {}

    /**
     * Prepares the exact owned session for a connection request, restoring its primary agent,
     * workspace and history. Missing or foreign sessions are unavailable.
     */
    @Transactional
    public @NonNull Optional<SessionConfig> prepare(
            @NonNull String sessionId, @NonNull UUID userId) {
        SessionEntity session = sessions.findById(sessionId).orElse(null);
        if (session == null || !session.getUserId().equals(userId)) return Optional.empty();
        AgentEntity agent = primaryAgent(session);
        if (agent == null) return Optional.empty();
        ModelBinding resolved = tierRegistry.resolve(session.getUserId(), agent.getTier());
        List<TurnRecord> history = historyLoader.load(session.getId(), agent.getId());
        agentService.getOrCreateAgent(
                session.getId(),
                agent.getId(),
                standaloneBinding(resolved),
                history,
                userId,
                session.getWorkspaceRoots(),
                session.getCurrentWorkspaceRootIndex(),
                session.getToolResultPresentation());
        session.touch();
        sessions.save(session);
        return Optional.of(
                new SessionConfig(
                        session.getId(), llmConfig(resolved), session.getToolResultPresentation()));
    }

    /** Restores the exact primary/team identity for an plugin observation. */
    public boolean activateForObservation(
            @NonNull UUID sessionId, @NonNull UUID userId, @NonNull String targetId) {
        SessionEntity session = sessions.findById(sessionId.toString()).orElse(null);
        if (session == null || !session.getUserId().equals(userId)) return false;
        AgentEntity primary = primaryAgent(session);
        AgentEntity target = agents.findById(targetId).orElse(null);
        if (primary != null
                && target != null
                && primary.getSessionId().equals(session.getId())
                && target.getSessionId().equals(session.getId())
                && sessionAgents.agents(sessionId).stream()
                        .anyMatch(entry -> entry.agent().id().equals(targetId))) return true;
        if (primary == null
                || target == null
                || !primary.getSessionId().equals(session.getId())
                || !target.getSessionId().equals(session.getId())
                || !primary.supportsRecovery()
                || !target.supportsRecovery()
                || RecordRecovery.requiresExplicitContinuation(
                        historyLoader.load(session.getId(), primary.getId()))
                || RecordRecovery.requiresExplicitContinuation(
                        historyLoader.load(session.getId(), target.getId()))) return false;
        if (!target.getId().equals(primary.getId())
                && (!"MATE".equals(target.getRuntimeRole()) || target.getParentCallId() != null))
            return false;
        ModelBinding resolved = tierRegistry.resolve(userId, primary.getTier());
        agentService.getOrCreateAgent(
                session.getId(),
                primary.getId(),
                standaloneBinding(resolved),
                historyLoader.load(session.getId(), primary.getId()),
                userId,
                session.getWorkspaceRoots(),
                session.getCurrentWorkspaceRootIndex(),
                session.getToolResultPresentation());
        // Creating the primary does not necessarily restore a plugin-owned target child.
        return sessionAgents.agents(sessionId).stream()
                .anyMatch(entry -> entry.agent().id().equals(targetId));
    }

    /**
     * The owned session's primary agent id, which keys approval state in the HITL registry. Empty
     * when the session or its primary agent is unavailable.
     */
    public @NonNull Optional<String> primaryAgentIdFor(
            @NonNull String sessionId, @NonNull UUID userId) {
        SessionEntity session = findOwned(sessionId, userId).orElse(null);
        if (session == null) {
            return Optional.empty();
        }
        AgentEntity agent = primaryAgent(session);
        return agent != null && sessionId.equals(agent.getSessionId())
                ? Optional.of(agent.getId())
                : Optional.empty();
    }

    /**
     * Builds the standalone agent's binding from a resolved tier binding (no prompt-base override).
     */
    private @NonNull LlmBinding standaloneBinding(@NonNull ModelBinding resolved) {
        return new LlmBinding(
                resolved.provider(),
                resolved.model(),
                resolved.credentialKey(),
                resolved.llmOptions(),
                resolved.baseUrl());
    }

    private @NonNull LlmConfig llmConfig(@NonNull ModelBinding resolved) {
        return new LlmConfig(
                resolved.provider(),
                resolved.model(),
                resolved.credentialKey(),
                resolved.baseUrl(),
                resolved.llmOptions());
    }

    /** The in-memory agent serving the terminal's active session, if one is running. */
    public @NonNull Optional<Agent> activeAgent(@NonNull String terminalId) {
        String sessionId = runtime.selected(terminalId);
        if (sessionId == null) return Optional.empty();
        return Optional.ofNullable(sessionAgents.transportAgent(sessionId));
    }

    private AgentEntity primaryAgent(@NonNull SessionEntity session) {
        String primaryAgentId = session.getPrimaryAgentId();
        if (primaryAgentId == null) return null;
        return agents.findById(primaryAgentId).orElse(null);
    }

    private static int compareLastActiveAscending(
            @NonNull SessionEntity left, @NonNull SessionEntity right) {
        Instant leftTime = left.getLastActiveAt();
        Instant rightTime = right.getLastActiveAt();
        if (leftTime == null) return rightTime == null ? 0 : -1;
        if (rightTime == null) return 1;
        return leftTime.compareTo(rightTime);
    }

    /** Explains a workspace mismatch for an already verified, owned session. */
    private static @NonNull String workspaceMismatchMessage(
            @NonNull String sessionName, String sessionWorkspaceRoots, @NonNull String cwd) {
        return Msg.get(
                "error.session.workspaceMismatch",
                sessionName,
                sessionWorkspaceRoots == null ? "" : sessionWorkspaceRoots,
                cwd);
    }

    /**
     * Returns true when {@code cwd} is at or under one of the roots in {@code
     * sessionWorkspaceRoots} (CSV of host paths). An empty binding has no matching directory. A
     * legacy binding matches any terminal directory. Existing-ancestor canonicalization gives
     * symlinks and junctions the same root identity as workspace creation.
     */
    private static boolean isInWorkspace(String sessionWorkspaceRoots, @NonNull String cwd) {
        var binding = WorkspaceBinding.of(sessionWorkspaceRoots);
        if (binding != WorkspaceBinding.EXPLICIT) return binding == WorkspaceBinding.DEFAULT;
        Path cwdPath = HostPathInput.canonicalForCreation(Path.of(cwd), "terminal cwd");
        return WorkspaceBinding.explicitRoots(sessionWorkspaceRoots).stream()
                .anyMatch(
                        root -> {
                            Path rootPath =
                                    HostPathInput.canonicalForCreation(
                                            Path.of(root), "workspace root");
                            return cwdPath.equals(rootPath) || cwdPath.startsWith(rootPath);
                        });
    }
}
