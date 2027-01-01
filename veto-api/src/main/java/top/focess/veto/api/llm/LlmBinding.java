package top.focess.veto.api.llm;

import org.jspecify.annotations.NonNull;

/**
 * Host-selected provider/model configuration and a credential reference.
 *
 * @param provider provider family
 * @param model provider-specific model identifier
 * @param credentialKey opaque host credential reference, not secret material
 * @param options generation limits and sampling options
 * @param baseUrl provider endpoint (HTTP URL or LOCAL model file path); {@code null} selects the
 *     provider default
 */
public record LlmBinding(
        @NonNull ProviderType provider,
        @NonNull String model,
        @NonNull String credentialKey,
        @NonNull LlmOptions options,
        String baseUrl) {
    public LlmBinding {
        if (options.localNative() && provider != ProviderType.LOCAL)
            throw new IllegalArgumentException("Native prompt ownership requires a local model");
    }
}
