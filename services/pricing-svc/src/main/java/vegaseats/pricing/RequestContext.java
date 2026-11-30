package vegaseats.pricing;

import io.javalin.http.Context;
import io.opentelemetry.api.trace.Span;
import java.util.Map;

/** Request context: tag the current span with the caller's user and session IDs. */
final class RequestContext {
    private static final Map<String, String> HEADERS =
            Map.of("x-vegaseats-user-id", "user.id", "x-vegaseats-session-id", "session.id");

    private RequestContext() {}

    static void apply(Context ctx) {
        // Without the ADOT agent (for example a plain local run) the API returns a no-op span.
        Span span = Span.current();
        HEADERS.forEach((header, attribute) -> {
            String value = ctx.header(header);
            if (value != null && !value.isEmpty()) {
                span.setAttribute(attribute, value);
            }
        });
    }
}
