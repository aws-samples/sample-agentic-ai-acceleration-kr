package com.example.orders;

import java.util.Map;

/** Everything the service reads from its environment. AWS endpoint and credentials come from the standard AWS_* variables. */
public record Config(String kafkaBootstrap, String redisHost, int redisPort, String table, String bucket, String queue,
                     String topic, String awsEndpoint, String region) {

    public static Config fromEnv() {
        return fromMap(System.getenv());
    }

    public static Config fromMap(Map<String, String> env) {
        return new Config(
                env.getOrDefault("KAFKA_BOOTSTRAP", "localhost:9092"),
                env.getOrDefault("REDIS_HOST", "localhost"),
                Integer.parseInt(env.getOrDefault("REDIS_PORT", "6379")),
                env.getOrDefault("ORDERS_TABLE", "orders"),
                env.getOrDefault("RECEIPTS_BUCKET", "order-receipts"),
                env.getOrDefault("NOTIFY_QUEUE", "order-notifications"),
                env.getOrDefault("ORDERS_TOPIC", "orders"),
                env.get("AWS_ENDPOINT_URL"),
                env.getOrDefault("AWS_REGION", "us-east-1"));
    }
}
