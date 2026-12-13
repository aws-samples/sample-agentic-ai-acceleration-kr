package com.example.orders;

import java.net.URI;
import software.amazon.awssdk.awscore.client.builder.AwsClientBuilder;
import software.amazon.awssdk.core.client.config.ClientOverrideConfiguration;
import software.amazon.awssdk.core.client.config.SdkAdvancedClientOption;
import software.amazon.awssdk.regions.Region;
import software.amazon.awssdk.services.dynamodb.DynamoDbClient;
import software.amazon.awssdk.services.s3.S3Client;
import software.amazon.awssdk.services.sqs.SqsClient;
import software.amazon.awssdk.services.sts.StsClient;

/**
 * AWS clients. Credentials come from the default chain (AWS_SHARED_CREDENTIALS_FILE in tests); the only emulator-specific
 * settings are the endpoint, path-style S3 and no host-prefix injection, all of which are no-ops against real AWS
 * when AWS_ENDPOINT_URL is unset.
 */
public final class Aws {
    public final DynamoDbClient ddb;
    public final S3Client s3;
    public final SqsClient sqs;
    public final StsClient sts;

    public Aws(Config c) {
        ddb = configure(DynamoDbClient.builder(), c).build();
        s3 = configure(S3Client.builder(), c).forcePathStyle(c.awsEndpoint() != null).build();
        sqs = configure(SqsClient.builder(), c).build();
        sts = configure(StsClient.builder(), c).build();
    }

    private static <B extends AwsClientBuilder<B, ?>> B configure(B b, Config c) {
        b.region(Region.of(c.region()));
        if (c.awsEndpoint() != null) {
            b.endpointOverride(URI.create(c.awsEndpoint()));
            b.overrideConfiguration(ClientOverrideConfiguration.builder()
                    .putAdvancedOption(SdkAdvancedClientOption.DISABLE_HOST_PREFIX_INJECTION, true).build());
        }
        return b;
    }
}
