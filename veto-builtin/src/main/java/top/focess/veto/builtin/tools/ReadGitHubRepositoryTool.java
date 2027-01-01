package top.focess.veto.builtin.tools;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.agent.capability.NetworkEgressCapability;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.tool.*;

/**
 * {@code read_github_repository} - read GitHub repository information using a protected credential.
 */
@ToolSecurity(capability = ToolCapability.NETWORK_EGRESS, defaultDanger = Danger.DANGEROUS)
@ToolDoc(
        description =
                """
                Read GitHub repository information using a protected credential.\
                """,
        behavior =
                """
                After authorization, GET api.github.com once; bounded response, no redirects.\
                """,
        whenToUse =
                """
                Use a GitHub credential reference or an unassigned reference approved for this GitHub request.\
                """,
        whenNotToUse =
                """
                Never send plaintext or arbitrary URLs. Do not use credentials assigned to other services.\
                """,
        resultContract =
                """
                Filtered JSON with id, private, full_name and optional description/default_branch. Plaintext \
                failures use INVALID_ARGUMENTS, CREDENTIAL_UNAVAILABLE, HTTP_ERROR, or FETCH_FAILED \
                without raw service bodies.\
                """,
        errorsAndEdgeCases =
                """
                Repository-name bounds fail before dispatch with INVALID_ARGUMENTS and field diagnostics; \
                the paired invalid sample retains its legacy wording. Wrong-owner credentials, timeouts and \
                oversized responses also fail safely.\
                """,
        security =
                """
                Each approval permits one use at api.github.com. Temporary references stay out of the vault.\
                """,
        resultFormats = {ToolResultFormat.JSON},
        returnExamples = {
            "{\"id\":12,\"private\":true,\"full_name\":\"example/project\"}",
            "{\"id\":1296269,\"private\":false,\"full_name\":\"octo-cat/hello-world\",\"description\":\"My first repository\",\"default_branch\":\"main\"}",
            "{\"id\":48151623,\"private\":false,\"full_name\":\"upstream-org/shared-library\",\"default_branch\":\"main\"}",
            "Invalid repository: the repository owner or name is invalid."
        },
        examples = {
            "{\"credentialRef\":\"cred_01234567-89ab-cdef-0123-456789abcdef\",\"repositoryOwner\":\"example\",\"repositoryName\":\"project\"}",
            "{\"credentialRef\":\"cred_01234567-89ab-cdef-0123-456789abcdef\",\"repositoryOwner\":\"octo-cat\",\"repositoryName\":\"hello-world\"}",
            "{\"credentialRef\":\"cred_01234567-89ab-cdef-0123-456789abcdef\",\"repositoryOwner\":\"upstream-org\",\"repositoryName\":\"shared-library\"}",
            "{\"credentialRef\":\"cred_01234567-89ab-cdef-0123-456789abcdef\",\"repositoryOwner\":\"bad owner\",\"repositoryName\":\"project\"}"
        })
