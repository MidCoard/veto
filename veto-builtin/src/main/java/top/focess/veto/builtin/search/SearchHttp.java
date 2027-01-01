package top.focess.veto.builtin.search;

import java.net.http.HttpClient;
import java.net.http.HttpResponse;
import java.time.Duration;
import org.jspecify.annotations.NonNull;
import top.focess.veto.api.http.WebProxySelector;

/** Provider transports share proxy routing and a hard limit on bytes received per response. */
final class SearchHttp {
    static final int MAX_BYTES = 4 * 1024 * 1024;

    private SearchHttp() {}

    static @NonNull HttpClient client(HttpClient.@NonNull Redirect redirects) {
        var builder =
                HttpClient.newBuilder()
                        .connectTimeout(Duration.ofSeconds(15))
                        .followRedirects(redirects);
        var proxy = WebProxySelector.fromEnvironment(System.getenv());
        if (proxy != null) builder.proxy(proxy);
        return builder.build();
    }

    static HttpResponse.@NonNull BodyHandler<@NonNull String> body() {
        return HttpResponse.BodyHandlers.limiting(HttpResponse.BodyHandlers.ofString(), MAX_BYTES);
    }
}
