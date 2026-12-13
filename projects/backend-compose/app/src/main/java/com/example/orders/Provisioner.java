package com.example.orders;

import java.util.Map;
import org.apache.kafka.clients.admin.Admin;
import org.apache.kafka.clients.admin.AdminClientConfig;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.common.errors.TopicExistsException;
import software.amazon.awssdk.services.dynamodb.model.AttributeDefinition;
import software.amazon.awssdk.services.dynamodb.model.BillingMode;
import software.amazon.awssdk.services.dynamodb.model.KeySchemaElement;
import software.amazon.awssdk.services.dynamodb.model.KeyType;
import software.amazon.awssdk.services.dynamodb.model.ResourceInUseException;
import software.amazon.awssdk.services.dynamodb.model.ScalarAttributeType;
import software.amazon.awssdk.services.s3.model.BucketAlreadyOwnedByYouException;
import software.amazon.awssdk.services.sqs.model.QueueAttributeName;

/** Creates the table, bucket, queue and topic the service needs; stands in for the IaC that would do this on AWS. Idempotent. */
public final class Provisioner {
    private Provisioner() {}

    /** Returns the queue URL. */
    public static String ensure(Config c, Aws aws) throws Exception {
        try {
            aws.ddb.createTable(r -> r.tableName(c.table()).billingMode(BillingMode.PAY_PER_REQUEST)
                    .attributeDefinitions(AttributeDefinition.builder().attributeName("orderId").attributeType(ScalarAttributeType.S).build())
                    .keySchema(KeySchemaElement.builder().attributeName("orderId").keyType(KeyType.HASH).build()));
        } catch (ResourceInUseException e) {
            // exists
        }
        aws.ddb.waiter().waitUntilTableExists(r -> r.tableName(c.table()));
        try {
            aws.s3.createBucket(r -> r.bucket(c.bucket()));
        } catch (BucketAlreadyOwnedByYouException e) {
            // exists
        }
        String queueUrl = aws.sqs.createQueue(r -> r.queueName(c.queue())
                .attributes(Map.of(QueueAttributeName.VISIBILITY_TIMEOUT, "30"))).queueUrl();
        try (Admin admin = Admin.create(Map.of(AdminClientConfig.BOOTSTRAP_SERVERS_CONFIG, c.kafkaBootstrap()))) {
            admin.createTopics(java.util.List.of(new NewTopic(c.topic(), 3, (short) 1))).all().get();
        } catch (java.util.concurrent.ExecutionException e) {
            if (!(e.getCause() instanceof TopicExistsException)) {
                throw e;
            }
        }
        return queueUrl;
    }
}
