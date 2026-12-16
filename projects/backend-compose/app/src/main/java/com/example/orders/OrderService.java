package com.example.orders;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.ProducerRecord;
import redis.clients.jedis.JedisPooled;
import redis.clients.jedis.params.SetParams;
import software.amazon.awssdk.core.sync.RequestBody;
import software.amazon.awssdk.services.dynamodb.model.AttributeValue;

/**
 * Order intake: Redis for idempotency and a read cache, DynamoDB as the system of record, S3 for receipts, Kafka for the
 * OrderPlaced event that {@link FulfillmentWorker} consumes.
 */
public final class OrderService {
    static final ObjectMapper JSON = new ObjectMapper();
    private final Config c;
    private final Aws aws;
    private final JedisPooled redis;
    private final KafkaProducer<String, String> producer;

    public OrderService(Config c, Aws aws, JedisPooled redis, KafkaProducer<String, String> producer) {
        this.c = c;
        this.aws = aws;
        this.redis = redis;
        this.producer = producer;
    }

    public record Placed(String orderId, boolean duplicate) {}

    public Placed place(String customerId, String sku, int quantity, String idempotencyKey) throws Exception {
        if (customerId == null || customerId.isBlank() || sku == null || sku.isBlank() || quantity < 1 || quantity > 1000) {
            throw new IllegalArgumentException("customerId, sku and quantity 1..1000 are required");
        }
        String orderId = UUID.randomUUID().toString();
        String key = idempotencyKey == null ? null : "idem:" + idempotencyKey;
        while (key != null && redis.set(key, orderId, SetParams.setParams().nx().ex(3600)) == null) {
            // A request with this key placed (or is still placing) the order: return the same order. If that request
            // failed and released the key in between, claim it again.
            String existing = redis.get(key);
            if (existing != null) {
                return new Placed(existing, true);
            }
        }
        try {
            write(orderId, customerId, sku, quantity);
        } catch (Exception e) {
            // Free the key so a retry places the order again, instead of answering duplicate=true for one that never
            // completed. Only this request's own claim is deleted. Rows written before the failure stay behind as
            // PLACED. If the Kafka send failed ambiguously (a timeout after the broker stored the event), the event
            // exists and a retry creates a second order: a real service would publish through an outbox or derive the
            // order id from the key.
            if (key != null) {
                try {
                    redis.eval(RELEASE, List.of(key), List.of(orderId));
                } catch (RuntimeException releaseFailed) {
                    e.addSuppressed(releaseFailed); // the key expires after an hour; report the original failure
                }
            }
            throw e;
        }
        return new Placed(orderId, false);
    }

    private static final String RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0";

    private void write(String orderId, String customerId, String sku, int quantity) throws Exception {
        String now = Instant.now().toString();
        aws.ddb.putItem(r -> r.tableName(c.table()).conditionExpression("attribute_not_exists(orderId)").item(Map.of(
                "orderId", s(orderId), "customerId", s(customerId), "sku", s(sku),
                "quantity", AttributeValue.fromN(Integer.toString(quantity)), "status", s("PLACED"), "createdAt", s(now))));
        Map<String, Object> receipt = new LinkedHashMap<>();
        receipt.put("orderId", orderId);
        receipt.put("customerId", customerId);
        receipt.put("sku", sku);
        receipt.put("quantity", quantity);
        receipt.put("createdAt", now);
        aws.s3.putObject(r -> r.bucket(c.bucket()).key(receiptKey(orderId)).contentType("application/json"),
                RequestBody.fromString(JSON.writeValueAsString(receipt)));
        redis.setex(statusKey(orderId), 3600, "PLACED");
        producer.send(new ProducerRecord<>(c.topic(), orderId, JSON.writeValueAsString(receipt))).get();
    }

    /** Status from the Redis cache, falling back to DynamoDB. */
    public Optional<String> status(String orderId) {
        String cached = redis.get(statusKey(orderId));
        if (cached != null) {
            return Optional.of(cached);
        }
        var item = aws.ddb.getItem(r -> r.tableName(c.table()).key(Map.of("orderId", s(orderId))).consistentRead(true)).item();
        return item == null || item.isEmpty() ? Optional.empty() : Optional.of(item.get("status").s());
    }

    static String receiptKey(String orderId) {
        return "receipts/" + orderId + ".json";
    }

    static String statusKey(String orderId) {
        return "order:" + orderId + ":status";
    }

    static AttributeValue s(String v) {
        return AttributeValue.fromS(v);
    }
}
