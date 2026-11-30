package vegaseats.pricing;

import io.javalin.Javalin;
import io.javalin.http.BadRequestResponse;
import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** pricing-svc: price tier and typical check for restaurants. */
public final class App {
    private static final Logger log = LoggerFactory.getLogger(App.class);
    private static final int MAX_IDS = 100;

    record BatchRequest(List<String> place_ids) {}

    public static void main(String[] args) {
        PriceStore store = new PriceStore();

        Javalin app = Javalin.create(config -> config.showJavalinBanner = false);
        app.before(RequestContext::apply);
        app.get("/prices/health", ctx -> ctx.json(Map.of("status", "ok")));
        app.post("/prices/batch", ctx -> {
            BatchRequest request;
            try {
                request = ctx.bodyAsClass(BatchRequest.class);
            } catch (RuntimeException e) {
                throw new BadRequestResponse("body must be JSON like {\"place_ids\": [\"...\"]}");
            }
            if (request.place_ids() == null) {
                throw new BadRequestResponse("place_ids is required");
            }
            if (request.place_ids().size() > MAX_IDS) {
                throw new BadRequestResponse("place_ids has at most " + MAX_IDS + " entries");
            }
            if (request.place_ids().stream().anyMatch(id -> id == null || id.isBlank())) {
                throw new BadRequestResponse("place_ids entries must be non-blank strings");
            }
            log.info("batch ids={}", request.place_ids().size());
            Map<String, PriceStore.Price> results = store.pricesFor(request.place_ids());
            ctx.json(Map.of("results", results));
        });
        app.start(8080);
    }
}
