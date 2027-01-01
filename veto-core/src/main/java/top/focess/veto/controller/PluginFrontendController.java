package top.focess.veto.controller;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.jspecify.annotations.NonNull;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import top.focess.veto.agent.SessionAgentRegistry;
import top.focess.veto.api.plugin.PluginState;
import top.focess.veto.api.plugin.Scope;
import top.focess.veto.api.plugin.contract.*;
import top.focess.veto.integration.plugins.PluginManager;
import top.focess.veto.integration.plugins.PluginRegistry;
import top.focess.veto.integration.plugins.SessionPlugins;
import top.focess.veto.integration.plugins.storage.PluginInvocationContext;
import top.focess.veto.model.SessionEntity;
import top.focess.veto.model.SessionRepository;
import top.focess.veto.plugin.runtime.*;

/** Session-authorized frontend code and actions; separate from model tools and history. */
@RestController
@RequestMapping("/api/sessions/{sessionId}/plugin-frontend")
public final class PluginFrontendController {
    private final @NonNull RequestAuthorization authorization;
    private final @NonNull SessionRepository sessions;
    private final @NonNull SessionPlugins selected;
    private final @NonNull PluginManager plugins;
    private final @NonNull SessionAgentRegistry agents;

    /** Creates the controller with its authorization, session, plugin, and agent collaborators. */
    public PluginFrontendController(
            @NonNull RequestAuthorization authorization,
            @NonNull SessionRepository sessions,
            @NonNull SessionPlugins selected,
            @NonNull PluginManager plugins,
            @NonNull SessionAgentRegistry agents) {
        this.authorization = authorization;
        this.sessions = sessions;
        this.selected = selected;
        this.plugins = plugins;
        this.agents = agents;
    }

    /**
     * A frontend module contributed by a plugin bound to the session, with its tool display names.
     */
    public record Module(
            @NonNull String id,
            @NonNull String pluginId,
            int apiVersion,
            @NonNull String source,
            @NonNull Map<String, String> tools) {}

    /** Invocation of a frontend module action on behalf of one of the session's agents. */
    public record ActionRequest(
            @NonNull String moduleId,
            @NonNull String agentId,
            @NonNull String action,
            @NonNull JsonNode arguments) {}

    private @NonNull SessionEntity session(@NonNull String sessionId) {
        return sessions.findByIdAndUserId(sessionId, authorization.requireUserId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND));
    }

    private @NonNull List<@NonNull String> ids(@NonNull SessionEntity session) {
        return selected.status(session.getId()).stream()
                .filter(SessionPlugins.BoundPluginStatus::available)
                .map(SessionPlugins.BoundPluginStatus::id)
                .toList();
    }

    /** Lists the frontend modules contributed by the session's active bound plugins. */
    @GetMapping
    // WHY: registry plugin handles are borrowed; PluginManager owns their lifetime.
    @SuppressWarnings("resource")
    public @NonNull ResponseEntity<List<Module>> list(@PathVariable @NonNull String sessionId) {
        var ids = ids(session(sessionId));
        var publication = plugins.registry();
        var canonicalIds = ids.stream().map(publication::canonicalId).toList();
        var modules =
                publication.entries(StandardContributionPoints.FRONTEND).stream()
                        .filter(
                                e ->
                                        canonicalIds.contains(e.source().namespace())
                                                && publication
                                                                .plugin(e.source().namespace())
                                                                .state()
                                                        == PluginState.ACTIVE)
                        .map(
                                e ->
                                        new Module(
                                                e.id().value(),
                                                e.source().namespace(),
                                                2,
                                                e.implementation().module(),
                                                toolNames(publication, e.source().namespace())))
                        .toList();
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(modules);
    }

    private @NonNull Map<String, String> toolNames(
            @NonNull PluginRegistry publication, @NonNull String pluginId) {
        Map<String, String> names = new LinkedHashMap<>();
        for (var entry : publication.entries(StandardContributionPoints.TOOLS)) {
            if (pluginId.equals(entry.source().namespace()))
                names.put(entry.id().localId(), publication.toolName(entry));
        }
        return Map.copyOf(names);
    }

    /**
     * Runs a frontend module action scoped to the session's userId, id, and a known agent. 400 on
     * malformed requests, 404 on unknown session/agent/module, 503 on plugin failure.
     */
    @PostMapping("/actions")
    // WHY: Jackson may omit fields despite @NonNull; registry handles remain PluginManager-owned.
    @SuppressWarnings({"ConstantValue", "resource"})
    public @NonNull ResponseEntity<JsonNode> act(
            @PathVariable @NonNull String sessionId, @RequestBody @NonNull ActionRequest request) {
        var session = session(sessionId);
        var ids = ids(session);
        if (request.moduleId() == null
                || request.moduleId().length() > 256
                || request.agentId() == null
                || !request.agentId().matches("[a-zA-Z0-9_-]{1,128}")
                || request.action() == null
                || !request.action().matches("[a-zA-Z][a-zA-Z0-9_.-]{0,63}")
                || request.arguments() == null
                || !request.arguments().isObject())
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        if (agents.records(UUID.fromString(session.getId())).stream()
                .noneMatch(agent -> agent.id().equals(request.agentId())))
            throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        if (ids.isEmpty()) throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        var publication = plugins.registry();
        var canonicalIds = ids.stream().map(publication::canonicalId).toList();
        var entry =
                publication.entries(StandardContributionPoints.FRONTEND).stream()
                        .filter(
                                e ->
                                        canonicalIds.contains(e.source().namespace())
                                                && e.id().value().equals(request.moduleId()))
                        .findFirst()
                        .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND));
        final JsonValue.ObjectValue arguments;
        try {
            arguments = PluginJson.object(request.arguments());
        } catch (IllegalArgumentException failure) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        }
        try {
            var value =
                    publication
                            .plugin(entry.source().namespace())
                            .execute(
                                    () -> {
                                        var invocation =
                                                new PluginInvocationContext(
                                                        session.getUserId(), session.getId());
                                        try {
                                            return entry.implementation()
                                                    .handle(
                                                            new Scope.AgentScope(
                                                                    session.getUserId(),
                                                                    session.getId(),
                                                                    request.agentId()),
                                                            request.action(),
                                                            arguments);
                                        } finally {
                                            invocation.close();
                                        }
                                    });
            return ResponseEntity.ok()
                    .cacheControl(CacheControl.noStore())
                    .header("Pragma", "no-cache")
                    .body(PluginJson.toNode(value));
        } catch (PluginFailure failure) {
            throw new ResponseStatusException(
                    failure.code() == PluginFailure.Code.INVALID_ARGUMENTS
                            ? HttpStatus.BAD_REQUEST
                            : HttpStatus.SERVICE_UNAVAILABLE);
        }
    }
}
