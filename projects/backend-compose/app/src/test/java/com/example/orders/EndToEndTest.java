package com.example.orders;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.apache.kafka.clients.admin.Admin;
import org.apache.kafka.clients.admin.AdminClientConfig;
import org.apache.kafka.clients.admin.OffsetSpec;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.common.TopicPartition;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import software.amazon.awssdk.services.dynamodb.model.AttributeValue;
import software.amazon.awssdk.services.dynamodb.model.ConditionalCheckFailedException;
import software.amazon.awssdk.services.dynamodb.model.DynamoDbException;
import software.amazon.awssdk.services.s3.model.NoSuchBucketException;
import software.amazon.awssdk.services.s3.model.NoSuchKeyException;
import software.amazon.awssdk.services.sqs.model.Message;
import software.amazon.awssdk.services.sqs.model.QueueDoesNotExistException;

/**
 * End to end against the compose stack: HTTP -> Redis + DynamoDB + S3 -> Kafka -> worker -> DynamoDB + SQS + Redis.
 * Refuses to run unless STS says the account is the emulator's 000000000000, so a misconfigured environment can never
 * create resources in a real AWS account.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class EndToEndTest {
    static Main app;
    static HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

    @BeforeAll
    static void start() throws Exception {
        Config c = Config.fromEnv();
        if (c.awsEndpoint() == null) {
            throw new IllegalStateException("AWS_ENDPOINT_URL is not set; refusing to run against real AWS");
        }
        String account = new Aws(c).sts.getCallerIdentity().account();
        if (!"000000000000".equals(account)) {
            throw new IllegalStateException("STS account is " + account + ", not the AWS Emulator; refusing to run");
        }
        app = new Main(c, 0);
    }

    @AfterAll
    static void stop() throws Exception {
        if (app != null) {
            app.close();
        }
    }

    static HttpResponse<String> post(String body, String idemKey) throws Exception {
        var b = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + app.port() + "/orders"))
                .header("Content-Type", "application/json").POST(HttpRequest.BodyPublishers.ofString(body));
        if (idemKey != null) {
            b.header("Idempotency-Key", idemKey);
        }
        return http.send(b.build(), HttpResponse.BodyHandlers.ofString());
    }

    static String placeOrder(String customer, String idemKey) throws Exception {
        var r = post("{\"customerId\":\"" + customer + "\",\"sku\":\"SKU-1\",\"quantity\":2}", idemKey);
        assertTrue(r.statusCode() == 201 || r.statusCode() == 200, r.body());
        return OrderService.JSON.readTree(r.body()).get("orderId").asText();
    }

    static String awaitStatus(String orderId, String want, Duration limit) throws Exception {
        long end = System.nanoTime() + limit.toNanos();
        String last = null;
        while (System.nanoTime() < end) {
            var r = http.send(HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + app.port() + "/orders/" + orderId)).build(),
                    HttpResponse.BodyHandlers.ofString());
            if (r.statusCode() == 200) {
                last = OrderService.JSON.readTree(r.body()).get("status").asText();
                if (want.equals(last)) {
                    return last;
                }
            }
            Thread.sleep(100);
        }
        return last;
    }

    /** Receives and deletes notifications until one receive (1 s long poll) comes back empty, or the limit passes. */
    static List<Message> drainNotifications(Duration limit) {
        List<Message> all = new ArrayList<>();
        long end = System.nanoTime() + limit.toNanos();
        while (System.nanoTime() < end) {
            var msgs = app.aws.sqs.receiveMessage(r -> r.queueUrl(app.queueUrl).maxNumberOfMessages(10).waitTimeSeconds(1)).messages();
            for (Message m : msgs) {
                app.aws.sqs.deleteMessage(r -> r.queueUrl(app.queueUrl).receiptHandle(m.receiptHandle()));
            }
            all.addAll(msgs);
            if (msgs.isEmpty()) {
                break;
            }
        }
        return all;
    }

    /** Waits until consumer group `group` has committed the end offset of every partition of the topic. */
    static void awaitCaughtUp(String group, Duration limit) throws Exception {
        awaitCaughtUp(app.config.topic(), group, limit);
    }

    static void awaitCaughtUp(String topic, String group, Duration limit) throws Exception {
        try (Admin admin = Admin.create(Map.of(AdminClientConfig.BOOTSTRAP_SERVERS_CONFIG, app.config.kafkaBootstrap()))) {
            var parts = admin.describeTopics(List.of(topic)).allTopicNames().get().get(topic).partitions().stream()
                    .map(pi -> new TopicPartition(topic, pi.partition())).toList();
            Map<TopicPartition, OffsetSpec> latest = new HashMap<>();
            parts.forEach(tp -> latest.put(tp, OffsetSpec.latest()));
            var ends = admin.listOffsets(latest).all().get();
            long deadline = System.nanoTime() + limit.toNanos();
            while (System.nanoTime() < deadline) {
                var committed = admin.listConsumerGroupOffsets(group).partitionsToOffsetAndMetadata().get();
                if (parts.stream().allMatch(tp -> committed.get(tp) != null && committed.get(tp).offset() >= ends.get(tp).offset())) {
                    return;
                }
                Thread.sleep(100);
            }
            throw new AssertionError("consumer group " + group + " did not catch up on " + topic + " within " + limit);
        }
    }

    @Test
    @Order(1)
    void orderFlowsThroughEveryService() throws Exception {
        drainNotifications(Duration.ofSeconds(2));
        String id = placeOrder("cust-e2e", null);
        assertEquals("FULFILLED", awaitStatus(id, "FULFILLED", Duration.ofSeconds(60)));

        var item = app.aws.ddb.getItem(r -> r.tableName(app.config.table()).key(Map.of("orderId", AttributeValue.fromS(id)))
                .consistentRead(true)).item();
        assertEquals("FULFILLED", item.get("status").s());
        assertEquals("2", item.get("quantity").n());
        assertTrue(item.containsKey("fulfilledAt"));

        String receipt = app.aws.s3.getObjectAsBytes(r -> r.bucket(app.config.bucket()).key(OrderService.receiptKey(id))).asUtf8String();
        JsonNode rj = OrderService.JSON.readTree(receipt);
        assertEquals(id, rj.get("orderId").asText());
        assertEquals("cust-e2e", rj.get("customerId").asText());

        var notes = drainNotifications(Duration.ofSeconds(15));
        assertTrue(notes.stream().anyMatch(m -> m.body().contains(id)), "SQS notification for " + id + ": " + notes);
        assertEquals("FULFILLED", app.redis.get(OrderService.statusKey(id)));
    }

    @Test
    @Order(2)
    void idempotencyKeyReturnsTheSameOrder() throws Exception {
        String key = UUID.randomUUID().toString();
        var first = post("{\"customerId\":\"cust-idem\",\"sku\":\"SKU-2\",\"quantity\":1}", key);
        var second = post("{\"customerId\":\"cust-idem\",\"sku\":\"SKU-2\",\"quantity\":1}", key);
        assertEquals(201, first.statusCode());
        assertEquals(200, second.statusCode());
        JsonNode a = OrderService.JSON.readTree(first.body());
        JsonNode b = OrderService.JSON.readTree(second.body());
        assertEquals(a.get("orderId").asText(), b.get("orderId").asText());
        assertTrue(b.get("duplicate").asBoolean());
        assertEquals("FULFILLED", awaitStatus(a.get("orderId").asText(), "FULFILLED", Duration.ofSeconds(60)));
        long notified = drainNotifications(Duration.ofSeconds(10)).stream().filter(m -> m.body().contains(a.get("orderId").asText())).count();
        assertEquals(1, notified, "exactly one notification for one idempotent order");
    }

    @Test
    @Order(3)
    void redeliveredEventDoesNotNotifyTwice() throws Exception {
        String id = placeOrder("cust-redeliver", null);
        assertEquals("FULFILLED", awaitStatus(id, "FULFILLED", Duration.ofSeconds(60)));
        drainNotifications(Duration.ofSeconds(5));
        // Simulate an at-least-once redelivery: a second worker in a fresh consumer group replays the whole topic.
        // The worker commits only after handling, so once the group has caught up any duplicate notification is in SQS.
        String group = "replay-" + UUID.randomUUID();
        try (var replay = new FulfillmentWorker(app.config, app.aws, app.redis, app.queueUrl, group).start()) {
            awaitCaughtUp(group, Duration.ofSeconds(30));
        }
        var notes = drainNotifications(Duration.ofSeconds(3));
        assertFalse(notes.stream().anyMatch(m -> m.body().contains(id)), "replay must not notify again: " + notes);
    }

    @Test
    @Order(4)
    void concurrentOrdersAllComplete() throws Exception {
        int n = 25;
        var pool = Executors.newFixedThreadPool(8);
        List<Future<String>> fs = new ArrayList<>();
        long t0 = System.nanoTime();
        for (int i = 0; i < n; i++) {
            int k = i;
            fs.add(pool.submit((Callable<String>) () -> placeOrder("cust-load-" + k, null)));
        }
        Set<String> ids = new HashSet<>();
        for (var f : fs) {
            ids.add(f.get());
        }
        pool.shutdown();
        for (String id : ids) {
            assertEquals("FULFILLED", awaitStatus(id, "FULFILLED", Duration.ofSeconds(90)), id);
        }
        System.out.printf("concurrent: %d orders placed and fulfilled in %.1f s%n", n, (System.nanoTime() - t0) / 1e9);
        assertEquals(n, ids.size());
    }

    @Test
    @Order(5)
    void badInputIsRejected() throws Exception {
        assertEquals(400, post("{\"customerId\":\"c\",\"sku\":\"s\",\"quantity\":0}", null).statusCode());
        assertEquals(400, post("not json", null).statusCode());
        var r = http.send(HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + app.port() + "/orders/" + UUID.randomUUID())).build(),
                HttpResponse.BodyHandlers.ofString());
        assertEquals(404, r.statusCode());
    }

    /** Errors the code relies on must come back from the emulator the way AWS returns them. */
    @Test
    @Order(6)
    void emulatorReturnsAwsErrors() {
        String id = UUID.randomUUID().toString();
        var item = Map.of("orderId", AttributeValue.fromS(id), "status", AttributeValue.fromS("PLACED"));
        app.aws.ddb.putItem(r -> r.tableName(app.config.table()).item(item));
        assertThrows(ConditionalCheckFailedException.class, () -> app.aws.ddb.putItem(r -> r.tableName(app.config.table())
                .item(item).conditionExpression("attribute_not_exists(orderId)")));
        var e = assertThrows(DynamoDbException.class, () -> app.aws.ddb.describeTable(r -> r.tableName("ab")));
        assertEquals("ValidationException", e.awsErrorDetails().errorCode());
        assertThrows(NoSuchKeyException.class, () -> app.aws.s3.getObjectAsBytes(r -> r.bucket(app.config.bucket()).key("missing")));
        assertThrows(QueueDoesNotExistException.class, () -> app.aws.sqs.getQueueUrl(r -> r.queueName("no-such-queue-" + id)));
    }

    static Config with(String bucket, String topic) {
        Config c = app.config;
        return new Config(c.kafkaBootstrap(), c.redisHost(), c.redisPort(), c.table(), bucket, c.queue(), topic, c.awsEndpoint(), c.region());
    }

    /** A request that fails halfway frees its idempotency key, so the client's retry places the order. */
    @Test
    @Order(7)
    void failedOrderFreesItsIdempotencyKey() throws Exception {
        String key = UUID.randomUUID().toString();
        try (var producer = Main.producer(app.config)) {
            var broken = new OrderService(with("missing-" + UUID.randomUUID(), app.config.topic()), app.aws, app.redis, producer);
            assertThrows(NoSuchBucketException.class, () -> broken.place("cust-retry", "SKU-3", 1, key));
            assertNull(app.redis.get("idem:" + key), "the failed attempt must not keep the key");
            var retried = app.orders.place("cust-retry", "SKU-3", 1, key);
            assertFalse(retried.duplicate());
            assertEquals("FULFILLED", awaitStatus(retried.orderId(), "FULFILLED", Duration.ofSeconds(60)));
        }
    }

    /**
     * SQS fails after the order is marked FULFILLED: the worker thread keeps running, does not commit, and the next
     * attempt still sends the notification exactly once. Uses its own topic so the app's worker stays out of it.
     */
    @Test
    @Order(8)
    void workerSurvivesAFailingNotificationAndSendsItLater() throws Exception {
        drainNotifications(Duration.ofSeconds(2));
        Config cfg = with(app.config.bucket(), "orders-retry-" + UUID.randomUUID());
        String id = UUID.randomUUID().toString(), group = "retry-" + UUID.randomUUID();
        app.aws.ddb.putItem(r -> r.tableName(cfg.table()).item(Map.of("orderId", AttributeValue.fromS(id), "status", AttributeValue.fromS("PLACED"))));
        try (var producer = Main.producer(cfg)) {
            producer.send(new ProducerRecord<>(cfg.topic(), id, "{}")).get();
        }
        String missingQueue = app.queueUrl.substring(0, app.queueUrl.lastIndexOf('/') + 1) + "missing-" + UUID.randomUUID();
        try (var failing = new FulfillmentWorker(cfg, app.aws, app.redis, missingQueue, group, 2_000).start()) {
            long end = System.nanoTime() + Duration.ofSeconds(30).toNanos();
            while (!"FULFILLED".equals(statusInTable(id)) && System.nanoTime() < end) {
                Thread.sleep(100);
            }
            assertEquals("FULFILLED", statusInTable(id));
            Thread.sleep(2500); // at least one retry after the failure
            assertTrue(failing.alive(), "the worker thread must survive the SQS error");
        }
        assertTrue(drainNotifications(Duration.ofSeconds(2)).stream().noneMatch(m -> m.body().contains(id)));
        try (var healthy = new FulfillmentWorker(cfg, app.aws, app.redis, app.queueUrl, group, 2_000).start()) {
            awaitCaughtUp(cfg.topic(), group, Duration.ofSeconds(30));
        }
        long notified = drainNotifications(Duration.ofSeconds(5)).stream().filter(m -> m.body().contains(id)).count();
        assertEquals(1, notified, "the notification that failed is sent once, later");
    }

    /** A fresh claim by another worker is not overridden; a stale one is, and the notification is then sent once. */
    @Test
    @Order(9)
    void notificationClaimKeepsConcurrentWorkersFromBothSending() throws Exception {
        drainNotifications(Duration.ofSeconds(2));
        Config cfg = with(app.config.bucket(), "orders-claim-" + UUID.randomUUID());
        var w = new FulfillmentWorker(cfg, app.aws, app.redis, app.queueUrl, "claim-" + UUID.randomUUID(), 2_000);
        String id = UUID.randomUUID().toString();
        long now = System.currentTimeMillis();
        app.aws.ddb.putItem(r -> r.tableName(cfg.table()).item(Map.of("orderId", AttributeValue.fromS(id), "status", AttributeValue.fromS("FULFILLED"),
                "claimedAt", AttributeValue.fromN(Long.toString(now)), "claimedBy", AttributeValue.fromS("other-worker"))));
        assertThrows(IllegalStateException.class, () -> w.handle(id), "a fresh claim by another worker must be retried, not overridden");
        assertTrue(drainNotifications(Duration.ofSeconds(2)).stream().noneMatch(m -> m.body().contains(id)));
        Thread.sleep(2_500); // the other worker's claim is now stale
        w.handle(id);
        w.handle(id); // notifiedAt is set: a redelivery does nothing
        long notified = drainNotifications(Duration.ofSeconds(3)).stream().filter(m -> m.body().contains(id)).count();
        assertEquals(1, notified);
        w.close();
    }

    /**
     * A batch with records on several partitions fails on its first record: every partition must be re-read, not only
     * the one that failed. All three orders carry a fresh claim by another worker, so whichever is handled first fails.
     */
    @Test
    @Order(10)
    void failedBatchIsRetriedOnEveryPartition() throws Exception {
        drainNotifications(Duration.ofSeconds(2));
        Config cfg = with(app.config.bucket(), "orders-batch-" + UUID.randomUUID());
        try (Admin admin = Admin.create(Map.of(AdminClientConfig.BOOTSTRAP_SERVERS_CONFIG, cfg.kafkaBootstrap()))) {
            admin.createTopics(List.of(new org.apache.kafka.clients.admin.NewTopic(cfg.topic(), 3, (short) 1))).all().get();
        }
        List<String> ids = new ArrayList<>();
        long now = System.currentTimeMillis();
        try (var producer = Main.producer(cfg)) {
            for (int p = 0; p < 3; p++) {
                String id = UUID.randomUUID().toString();
                ids.add(id);
                app.aws.ddb.putItem(r -> r.tableName(cfg.table()).item(Map.of("orderId", AttributeValue.fromS(id),
                        "status", AttributeValue.fromS("FULFILLED"), "claimedAt", AttributeValue.fromN(Long.toString(now)),
                        "claimedBy", AttributeValue.fromS("other-worker"))));
                producer.send(new ProducerRecord<>(cfg.topic(), p, id, "{}")).get();
            }
        }
        String group = "batch-" + UUID.randomUUID();
        try (var w = new FulfillmentWorker(cfg, app.aws, app.redis, app.queueUrl, group, 2_000).start()) {
            awaitCaughtUp(cfg.topic(), group, Duration.ofSeconds(30));
            assertTrue(w.alive());
        }
        var notes = drainNotifications(Duration.ofSeconds(5));
        for (String id : ids) {
            assertEquals(1, notes.stream().filter(m -> m.body().contains(id)).count(), "one notification for " + id + ": " + notes);
        }
    }

    /** A duplicate request while the first is still placing the order waits for it instead of returning an unplaced id. */
    @Test
    @Order(11)
    void duplicateWhileTheFirstIsPendingWaitsForIt() throws Exception {
        String key = UUID.randomUUID().toString();
        app.redis.setex("idem:" + key, 60, OrderService.PENDING + "first");
        var second = Executors.newSingleThreadExecutor().submit(() -> app.orders.place("cust-pending", "SKU-4", 1, key));
        Thread.sleep(500);
        assertFalse(second.isDone(), "must wait while the first request is pending");
        app.redis.del("idem:" + key); // the first request failed and released the key
        var placed = second.get(15, java.util.concurrent.TimeUnit.SECONDS);
        assertFalse(placed.duplicate(), "the waiting request places the order itself");
        assertEquals(placed.orderId(), app.redis.get("idem:" + key));
        assertEquals("FULFILLED", awaitStatus(placed.orderId(), "FULFILLED", Duration.ofSeconds(60)));
    }

    static String statusInTable(String id) {
        var item = app.aws.ddb.getItem(r -> r.tableName(app.config.table()).key(Map.of("orderId", AttributeValue.fromS(id))).consistentRead(true)).item();
        return item == null || item.isEmpty() ? null : item.get("status").s();
    }
}