public final class ReadGitHubRepositoryTool extends NetworkEgressTool<ReadGitHubRepositoryTool.Args>
        implements AutoCloseable {
    private final NetworkEgressCapability capability;
    private final @NonNull HttpClient client;

    /** Declaration-only instance; the host supplies the capability at execution time. */
    public ReadGitHubRepositoryTool() {
        this(null, newClient());
    }

    /** Creates an instance bound to the given host capability. */
    public ReadGitHubRepositoryTool(@NonNull NetworkEgressCapability capability) {
        this(capability, newClient());
    }

    /** Creates an instance with an explicit HTTP client. */
    public ReadGitHubRepositoryTool(
            NetworkEgressCapability capability, @NonNull HttpClient client) {
        this.capability = capability;
        this.client = client;
    }

    private static @NonNull HttpClient newClient() {
        return HttpClient.newBuilder()
                .connectTimeout(Duration.ofSeconds(10))
                .followRedirects(HttpClient.Redirect.NEVER)
                .build();
    }

    @Override
    public void close() {
        client.close();
    }

    /** Model-facing arguments of {@code read_github_repository}. */
    public record Args(
            @CredentialReference(service = "github")
                    @StringConstraint(pattern = CredentialReference.PATTERN)
                    @Doc(
                            "Pass the entire [SECRET_REF:...] marker or its cred_ or s_ ID. Never send plaintext.")
                    @NonNull String credentialRef,
            @StringConstraint(pattern = "^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
                    @Doc("GitHub repository owner login, not the credential owner.")
                    @NonNull String repositoryOwner,
            @StringConstraint(
                            pattern = "^[A-Za-z0-9_.-]{1,100}$",
                            forbidden = {".", ".."})
                    @Doc("Repository name, without a path or URL.")
                    @NonNull String repositoryName) {}

    @Override
    public @NonNull String getName() {
        return "read_github_repository";
    }

    @Override
    public @NonNull Class<Args> getArgsClass() {
        return Args.class;
    }

    @Override
    public @NonNull NetworkEgressCapability networkEgressCapability() {
        if (capability == null) throw new SecurityException("Host must supply tool capability");
        return capability;
    }

    @Override
    public @NonNull String execute(
            @NonNull Args args, @NonNull NetworkEgressCapability restricted) {
        var answer = new AtomicReference<String>();
        var status = new AtomicInteger();
        try (var lease = restricted.openCredential("credentialRef")) {
            lease.use(
                    value -> {
                        String secret = new String(value);
                        try {
                            var request =
                                    HttpRequest.newBuilder(
                                                    URI.create(
                                                            "https://api.github.com/repos/"
                                                                    + args.repositoryOwner()
                                                                    + "/"
                                                                    + args.repositoryName()))
                                            .timeout(Duration.ofSeconds(15))
                                            .header("Accept", "application/vnd.github+json")
                                            .header("X-GitHub-Api-Version", "2022-11-28")
                                            .header("Authorization", "Bearer " + secret)
                                            .GET()
                                            .build();
                            var response =
                                    Objects.requireNonNull(
                                            client.send(
                                                    request,
                                                    HttpResponse.BodyHandlers.limiting(
                                                            HttpResponse.BodyHandlers.ofByteArray(),
                                                            1_048_576)),
                                            "HttpClient.send returned null");
                            if (response.statusCode() != 200) {
                                status.set(response.statusCode());
                                return;
                            }
                            byte[] bytes = response.body();
                            if (bytes == null || bytes.length > 1_048_576)
                                throw new IllegalArgumentException("Invalid response size");
                            var mapper = new ObjectMapper();
                            var body = mapper.readTree(bytes);
                            if (body == null
                                    || !body.isObject()
                                    || !body.path("id").isIntegralNumber()
                                    || !body.path("full_name").isTextual()
                                    || !body.path("private").isBoolean())
                                throw new IllegalArgumentException("Invalid repository response");
                            Map<String, Object> safe = new LinkedHashMap<>();
                            safe.put("id", body.path("id").longValue());
                            safe.put("private", body.path("private").booleanValue());
                            for (String field :
                                    new String[] {"full_name", "description", "default_branch"})
                                if (body.path(field).isTextual())
                                    safe.put(
                                            field,
                                            body.path(field)
                                                    .asText()
                                                    .replace(secret, "[REDACTED_CREDENTIAL]"));
                            answer.set(mapper.writeValueAsString(safe));
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                        } catch (Exception failure) {
                            /* Never expose response bodies, credentials or exception details. */
                        }
                    });
        } catch (RuntimeException failure) {
            return ToolErrors.failure(
                    ToolErrorCode.NETWORK.CREDENTIAL_UNAVAILABLE,
                    "Credential unavailable: the credential is unavailable for this operation.");
        }
        if (status.get() != 0)
            return ToolErrors.failure(
                    ToolErrorCode.NETWORK.HTTP_ERROR,
                    "GitHub HTTP error: the repository request returned HTTP "
                            + status.get()
                            + ".");
        var result = answer.get();
        return result == null
                ? ToolErrors.failure(
                        ToolErrorCode.NETWORK.FETCH_FAILED,
                        "Authenticated read failed: the repository information could not be read.")
                : result;
    }
}
