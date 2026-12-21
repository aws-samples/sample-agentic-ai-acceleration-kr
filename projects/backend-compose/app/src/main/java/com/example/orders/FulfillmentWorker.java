package com.example.orders;

import java.time.Duration;
import java.time.Instant;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.ConsumerRecords;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.serialization.StringDeserializer;
import redis.clients.jedis.JedisPooled;
import software.amazon.awssdk.services.dynamodb.model.AttributeValue;
import software.amazon.awssdk.services.dynamodb.model.ConditionalCheckFailedException;

/** Consumes OrderPlaced from Kafka, marks the order FULFILLED in DynamoDB, notifies through SQS, refreshes the Redis cache. */
public final class FulfillmentWorker implements Runnable, AutoCloseable {
    private final Config c;
    private final Aws aws;
    private final JedisPooled redis;
    private final String queueUrl;
    private final KafkaConsumer<String, String> consumer;
    private final AtomicBoolean running = new AtomicBoolean(true);
    private final Thread thread;

    private final String workerId = UUID.randomUUID().toString();
    private final long claimMs;

    public FulfillmentWorker(Config c, Aws aws, JedisPooled redis, String queueUrl, String groupId) {
        this(c, aws, redis, queueUrl, groupId, 30_000);
    }

    FulfillmentWorker(Config c, Aws aws, JedisPooled redis, String queueUrl, String groupId, long claimMs) {
        this.claimMs = claimMs;
        this.c = c;
        this.aws = aws;
        this.redis = redis;
        this.queueUrl = queueUrl;
        Properties p = new Properties();
        p.put(ConsumerConfig.BOOTSTRAP_SERVERS_CONFIG, c.kafkaBootstrap());
        p.put(ConsumerConfig.GROUP_ID_CONFIG, groupId);
        p.put(ConsumerConfig.AUTO_OFFSET_RESET_CONFIG, "earliest");
        p.put(ConsumerConfig.ENABLE_AUTO_COMMIT_CONFIG, "false");
        p.put(ConsumerConfig.KEY_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class.getName());
        p.put(ConsumerConfig.VALUE_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class.getName());
        consumer = new KafkaConsumer<>(p);
        thread = new Thread(this, "fulfillment");
    }

    public FulfillmentWorker start() {
        thread.start();
        return this;
    }

    /**
     * Polls, handles the batch, then commits. If anything in the batch fails (an SQS, Redis, DynamoDB or commit error),
     * the thread does not die: it seeks back to the first offset of the batch on each partition, which needs no broker
     * call, and retries after a pause, so events are handled at least once.
     */
    @Override
    public void run() {
        consumer.subscribe(List.of(c.topic()));
        while (running.get()) {
            Map<TopicPartition, Long> batchStart = new HashMap<>();
            try {
                ConsumerRecords<String, String> records = consumer.poll(Duration.ofMillis(250));
                // poll() has moved every partition in the batch forward: remember where each one started before
                // handling anything, so a failure rewinds them all, not only the ones handled so far.
                for (TopicPartition tp : records.partitions()) {
                    batchStart.put(tp, records.records(tp).get(0).offset());
                }
                for (ConsumerRecord<String, String> rec : records) {
                    handle(rec.key());
                }
                consumer.commitSync();
            } catch (RuntimeException e) {
                System.err.println("fulfillment: " + e + "; retrying the batch");
                try {
                    var assigned = consumer.assignment(); // a partition lost in a rebalance is re-read by its new owner
                    batchStart.forEach((tp, offset) -> {
                        if (assigned.contains(tp)) {
                            consumer.seek(tp, offset);
                        }
                    });
                } catch (RuntimeException seekFailed) {
                    System.err.println("fulfillment: rewind failed: " + seekFailed);
                }
                try {
                    Thread.sleep(1000);
                } catch (InterruptedException ie) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
        consumer.close(Duration.ofSeconds(5));
    }

    /**
     * Marks the order FULFILLED, sends one notification, then records notifiedAt. A worker claims the notification
     * (claimedAt) in the same conditional update, so concurrent workers do not both send it: one that finds a fresh
     * claim by another worker retries later, and stops once notifiedAt is set. If the claiming worker fails before
     * notifiedAt is written, its claim expires after claimMs (30 s) and a retry sends the notification. So a notification is
     * never lost; it is sent twice only if a worker fails between sending and recording it, or stalls past claimMs.
     */
    void handle(String orderId) {
        long now = System.currentTimeMillis();
        var key = Map.of("orderId", AttributeValue.fromS(orderId));
        try {
            aws.ddb.updateItem(r -> r.tableName(c.table()).key(key)
                    .updateExpression("SET #s = :f, fulfilledAt = if_not_exists(fulfilledAt, :t), claimedAt = :now, claimedBy = :me")
                    .conditionExpression("#s = :p OR (#s = :f AND attribute_not_exists(notifiedAt)"
                            + " AND (attribute_not_exists(claimedAt) OR claimedAt < :stale OR claimedBy = :me))")
                    .expressionAttributeNames(Map.of("#s", "status"))
                    .expressionAttributeValues(Map.of(":f", AttributeValue.fromS("FULFILLED"), ":p", AttributeValue.fromS("PLACED"),
                            ":t", AttributeValue.fromS(Instant.ofEpochMilli(now).toString()),
                            ":now", AttributeValue.fromN(Long.toString(now)), ":stale", AttributeValue.fromN(Long.toString(now - claimMs)),
                            ":me", AttributeValue.fromS(workerId))));
        } catch (ConditionalCheckFailedException e) {
            var item = aws.ddb.getItem(r -> r.tableName(c.table()).key(key).consistentRead(true)).item();
            if (item == null || item.isEmpty() || item.containsKey("notifiedAt") || !"FULFILLED".equals(item.get("status").s())) {
                return; // already notified (a redelivered event must not notify twice), or not an order we know
            }
            throw new IllegalStateException("notification for " + orderId + " is being sent by another worker");
        }
        aws.sqs.sendMessage(r -> r.queueUrl(queueUrl).messageBody("{\"orderId\":\"" + orderId + "\",\"status\":\"FULFILLED\"}"));
        aws.ddb.updateItem(r -> r.tableName(c.table()).key(key)
                .updateExpression("SET notifiedAt = :t")
                .conditionExpression("attribute_exists(orderId)")
                .expressionAttributeValues(Map.of(":t", AttributeValue.fromS(Instant.now().toString()))));
        redis.setex(OrderService.statusKey(orderId), 3600, "FULFILLED");
    }

    boolean alive() {
        return thread.isAlive();
    }

    @Override
    public void close() throws InterruptedException {
        running.set(false);
        thread.join(10_000);
    }
}
