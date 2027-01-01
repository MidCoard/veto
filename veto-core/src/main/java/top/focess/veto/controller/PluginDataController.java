package top.focess.veto.controller;

import org.jspecify.annotations.NonNull;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;
import top.focess.veto.api.plugin.PluginScope;
import top.focess.veto.integration.plugins.storage.RetainedPluginData;

/** Authenticated host inventory of retained, uninterpreted plugin data. */
@RestController
@RequestMapping("/api/plugin-data")
public final class PluginDataController {
    private final @NonNull RetainedPluginData data;
    private final @NonNull RequestAuthorization authorization;

    /** Creates the host-owned retained-data controller. */
    public PluginDataController(
            @NonNull RetainedPluginData data, @NonNull RequestAuthorization authorization) {
        this.data = data;
        this.authorization = authorization;
    }

    /** Pages metadata only; no raw payload is included in a listing. */
    @GetMapping("/records")
    public @NonNull ResponseEntity<RetainedPluginData.Page> list(
            @RequestParam @NonNull PluginScope kind,
            @RequestParam(required = false) String pluginId,
            @RequestParam(required = false) String after,
            @RequestParam(defaultValue = "50") int limit) {
        var userId = authorization.requireUserId();
        try {
            return ResponseEntity.ok()
                    .cacheControl(CacheControl.noStore())
                    .body(
                            data.list(
                                    userId,
                                    authorization.isAdmin(userId),
                                    kind,
                                    pluginId,
                                    after,
                                    limit));
        } catch (IllegalArgumentException invalid) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, invalid.getMessage());
        } catch (SecurityException denied) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, denied.getMessage());
        }
    }

    /** Deliberately exports one authorized opaque record with its original provenance. */
    @GetMapping("/records/{id}/export")
    public @NonNull ResponseEntity<RetainedPluginData.Export> export(
            @PathVariable @NonNull String id) {
        var userId = authorization.requireUserId();
        var exported =
                data.export(userId, authorization.isAdmin(userId), id)
                        .orElseThrow(
                                () ->
                                        new ResponseStatusException(
                                                HttpStatus.NOT_FOUND, "Plugin record not found"));
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(exported);
    }
}
