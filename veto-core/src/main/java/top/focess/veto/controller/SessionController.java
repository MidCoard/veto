package top.focess.veto.controller;

import jakarta.validation.Valid;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.stream.Collectors;
import org.jspecify.annotations.NonNull;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import top.focess.veto.agent.RecordTokenCounter;
import top.focess.veto.agent.RecordUsage;
import top.focess.veto.agent.SessionAgentRegistry;
import top.focess.veto.agent.TurnRecord;
import top.focess.veto.agent.workspace.WorkspaceAdmissionPolicy;
import top.focess.veto.agent.workspace.WorkspaceBinding;
import top.focess.veto.api.llm.ToolResultPresentationMode;
import top.focess.veto.contract.Frame;
import top.focess.veto.controller.dto.*;
import top.focess.veto.i18n.Msg;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.session.SessionHistoryLoader;
import top.focess.veto.session.SessionRecordService;
import top.focess.veto.session.SessionService;
import top.focess.veto.vault.KeysteadVault;

/**
 * REST facade over {@link SessionService} for remote UIs (veto-ui).
 *
 * <p>Unlike the terminal path - which maps the terminal's cwd to the workspace via the {@link
 * Frame.Hello} handshake - a remote UI has no cwd to report, so it declares the workspace roots
 * explicitly in the create request body. The userId is the authenticated vault userId;
 * activation/attachment is a UI concern (the UI holds the returned session id and submits prompts
 * through its own transport), so this controller only manages the session lifecycle, not prompt
 * dispatch.
 */
@RestController
@RequestMapping("/api/sessions")
public class SessionController {

    private final @NonNull SessionService service;
    private final @NonNull KeysteadVault vault;
    private final @NonNull SessionHistoryLoader historyLoader;
    private final @NonNull SessionRecordService recordService;
    private final @NonNull SessionAgentRegistry agentRegistry;
    private final @NonNull SessionPlugins sessionPlugins;
    private final @NonNull WorkspaceAdmissionPolicy workspaceAdmission;

    /** Creates the controller with session, vault, history, record, and agent-registry services. */
    public SessionController(
            @NonNull SessionService service,
            @NonNull KeysteadVault vault,
            @NonNull SessionHistoryLoader historyLoader,
            @NonNull SessionRecordService recordService,
            @NonNull SessionAgentRegistry agentRegistry,
            @NonNull SessionPlugins sessionPlugins,
            @NonNull WorkspaceAdmissionPolicy workspaceAdmission) {
        this.service = service;
        this.vault = vault;
        this.historyLoader = historyLoader;
        this.recordService = recordService;
        this.agentRegistry = agentRegistry;
        this.sessionPlugins = sessionPlugins;
        this.workspaceAdmission = workspaceAdmission;
    }

    /** Lists the current user's sessions. */
    @GetMapping
    public @NonNull List<SessionResponse> list() {
        UUID userId = RequestAuthorization.requireUserId(vault);
        return service.listSessions(userId).stream()
                .map(session -> response(userId, session))
                .toList();
    }

    /**
     * Creates a session from a pattern, declaring its workspace roots.
     *
     * @param body {@code pattern} and {@code workspaceRoots} (empty only without a workspace) are
     *     both required; {@code pluginIds} is required and may be empty; {@code name} is optional.
     *     {@code currentWorkspaceRootIndex} selects the root used for relative paths and process
     *     execution and defaults to zero.
     */
    @PostMapping
    @SuppressWarnings(
            "JvmTaintAnalysis") // SessionService validates every root as normalized absolute input.
    public @NonNull SessionResponse create(@RequestBody @Valid @NonNull CreateSessionRequest body) {
        UUID userId = RequestAuthorization.requireUserId(vault);
        String pattern = body.pattern();
        var roots = body.workspaceRoots();
        if (roots.isEmpty() != workspaceAdmission.workspaceDisabled())
            throw new ResponseStatusException(
                    HttpStatus.BAD_REQUEST,
                    roots.isEmpty()
                            ? "Workspace roots are required"
                            : "Workspace access is disabled");
        Integer rootIndex = body.currentWorkspaceRootIndex();
        var created =
                service.createSession(
                        userId,
                        pattern,
                        body.name(),
                        roots,
                        rootIndex == null ? 0 : rootIndex,
                        ToolResultPresentationMode.canonicalize(body.toolResultPresentation()),
                        body.pluginIds());
        return response(userId, created);
    }

    private @NonNull SessionResponse response(
            @NonNull UUID userId, @NonNull SessionEntity session) {
        var roots = session.getWorkspaceRoots();
        String rendered = null;
        if (!workspaceAdmission.workspaceDisabled()
                && WorkspaceBinding.of(roots) == WorkspaceBinding.EXPLICIT) {
            try {
                rendered =
                        WorkspaceBinding.explicitRoots(roots).stream()
                                .map(root -> workspaceAdmission.toClientPath(userId, Path.of(root)))
                                .collect(Collectors.joining(","));
            } catch (IllegalArgumentException | IllegalStateException unavailable) {
                // Historic roots outside current policy have no client-visible representation.
            }
        }
        return SessionResponse.from(session, rendered);
    }

