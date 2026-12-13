package com.example.orders;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import java.util.Map;
import org.junit.jupiter.api.Test;

/** Plain unit test, no stack needed. */
class ConfigTest {
    @Test
    void defaultsAndOverrides() {
        Config d = Config.fromMap(Map.of());
        assertEquals("localhost:9092", d.kafkaBootstrap());
        assertNull(d.awsEndpoint());
        Config o = Config.fromMap(Map.of("KAFKA_BOOTSTRAP", "kafka:9092", "AWS_ENDPOINT_URL", "https://127.0.0.1:9297", "REDIS_PORT", "6380"));
        assertEquals("kafka:9092", o.kafkaBootstrap());
        assertEquals("https://127.0.0.1:9297", o.awsEndpoint());
        assertEquals(6380, o.redisPort());
    }
}
