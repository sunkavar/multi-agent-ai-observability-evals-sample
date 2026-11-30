package vegaseats.pricing;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.net.URI;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import software.amazon.awssdk.http.urlconnection.UrlConnectionHttpClient;
import software.amazon.awssdk.services.dynamodb.DynamoDbClient;
import software.amazon.awssdk.services.dynamodb.model.AttributeValue;
import software.amazon.awssdk.services.dynamodb.model.BatchGetItemRequest;
import software.amazon.awssdk.services.dynamodb.model.BatchGetItemResponse;
import software.amazon.awssdk.services.dynamodb.model.KeysAndAttributes;

/** Price tier and typical check per restaurant, read from the restaurants table and cached in process. */
final class PriceStore {
    private static final Logger log = LoggerFactory.getLogger(PriceStore.class);
    private static final Duration CACHE_TTL = Duration.ofMinutes(5);
    private static final int MAX_RETRIES = 5;
    // The restaurant table has a few hundred rows; the cap only matters if callers send many unknown IDs.
    private static final int MAX_CACHE_ENTRIES = 10_000;

    /** One restaurant's prices; both values are null when the restaurant is unknown. */
    record Price(boolean found, Integer price_level, Integer avg_check_usd, String as_of) {}

    private record Cached(Integer priceLevel, Integer avgCheck, boolean found, Instant fetchedAt) {}

    private final String tableName = System.getenv("TABLE_NAME");
    private final DynamoDbClient dynamodb;
    private final Map<String, Cached> cache = new ConcurrentHashMap<>();

    PriceStore() {
        if (tableName == null || tableName.isEmpty()) {
            throw new IllegalStateException("TABLE_NAME is required");
        }
        var builder = DynamoDbClient.builder().httpClient(UrlConnectionHttpClient.create());
        String endpoint = System.getenv("DYNAMODB_ENDPOINT");
        if (endpoint != null && !endpoint.isEmpty()) {
            builder.endpointOverride(URI.create(endpoint));
        }
        this.dynamodb = builder.build();
    }

    Map<String, Price> pricesFor(List<String> placeIds) {
        Instant now = Instant.now();
        // Answer from a per-request snapshot: another request's eviction can clear the shared cache at any time.
        Map<String, Cached> snapshot = new LinkedHashMap<>();
        List<String> missing = new ArrayList<>();
        for (String id : new LinkedHashSet<>(placeIds)) {
            Cached cached = cache.get(id);
            if (cached == null || cached.fetchedAt().plus(CACHE_TTL).isBefore(now)) {
                missing.add(id);
            } else {
                snapshot.put(id, cached);
            }
        }
        if (!missing.isEmpty()) {
            snapshot.putAll(load(missing, now));
        }

        Map<String, Price> results = new LinkedHashMap<>();
        for (String id : placeIds) {
            Cached cached = snapshot.get(id);
            if (cached == null || !cached.found()) {
                results.put(id, new Price(false, null, null, now.toString()));
            } else {
                results.put(id, new Price(true, cached.priceLevel(), cached.avgCheck(), cached.fetchedAt().toString()));
            }
        }
        return results;
    }

    /** Loads the given IDs from the table, caches them and returns what was loaded (unknown IDs as not found). */
    private Map<String, Cached> load(List<String> ids, Instant now) {
        List<Map<String, AttributeValue>> keys = ids.stream()
                .map(id -> Map.of("place_id", AttributeValue.fromS(id))).toList();
        Map<String, KeysAndAttributes> request = Map.of(tableName, KeysAndAttributes.builder()
                .keys(keys).projectionExpression("place_id, price_level, avg_check_usd").build());
        Map<String, Cached> loaded = new LinkedHashMap<>();
        for (String id : ids) {
            loaded.put(id, new Cached(null, null, false, now));
        }
        int attempt = 0;
        while (request != null && !request.isEmpty()) {
            BatchGetItemResponse response = dynamodb.batchGetItem(BatchGetItemRequest.builder().requestItems(request).build());
            for (var item : response.responses().getOrDefault(tableName, List.of())) {
                Integer priceLevel = intOf(item, "price_level");
                Integer avgCheck = intOf(item, "avg_check_usd");
                loaded.put(item.get("place_id").s(), new Cached(priceLevel, avgCheck,
                        priceLevel != null && avgCheck != null, now));
            }
            request = response.hasUnprocessedKeys() && !response.unprocessedKeys().isEmpty()
                    ? response.unprocessedKeys() : null;
            if (request != null) {
                attempt++;
                if (attempt > MAX_RETRIES) {
                    throw new IllegalStateException("BatchGetItem still has unprocessed keys after retries");
                }
                backoff(attempt);
            }
        }
        cache.putAll(loaded);
        if (cache.size() > MAX_CACHE_ENTRIES) {
            evict(now);
        }
        return loaded;
    }

    /** Drops expired entries; if that is not enough (many distinct unknown IDs), starts the cache over. */
    private void evict(Instant now) {
        cache.values().removeIf(c -> c.fetchedAt().plus(CACHE_TTL).isBefore(now));
        if (cache.size() > MAX_CACHE_ENTRIES) {
            cache.clear();
        }
    }

    /** A DynamoDB number as a whole number (decimals like "12.5" are rounded); null when missing or not a number. */
    private static Integer intOf(Map<String, AttributeValue> item, String name) {
        AttributeValue value = item.get(name);
        if (value == null || value.n() == null) {
            return null;
        }
        try {
            return new BigDecimal(value.n()).setScale(0, RoundingMode.HALF_UP).intValueExact();
        } catch (ArithmeticException | NumberFormatException e) {
            log.warn("ignoring {}={} (not a whole-number price)", name, value.n());
            return null;
        }
    }

    /** Exponential backoff with jitter before retrying throttled keys. */
    private static void backoff(int attempt) {
        long millis = (long) (Math.min(Math.pow(2, attempt) * 50, 1000) * (0.5 + Math.random()));
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