    /**
     * Deletes exactly one owned session by immutable ID; 404 when the userId has no such session.
     */
    @DeleteMapping("/{sessionId}")
    public @NonNull ResponseEntity<?> delete(@PathVariable @NonNull String sessionId) {
        UUID userId = RequestAuthorization.requireUserId(vault);
        if (!service.delete(userId, sessionId)) {
            throw new ResponseStatusException(
                    HttpStatus.NOT_FOUND, Msg.get("error.session.notFound", sessionId));
        }
        return ResponseEntity.noContent().build();
    }

    /**
     * GET /api/sessions/{sessionId}/history - the session's durable turn log (the {@code
     * turn_records} table), ordered by turn number. Same {turnNumber, type, payload} shape as the
     * history array in the prompt response, but available for past/inactive sessions too. Payload
     * contents vary by turn type (see {@link TurnRecord} factories): USER_PROMPT {content},
     * ASSISTANT_THOUGHT {response} (raw veto_pulse JSON string), ASSISTANT_RESPONSE {content},
     * TOOL_CALL {call_id, tool_name, args, native_state?, model_call_id?}, TOOL_RESPONSE {call_id,
     * content, success, status, format, presentation, llmUsage?, errorCode?, approval?}.
     */
    @GetMapping(value = "/{sessionId}/history", produces = MediaType.APPLICATION_JSON_VALUE)
    // Turn payloads intentionally preserve code and model text; Jackson supplies JSON encoding.
    @SuppressWarnings("JvmTaintAnalysis")
    public @NonNull ResponseEntity<?> history(@PathVariable @NonNull String sessionId) {
        SessionEntity session = requireOwnedSession(sessionId);
        String agentId = session.getPrimaryAgentId();
        List<HistoryTurnResponse> turns = new ArrayList<>();
        // The conversation ledger has no agent IDs; keep child streams in /records only.
        if (agentId == null) return ResponseEntity.ok(turns);
        for (TurnRecord turn :
                RecordUsage.contentRecords(historyLoader.load(session.getId(), agentId))) {
            Long count = RecordTokenCounter.count(turn.payload());
            Object source = turn.payload().get("tokenCountSource");
            turns.add(
                    new HistoryTurnResponse(
                            turn.turnNumber(),
                            turn.type().name(),
                            turn.payload(),
                            turn.timestamp().toString(),
                            count,
                            count,
                            source instanceof String value ? value : null,
                            turn.llmUsage()));
        }
        return ResponseEntity.ok(turns);
    }

    /**
     * The complete records view for veto-ui. It retains the append-only trace while annotating each
     * agent stream with the effective state produced by its REWIND directives.
     */
    @GetMapping(value = "/{sessionId}/records", produces = MediaType.APPLICATION_JSON_VALUE)
    public @NonNull ResponseEntity<?> records(@PathVariable @NonNull String sessionId) {
        SessionEntity session = requireOwnedSession(sessionId);
        return ResponseEntity.ok(
                recordService.load(
                        session.getId(), session.getName(), session.getToolResultPresentation()));
    }

    /**
     * Authoritative live execution state for reconnecting clients; absent agents are not running.
     */
    @GetMapping("/{sessionId}/execution")
    public @NonNull List<ExecutionState> execution(@PathVariable @NonNull String sessionId) {
        SessionEntity session = requireOwnedSession(sessionId);
        return agentRegistry.agents(UUID.fromString(session.getId())).stream()
                .map(
                        entry ->
                                new ExecutionState(
                                        entry.agent().id(), entry.agent().hasPendingWork()))
                .toList();
    }

    /** Live busy/idle state per running agent of an owned session. */
    public record ExecutionState(@NonNull String agentId, boolean busy) {}

    /** Complete session roster, with live state overlaid on durable agent identities. */
    @GetMapping("/{sessionId}/agents")
    public @NonNull List<SessionAgentRegistry.@NonNull AgentSummary> agents(
            @PathVariable @NonNull String sessionId) {
        SessionEntity session = requireOwnedSession(sessionId);
        return agentRegistry.records(UUID.fromString(session.getId()));
    }

    /** Shows preserved plugin pins, including packages missing after a backend restart. */
    @GetMapping("/{sessionId}/plugins")
    public @NonNull List<SessionPlugins.BoundPluginStatus> plugins(
            @PathVariable @NonNull String sessionId) {
        SessionEntity session = requireOwnedSession(sessionId);
        return sessionPlugins.status(session.getId());
    }

    private @NonNull SessionEntity requireOwnedSession(@NonNull String sessionId) {
        UUID userId = RequestAuthorization.requireUserId(vault);
        return service.findOwned(sessionId, userId)
                .orElseThrow(
                        () ->
                                new ResponseStatusException(
                                        HttpStatus.NOT_FOUND,
                                        Msg.get("error.session.notFoundGeneric")));
    }
}
