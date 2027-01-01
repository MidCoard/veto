package top.focess.veto.secret;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;
import org.jspecify.annotations.NonNull;

/** Resolves model-facing line selections against the original, unnumbered input. */
public final class SourceSelection {
    private static final @NonNull Pattern LINE_BREAK = Pattern.compile("\\r\\n|\\r|\\n");

    private SourceSelection() {}

    private record Line(int start, int end) {}

    public static @NonNull String numbered(@NonNull String source) {
        var lines = lines(source);
        var result = new StringBuilder(source.length());
        for (int i = 0; i < lines.size(); i++) {
            if (i > 0) result.append(source, lines.get(i - 1).end(), lines.get(i).start());
            var line = lines.get(i);
            result.append(i + 1).append(" | ").append(source, line.start(), line.end());
        }
        return result.toString();
    }

    public static @NonNull String resolve(
            @NonNull String source, int startLine, int endLine, String startText, String endText) {
        return locate(source, startLine, endLine, startText, endText).value();
    }

    record Selection(@NonNull String value, int startColumn, int endColumn) {}

    static @NonNull Selection locate(
            @NonNull String source, int startLine, int endLine, String startText, String endText) {
        var lines = lines(source);
        if (startLine < 1 || endLine < startLine || endLine > lines.size()) {
            throw new IllegalArgumentException("Credential selection has invalid line numbers");
        }
        var first = lines.get(startLine - 1);
        var last = lines.get(endLine - 1);
        int start = first.start();
        int end = last.end();
        if (startLine == endLine && (startText != null || endText != null)) {
            if (startText == null || startText.isEmpty() || !startText.equals(endText)) {
                throw new IllegalArgumentException(
                        "A partial single line requires identical text fields");
            }
            var line = source.substring(start, end);
            int offset = line.indexOf(startText);
            if (offset < 0)
                throw new IllegalArgumentException("Credential selection is absent from its line");
            for (int at = offset; at >= 0; ) {
                int next = line.indexOf(startText, at + 1);
                if (next >= 0 && next < at + startText.length())
                    throw new IllegalArgumentException("Credential occurrences overlap partially");
                at = next;
            }
            start += offset;
            end = start + startText.length();
        } else {
            if (startText != null) {
                if (startText.isEmpty()
                        || !source.substring(first.start(), first.end()).endsWith(startText)) {
                    throw new IllegalArgumentException(
                            "Selected first-line text must reach the line end");
                }
                start = first.end() - startText.length();
            }
            if (endText != null) {
                if (endText.isEmpty()
                        || !source.substring(last.start(), last.end()).startsWith(endText)) {
                    throw new IllegalArgumentException(
                            "Selected last-line text must begin at the line start");
                }
                end = last.start() + endText.length();
            }
        }
        if (start >= end || source.substring(start, end).isBlank()) {
            throw new IllegalArgumentException("Credential selection has no value");
        }
        return new Selection(
                source.substring(start, end),
                source.codePointCount(first.start(), start) + 1,
                source.codePointCount(last.start(), end));
    }

    private static @NonNull List<@NonNull Line> lines(@NonNull String source) {
        List<@NonNull Line> result = new ArrayList<>();
        var matcher = LINE_BREAK.matcher(source);
        int start = 0;
        while (matcher.find()) {
            result.add(new Line(start, matcher.start()));
            start = matcher.end();
        }
        result.add(new Line(start, source.length()));
        return result;
    }
}
