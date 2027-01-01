package top.focess.veto.secret;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.tool.ContextualInputSchemaSource;
import top.focess.veto.api.agent.tool.Doc;
import top.focess.veto.api.agent.tool.PreparedTool;
import top.focess.veto.api.agent.tool.Required;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.agent.tool.ToolDoc;
import top.focess.veto.api.agent.tool.ToolInputSchema;
import top.focess.veto.api.agent.tool.ToolPreparation;
import top.focess.veto.api.agent.tool.ToolResultFormat;
import top.focess.veto.api.agent.tool.ToolSecurity;
import top.focess.veto.api.credentials.VaultAccess;
import top.focess.veto.api.plugin.PluginHost;
import top.focess.veto.api.plugin.contract.JsonValue;

/** Imports exact source values selected by the plugin's local-model Agent. */
@ToolSecurity(
        capability = ToolCapability.PRIVILEGED,
        defaultDanger = Danger.SAFE,
        explicitSelectionOnly = true)
@ToolDoc(
        description =
                """
        Select one exact credential in numbered source lines.\
        """,
        behavior =
                """
        Resolve one contiguous selection from the numbered source and store its exact value.\
        """,
        whenToUse =
                """
        For each distinct credential in the current source, including public values.\
        """,
        whenNotToUse =
                """
        Do not import placeholders, credential references, or invented values.\
        """,
        resultContract =
                """
        Successful output is a cred_ identifier. Failure contains a diagnostic and stores no authorized reference.\
        """,
        errorsAndEdgeCases =
                """
        For whole lines omit both text fields. For a partial single line give the same exact text in both fields. \
        For multiple lines, a supplied startText must reach the first line's end, and a supplied endText must start \
        at the last line's beginning. Import repeated exact values once. Partial overlaps and gaps are invalid.\
        """,
        security =
                """
        Only the active Secret Agent may import. PRIVATE is the default; PUBLIC requests disclosure approval.\
        """,
        resultFormats = {ToolResultFormat.PLAINTEXT},
        examples = {
            "{\"startLine\":11,\"endLine\":13,\"visibility\":\"PRIVATE\",\"service\":\"signing\",\"label\":\"Private key\"}",
            "{\"startLine\":2,\"endLine\":2,\"startText\":\"AbC123!\",\"endText\":\"AbC123!\",\"visibility\":\"PUBLIC\",\"service\":\"database\",\"label\":\"Login\"}",
            "{\"startLine\":0,\"endLine\":0,\"visibility\":\"PRIVATE\",\"service\":\"database\",\"label\":\"Login\"}"
        },
        returnExamples = {
            "cred_example_private",
            "cred_example_public",
            "Invalid arguments for import_credential: parameter 'endLine' is below its minimum; parameter 'startLine' is below its minimum"
        })
public final class ImportCredentialTool extends PreparedTool<ImportCredentialTool.Args> {
    private final @NonNull SecretAgent agent;
    private final @NonNull VaultAccess vault;

    ImportCredentialTool(@NonNull SecretAgent agent, @NonNull VaultAccess vault) {
        this.agent = agent;
        this.vault = vault;
    }

    @Override
    public @NonNull String getName() {
        return "import_credential";
    }

    @Override
    public @NonNull Class<Args> getArgsClass() {
        return Args.class;
    }

    @Override
    public @NonNull ToolPreparation prepare(
            @NonNull Args args, PluginHost.@NonNull Invocation invocation) {
        return new ToolPreparation(
                agent.prepareImport(invocation, args), new JsonValue.ObjectValue(Map.of()));
    }

    @Override
    public @NonNull String execute(@NonNull Args args) {
        Map<@NonNull String, @NonNull Object> arguments = new LinkedHashMap<>();
        arguments.put("startLine", args.startLine());
        arguments.put("endLine", args.endLine());
        var startText = args.startText();
        if (startText != null) arguments.put("startText", startText);
        var endText = args.endText();
        if (endText != null) arguments.put("endText", endText);
        var visibility = args.visibility();
        var service = args.service();
        var label = args.label();
        if (visibility != null) arguments.put("visibility", visibility.name());
        if (service != null) arguments.put("service", service);
        if (label != null) arguments.put("label", label);
        return agent.importValue(vault.open(arguments), args);
    }

    /** Whether the primary model may read the imported value. */
    public enum Visibility {
        PRIVATE,
        PUBLIC
    }

    /** One closed object keeps the native selector available without requiring metadata. */
    public static final class SelectionSchema implements ContextualInputSchemaSource {
        /** The frozen locator selects text only. Retention is chosen by the owner. */
        @Override
        public @NonNull JsonNode schema(@NonNull Context context) {
            var schema = JsonNodeFactory.instance.objectNode().put("type", "object");
            schema.put("additionalProperties", false);
            schema.putArray("required").add("startLine").add("endLine");
            var properties = schema.putObject("properties");
            properties.putObject("startLine").put("type", "integer").put("minimum", 1);
            properties.putObject("endLine").put("type", "integer").put("minimum", 1);
            properties.putObject("startText").put("type", "string").put("minLength", 1);
            properties.putObject("endText").put("type", "string").put("minLength", 1);
            return schema;
        }

        @Override
        public @NonNull JsonNode schema() {
            var schema = JsonNodeFactory.instance.objectNode().put("type", "object");
            schema.put("additionalProperties", false);
            schema.putArray("required").add("startLine").add("endLine");
            var properties = schema.putObject("properties");
            for (var field : Args.class.getRecordComponents()) {
                var property = properties.putObject(field.getName());
                var doc = Objects.requireNonNull(field.getAnnotation(Doc.class));
                property.put("description", doc.value());
                if (field.getType() == int.class) {
                    property.put("type", "integer").put("minimum", 1);
                } else {
                    property.put("type", "string").put("minLength", 1);
                    if (field.getType() == Visibility.class)
                        property.putArray("enum")
                                .add(Visibility.PRIVATE.name())
                                .add(Visibility.PUBLIC.name());
                }
            }
            return schema;
        }
    }

    /** One source selection and nonsecret descriptive metadata. */
    @ToolInputSchema(SelectionSchema.class)
    public record Args(
            @Required @Doc("First line of the selection, numbered from one.") int startLine,
            @Required @Doc("Last line of the selection, inclusive.") int endLine,
            @Doc("Exact selected text on the first line. Omit when that whole line is selected.")
                    String startText,
            @Doc("Exact selected text on the last line. Omit when that whole line is selected.")
                    String endText,
            @Doc("PRIVATE hides the value from the main model; PUBLIC requires host approval.")
                    Visibility visibility,
            @Doc("Nonsecret service name, up to 80 characters.") String service,
            @Doc("Nonsecret purpose, up to 80 characters.") String label) {}
}
