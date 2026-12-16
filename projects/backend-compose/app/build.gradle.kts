plugins { application }

java { toolchain { languageVersion = JavaLanguageVersion.of(17) } }

repositories { mavenCentral() }

dependencies {
    implementation(platform("software.amazon.awssdk:bom:2.60.3"))
    implementation("software.amazon.awssdk:dynamodb")
    implementation("software.amazon.awssdk:s3")
    implementation("software.amazon.awssdk:sqs")
    implementation("software.amazon.awssdk:sts")
    implementation("org.apache.kafka:kafka-clients:3.9.1")
    implementation("redis.clients:jedis:5.2.0")
    implementation("com.fasterxml.jackson.core:jackson-databind:2.18.2")
    runtimeOnly("org.slf4j:slf4j-simple:2.0.16")

    testImplementation(platform("org.junit:junit-bom:5.11.4"))
    testImplementation("org.junit.jupiter:junit-jupiter")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

application { mainClass = "com.example.orders.Main" }

tasks.test {
    useJUnitPlatform()
    // The emulator serves HTTPS with a certificate it generates on every start. Only the test JVM trusts it:
    // Gradle itself keeps the default trust store, so dependency downloads from Maven Central still work.
    System.getenv("EMULATOR_TRUSTSTORE")?.let {
        jvmArgs("-Djavax.net.ssl.trustStore=$it", "-Djavax.net.ssl.trustStoreType=PKCS12")
    }
    // Never cache results: every run must hit the live stack.
    outputs.upToDateWhen { false }
    testLogging { events("passed", "failed", "skipped"); showStandardStreams = false; exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
    systemProperty("org.slf4j.simpleLogger.defaultLogLevel", "warn")
}

// Resolves every test-runtime dependency without running anything: compose/test-runner/Dockerfile runs it at image
// build time so the Gradle cache in the runner image already holds the jars.
tasks.register("warmCache") {
    dependsOn("testClasses")
    doLast { configurations["testRuntimeClasspath"].files.size }
}
