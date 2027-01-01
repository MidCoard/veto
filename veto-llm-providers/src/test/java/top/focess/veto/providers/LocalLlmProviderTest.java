package top.focess.veto.providers;

import static org.junit.jupiter.api.Assertions.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import top.focess.veto.api.agent.tool.ToolDocumentation;
import top.focess.veto.api.llm.LlmOptions;
import top.focess.veto.api.llm.LocalModelRuntime;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.ResponseContract;
import top.focess.veto.api.llm.ToolDefinition;
import top.focess.veto.api.llm.VetoRequest;
import top.focess.veto.api.llm.exceptions.ModelCapabilityException;
import top.focess.veto.api.llm.exceptions.ModelSchemaException;

class LocalLlmProviderTest {
    @Test
    void fileEndpointLoadsModelAndUsesOrdinaryChatTransportWithoutNetworkCredentials()
            throws Exception {
        var body = new AtomicReference<String>();
        var message = new AtomicReference<>("\"content\":\"hello\"");
        var finish = new AtomicReference<>("stop");
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(
                "/",
                exchange -> {
                    body.set(
                            new String(
                                    exchange.getRequestBody().readAllBytes(),
                                    StandardCharsets.UTF_8));
                    byte[] response =
                            ("{\"id\":\"local-1\",\"object\":\"chat.completion\",\"created\":1,"
                                            + "\"model\":\"example\",\"choices\":[{\"index\":0,\"finish_reason\":\""
                                            + finish.get()
                                            + "\",\"message\":{\"role\":\"assistant\","
                                            + message.get()
                                            + "}}]}")
                                    .getBytes(StandardCharsets.UTF_8);
                    exchange.getResponseHeaders().set("Content-Type", "application/json");
                    exchange.sendResponseHeaders(200, response.length);
                    try (var output = exchange.getResponseBody()) {
                        output.write(response);
                    }
                });
        server.start();
        var opens = new AtomicInteger();
        LocalModelRuntime runtime =
                (path, context) -> {
                    assertEquals("./models/example.gguf", path);
                    assertEquals(16384, context);
                    opens.incrementAndGet();
                    return "http://127.0.0.1:" + server.getAddress().getPort() + "/v1";
                };
        try (var clients = new LlmClientFactory(new ObjectMapper(), (source, data) -> "")) {
            new LlmClientRegistration(clients).registerBuilders();
            var provider = new LocalLlmProvider(clients, () -> runtime);
            var resolved =
                    provider.resolve(
                            request("./models/example.gguf", ""),
                            (request, endpoint) -> {
                                throw new AssertionError(
                                        "Local models must not resolve network credentials");
                            });
            assertEquals("", resolved.apiKey());
            assertEquals("hello", provider.complete(resolved).rawResponse());
            assertEquals(1, opens.get());
            var sent = new ObjectMapper().readTree(body.get());
            assertFalse(sent.has("chat_template_kwargs"));
            assertEquals("example", sent.path("model").asText());
            assertTrue(sent.path("messages").isArray());
            message.set("\"content\":\"\"");
            assertThrows(ModelCapabilityException.class, () -> provider.complete(resolved));
            var tool =
                    new ToolDefinition(
                            "local_action",
                            "Run a local action",
                            Map.of("type", "object"),
                            List.of(),
                            ToolDocumentation.empty(),
                            List.of(),
                            List.of());
            var nativeRequest =
                    provider.resolve(
                            request("./models/example.gguf", "", List.of(tool)),
                            (request, endpoint) -> resolved);
            assertEquals("", provider.complete(nativeRequest).rawResponse());
            var payload = new ObjectMapper().readTree(body.get());
            assertFalse(
                    payload.path("chat_template_kwargs").path("enable_thinking").asBoolean(true));
            finish.set("length");
            assertThrows(ModelSchemaException.class, () -> provider.complete(nativeRequest));
            finish.set("stop");
            message.set("\"content\":null");
            assertThrows(ModelCapabilityException.class, () -> provider.complete(nativeRequest));
            message.set("\"content\":\"\",\"refusal\":\"declined\"");
            assertThrows(ModelCapabilityException.class, () -> provider.complete(nativeRequest));
            assertThrows(
                    IllegalArgumentException.class,
                    () -> provider.resolve(request(null, ""), (request, endpoint) -> resolved));
            assertThrows(
                    IllegalArgumentException.class,
                    () ->
                            provider.resolve(
                                    request("./models/example.gguf", "vault-key"),
                                    (request, endpoint) -> resolved));
        } finally {
            server.stop(0);
        }
    }

    private static @NonNull VetoRequest request(String endpoint, @NonNull String credential) {
        return request(endpoint, credential, List.of());
    }

    private static @NonNull VetoRequest request(
            String endpoint,
            @NonNull String credential,
            @NonNull List<@NonNull ToolDefinition> tools) {
        return new VetoRequest(
                "system",
                "hello",
                tools,
                ProviderType.LOCAL,
                "example",
                credential,
                new LlmOptions(0.0, null, 512, null, 16384),
                List.of(),
                endpoint,
                true,
                ResponseContract.ordinary());
    }
}
