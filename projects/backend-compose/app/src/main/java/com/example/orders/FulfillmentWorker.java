package com.example.orders;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicBoolean;
import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.KafkaConsumer;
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

    public FulfillmentWorker(Config c, Aws aws, JedisPooled redis, String queueUrl, String groupId) {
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

    @Override
    public void run() {
        consumer.subscribe(List.of(c.topic()));
        while (running.get()) {
            for (ConsumerRecord<String, String> rec : consumer.poll(Duration.ofMillis(250))) {
                handle(rec.key());
            }
            consumer.commitSync();
        }
        consumer.close(Duration.ofSeconds(5));
    }

    void handle(String orderId) {
        try {
            aws.ddb.updateItem(r -> r.tableName(c.table()).key(Map.of("orderId", AttributeValue.fromS(orderId)))
                    .updateExpression("SET #s = :f, fulfilledAt = :t")
                    .conditionExpression("#s = :p")
                    .expressionAttributeNames(Map.of("#s", "status"))
                    .expressionAttributeValues(Map.of(":f", AttributeValue.fromS("FULFILLED"), ":p", AttributeValue.fromS("PLACED"),
                            ":t", AttributeValue.fromS(Instant.now().toString()))));
        } catch (ConditionalCheckFailedException e) {
            return; // already fulfilled: a redelivered event must not notify twice
        }
        aws.sqs.sendMessage(r -> r.queueUrl(queueUrl).messageBody("{\"orderId\":\"" + orderId + "\",\"status\":\"FULFILLED\"}"));
        redis.setex(OrderService.statusKey(orderId), 3600, "FULFILLED");
    }

    @Override
    public void close() throws InterruptedException {
        running.set(false);
        thread.join(10_000);
    }
}
