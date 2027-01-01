package top.focess.veto.secret.references;

import java.util.LinkedHashSet;
import java.util.Set;
import java.util.regex.Pattern;
import org.jspecify.annotations.NonNull;

/** Publication-only masking. These matches never create a vault entry or authorize a read. */
final class CredentialRules {
    private static final @NonNull Pattern PRIVATE_KEY =
            Pattern.compile(
                    "-----BEGIN ([A-Z0-9 ]{0,64}PRIVATE KEY(?: BLOCK)?)-----"
                            + "[\\s\\S]+?-----END \\1-----");
    private static final @NonNull Pattern AUTHORIZATION =
            Pattern.compile(
                    "(?im)(?:^\\h*Bearer|\\bAuthorization[\"']?\\h*:\\h*[\"']?(?:Basic|Bearer))\\h+"
                            + "([a-z0-9._~+/=-]+)");
    private static final @NonNull String CREDENTIAL =
            "(?:api[ _-]?key|(?:access|auth|backup|recovery|refresh|session)[ _-]?token|"
                    + "client[ _-]?secret|secret[ _-]?key|password|passwd)";
    private static final @NonNull Pattern FIELD =
            Pattern.compile(
                    "(?i)(?<![a-z0-9])(?:"
                            + "(?:"
                            + CREDENTIAL
                            + "|(?<![_-])token)[\"']?\\h*[:=]\\h*"
                            // Prose requires a specific label and a quoted value.
                            + "|"
                            + CREDENTIAL
                            + "\\h+(?:is\\h+)?(?=[\"']))"
                            + "(?:\"((?:[^\"\\\\\\r\\n]++|\\\\.)++)\""
                            + "|'((?:[^'\\\\\\r\\n]++|\\\\.)++)'"
                            + "|([^\\s\"',;&}\\]]++))");

    private static final @NonNull Pattern OPAQUE =
            Pattern.compile("(?<![a-zA-Z0-9_-])[a-zA-Z0-9_-]{28,}+(?![a-zA-Z0-9_-])");
    private static final @NonNull Pattern HEX = Pattern.compile("[a-fA-F0-9]+");

    private CredentialRules() {}

    private static boolean suspicious(@NonNull String token) {
        if (HEX.matcher(token).matches()) return false;
        return token.chars().anyMatch(Character::isLowerCase)
                && token.chars().anyMatch(Character::isUpperCase)
                && token.chars().anyMatch(Character::isDigit)
                && token.chars().distinct().limit(12).count() == 12;
    }

    static @NonNull Set<@NonNull String> find(@NonNull String source) {
        Set<@NonNull String> values = new LinkedHashSet<>();
        var keys = PRIVATE_KEY.matcher(source);
        while (keys.find()) values.add(source.substring(keys.start(), keys.end()));
        var headers = AUTHORIZATION.matcher(source);
        while (headers.find()) values.add(source.substring(headers.start(1), headers.end(1)));
        var fields = FIELD.matcher(source);
        while (fields.find()) {
            int group = fields.start(1) >= 0 ? 1 : fields.start(2) >= 0 ? 2 : 3;
            values.add(source.substring(fields.start(group), fields.end(group)));
        }
        var tokens = OPAQUE.matcher(source);
        while (tokens.find()) {
            var token = source.substring(tokens.start(), tokens.end());
            if (suspicious(token)) values.add(token);
        }
        return values;
    }
}
