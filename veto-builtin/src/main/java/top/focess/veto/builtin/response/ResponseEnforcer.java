package top.focess.veto.builtin.response;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.llm.VetoResponse;
import top.focess.veto.api.llm.exceptions.ModelSchemaException;

/** Runtime enforcement of the response contract, independent of provider schema support. */
public final class ResponseEnforcer {
    private static final @NonNull Pattern BARE_CITATION =
            Pattern.compile("\\[citation:([A-Za-z0-9_-]+)]");

    private static final @NonNull Pattern CITATION_LINK =
            Pattern.compile("(?<![!\\\\])\\[[^]\\r\\n]+]\\(cite:([^)]*)\\)");
    private static final @NonNull Pattern CODE =
            Pattern.compile("(?s)```.*?```|~~~.*?~~~|`[^`\\n]*`");

    private ResponseEnforcer() {}

    /** Enforces the response contract without tool-catalog restrictions. */
    public static @NonNull VetoResponse enforce(@NonNull VetoResponse response) {
        return enforce(response, Set.of());
    }

    /** Enforces the response contract, restricting calls to the allowed tool names. */
    public static @NonNull VetoResponse enforce(
            @NonNull VetoResponse response, @NonNull Set<@NonNull String> allowedToolNames) {
        validateCalls(response, allowedToolNames);
        validateCitationFormatting(response);
        var message = response.message();
        if (response.calls() == null && (message == null || message.isBlank()))
            throw new ModelSchemaException("message required (no native tool calls to execute)");
        return response;
    }

    private static void validateCalls(
            @NonNull VetoResponse response, @NonNull Set<@NonNull String> allowedToolNames) {
        var calls = response.calls();
        if (calls != null) {
            if (calls.isEmpty())
                throw new ModelSchemaException("calls must be non-empty when present");
            for (var call : calls) {
                if (!allowedToolNames.isEmpty() && !allowedToolNames.contains(call.toolName())) {
                    throw new ModelSchemaException(
                            "calls[].tool_name must exactly name a catalog tool; '"
                                    + call.toolName()
                                    + "' is not in this turn's tool catalog");
                }
            }
        }
    }

    static void validateCitationFormatting(@NonNull VetoResponse response) {
        String message = response.message();
        String prose = message == null ? "" : CODE.matcher(message).replaceAll("");
        if (BARE_CITATION.matcher(prose).find())
            throw new ModelSchemaException(
                    "Bare [citation:id] markers cannot identify a source. Use [label](cite:id)"
                            + " in message and declare the same id in citations with sources"
                            + " containing an exact quote from the source. Omit message_index"
                            + " normally; the runtime locates the quote.");
        var linkedIds = collectLinkedIds(prose);
        var citations = response.citations();
        validateCitations(citations, linkedIds);
        if (message != null) {
            var ids = new HashSet<String>();
            if (citations != null) for (var citation : citations) ids.add(citation.id());
            for (var id : linkedIds) {
                if (!ids.contains(id))
                    throw new ModelSchemaException(
                            "A [label](cite:id) link requires a verified source declaration. Call answer_with_citations with message and citations containing exact source quotes, or answer in ordinary text without a cite: link. Handwritten links alone cannot create source metadata.");
            }
        }
    }

    private static @NonNull Set<@NonNull String> collectLinkedIds(@NonNull String prose) {
        var linkedIds = new HashSet<String>();
        var links = CITATION_LINK.matcher(prose);
        while (links.find()) {
            String id = links.group(1);
            if (id != null) linkedIds.add(id);
        }
        return linkedIds;
    }

    private static void validateCitations(
            List<VetoResponse.@NonNull Citation> citations,
            @NonNull Set<@NonNull String> linkedIds) {
        if (citations == null) return;
        if (citations.size() > 32)
            throw new ModelSchemaException("At most 32 citations are allowed");
        var ids = new HashSet<String>();
        for (var citation : citations) {
            if (!ids.add(citation.id()))
                throw new ModelSchemaException("Citations need unique ids");
            if (!linkedIds.contains(citation.id()))
                throw new ModelSchemaException(
                        "Each declared citation must be linked in message using [label](cite:"
                                + citation.id()
                                + "). Bare markers and code examples are not links. If this"
                                + " answer does not need source links, reply in ordinary text"
                                + " instead of calling answer_with_citations.");
        }
    }
}
