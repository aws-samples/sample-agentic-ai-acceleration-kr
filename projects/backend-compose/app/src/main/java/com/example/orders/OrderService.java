package com.example.orders;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.LinkedHashMap;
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
        if (idempotencyKey != null) {
            String key = "idem:" + idempotencyKey;
            if (redis.set(key, orderId, SetParams.setParams().nx().ex(3600)) == null) {
                return new Placed(redis.get(key), true);
            }
        }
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
        return new Placed(orderId, false);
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
