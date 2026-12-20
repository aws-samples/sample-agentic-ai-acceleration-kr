package com.example.orders;

import com.fasterxml.jackson.databind.JsonNode;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.Properties;
import java.util.UUID;
import java.util.concurrent.Executors;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.ProducerConfig;
import org.apache.kafka.common.serialization.StringSerializer;
import redis.clients.jedis.JedisPooled;

/** The service: HTTP API (POST /orders, GET /orders/{id}, GET /health) plus the fulfillment worker, in one process. */
public final class Main implements AutoCloseable {
    public final Config config;
    public final Aws aws;
    public final JedisPooled redis;
    public final String queueUrl;
    private final KafkaProducer<String, String> producer;
    private final FulfillmentWorker worker;
    private final HttpServer http;
    public final OrderService orders;

    public Main(Config c, int port) throws Exception {
        config = c;
        aws = new Aws(c);
        redis = new JedisPooled(c.redisHost(), c.redisPort());
        queueUrl = Provisioner.ensure(c, aws);
        producer = producer(c);
        orders = new OrderService(c, aws, redis, producer);
        worker = new FulfillmentWorker(c, aws, redis, queueUrl, "fulfillment-" + UUID.randomUUID()).start();
        http = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 0);
        http.setExecutor(Executors.newFixedThreadPool(8));
        http.createContext("/health", ex -> send(ex, 200, Map.of("status", "ok")));
        http.createContext("/orders", this::ordersRoute);
        http.start();
    }

    static KafkaProducer<String, String> producer(Config c) {
        Properties p = new Properties();
        p.put(ProducerConfig.BOOTSTRAP_SERVERS_CONFIG, c.kafkaBootstrap());
        p.put(ProducerConfig.ACKS_CONFIG, "all");
        p.put(ProducerConfig.ENABLE_IDEMPOTENCE_CONFIG, "true");
        p.put(ProducerConfig.KEY_SERIALIZER_CLASS_CONFIG, StringSerializer.class.getName());
        p.put(ProducerConfig.VALUE_SERIALIZER_CLASS_CONFIG, StringSerializer.class.getName());
        return new KafkaProducer<>(p);
    }

    public int port() {
        return http.getAddress().getPort();
    }

    private void ordersRoute(HttpExchange ex) throws IOException {
        try {
            String path = ex.getRequestURI().getPath();
            if ("POST".equals(ex.getRequestMethod()) && path.equals("/orders")) {
                JsonNode b = OrderService.JSON.readTree(ex.getRequestBody().readNBytes(64 * 1024));
                var placed = orders.place(b.path("customerId").asText(null), b.path("sku").asText(null), b.path("quantity").asInt(0),
                        ex.getRequestHeaders().getFirst("Idempotency-Key"));
                send(ex, placed.duplicate() ? 200 : 201, Map.of("orderId", placed.orderId(), "duplicate", placed.duplicate()));
            } else if ("GET".equals(ex.getRequestMethod()) && path.matches("/orders/[0-9a-f-]{36}")) {
                String id = path.substring("/orders/".length());
                var st = orders.status(id);
                if (st.isPresent()) {
                    send(ex, 200, Map.of("orderId", id, "status", st.get()));
                } else {
                    send(ex, 404, Map.of("error", "not found"));
                }
            } else {
                send(ex, 404, Map.of("error", "not found"));
            }
        } catch (OrderService.InProgressException e) {
            send(ex, 409, Map.of("error", e.getMessage()));
        } catch (IllegalArgumentException | com.fasterxml.jackson.core.JsonProcessingException e) {
            send(ex, 400, Map.of("error", e.getMessage()));
        } catch (Exception e) {
            send(ex, 500, Map.of("error", e.getClass().getSimpleName()));
        }
    }

    private static void send(HttpExchange ex, int code, Object body) throws IOException {
        byte[] out = OrderService.JSON.writeValueAsString(body).getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/json");
        ex.sendResponseHeaders(code, out.length);
        ex.getResponseBody().write(out);
        ex.close();
    }

    @Override
    public void close() throws Exception {
        http.stop(0);
        worker.close();
        producer.close();
        redis.close();
    }

    public static void main(String[] args) throws Exception {
        int port = Integer.parseInt(System.getenv().getOrDefault("PORT", "8081"));
        Main m = new Main(Config.fromEnv(), port);
        System.out.println("order-pipeline listening on 127.0.0.1:" + m.port());
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            try {
                m.close();
            } catch (Exception ignored) {
                // shutting down
            }
        }));
    }
}
