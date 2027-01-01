package top.focess.veto.agent;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import top.focess.veto.agent.tool.ToolEngine;
import top.focess.veto.api.agent.tool.ToolDocumentation;
import top.focess.veto.api.llm.LlmClient;
import top.focess.veto.api.llm.LlmOptions;
import top.focess.veto.api.llm.ProviderType;
import top.focess.veto.api.llm.ResolvedRequest;
import top.focess.veto.api.llm.ResponseContract;
import top.focess.veto.api.llm.ToolDefinition;
import top.focess.veto.api.llm.VetoRequest;
import top.focess.veto.api.llm.VetoResponse;
import top.focess.veto.api.llm.exceptions.ModelSchemaException;
import top.focess.veto.llm.provider.AbstractLlmProvider;
import top.focess.veto.observability.AuditLogger;

class LocalToolStopTest {
    @Test
    void explicitStopSurvivesNormalizationAndAgentValidation() {
        var mapper = new ObjectMapper();
        var validation = new ModelResponseValidation(mock(ToolEngine.class), mapper);
        var provider =
                new AbstractLlmProvider(mapper, mock(AuditLogger.class)) {
                    @Override
                    public boolean supports(@NonNull ProviderType type) {
                        return type == ProviderType.LOCAL;
                    }

                    @Override
                    public String defaultBaseUrl() {
                        return null;
                    }

                    @Override
                    protected @NonNull String providerName() {
                        return "local";
                    }

                    @Override
                    protected LlmClient.@NonNull RawCompletion invoke(
                            @NonNull ResolvedRequest request) {
                        return new LlmClient.RawCompletion("test", "");
                    }
                };
        var local = request(ProviderType.LOCAL);
        var stop = provider.execute(new ResolvedRequest(local, "test.gguf", ""));
        assertEquals("", stop.message());
        validation.validateBase(stop, Set.of("scan"));
        validation.validateResponseMode(stop, local);
        var missing = new VetoResponse(null, null, null);
        assertThrows(
                ModelSchemaException.class, () -> validation.validateResponseMode(missing, local));
        var remote = request(ProviderType.OPENAI);
        assertThrows(
                ModelSchemaException.class, () -> validation.validateResponseMode(stop, remote));
    }

    private static @NonNull VetoRequest request(@NonNull ProviderType type) {
        var tool =
                new ToolDefinition(
                        "scan",
                        "Scan input",
                        Map.of("type", "object"),
                        List.of(),
                        ToolDocumentation.empty(),
                        List.of(),
                        List.of());
        return new VetoRequest(
                "system",
                "hello",
                List.of(tool),
                type,
                "test",
                "",
                LlmOptions.defaults(),
                List.of(),
                null,
                true,
                ResponseContract.ordinary());
    }
}
