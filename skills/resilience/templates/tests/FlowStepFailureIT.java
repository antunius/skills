package com.example.app.resilience; // ADJUST: src/test/java/<project's package>/resilience/

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import eu.rekawek.toxiproxy.Proxy;
import eu.rekawek.toxiproxy.ToxiproxyClient;
import eu.rekawek.toxiproxy.model.ToxicDirection;
import java.io.IOException;
import java.time.Duration;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.serialization.StringDeserializer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.http.MediaType;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.web.client.RestClient;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.Network;
import org.testcontainers.containers.PostgreSQLContainer;     // Testcontainers 2.x: org.testcontainers.postgresql.PostgreSQLContainer
import org.testcontainers.containers.ToxiproxyContainer;      // Testcontainers 2.x: org.testcontainers.toxiproxy.ToxiproxyContainer
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.kafka.KafkaContainer;               // Testcontainers 1.20 or later
import org.testcontainers.lifecycle.Startables;

/**
 * INTEGRATION test of a long flow: the real app, Kafka, two databases, Redis and simulated partners. One failure per test.
 *
 * Each test: makes ONE step fail → sends a message → proves that the failure hit the step → undoes it → waits for the
 * redelivery → every effect has to be applied exactly once. The failures are the same ones as `resilience/test.sh --flow`
 * (scripts/flow_plan.py), so a test and its Docker scenario tell the same story.
 *
 * It does not prove the death of the process (crash, deploy midway): that stays in Docker.
 *
 * Dependencies: spring-boot-starter-test, awaitility, org.testcontainers:{junit-jupiter,kafka,postgresql,toxiproxy}.
 * Runs in the Failsafe plugin (mvn verify). Start the containers once: they take longer than all the tests.
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE)
class FlowStepFailureIT {

    // ADJUST: topics, tables, partners' routes and images (use the production versions)
    private static final String TOPIC = "orders.placed";
    private static final String DEAD_LETTER_TOPIC = "orders.placed.dlt";
    private static final int PRICE = 150;

    /** Longer than all the attempts of the ORIGINAL error handler, so that the test tells whether they are enough. */
    private static final Duration OUTAGE = Duration.ofSeconds(5);
    /** Longer than the first pauses of the error handler. */
    private static final Duration SETTLE = Duration.ofSeconds(40);

    private static final Network NETWORK = Network.newNetwork();
    private static final PostgreSQLContainer<?> POSTGRES = new PostgreSQLContainer<>("postgres:16-alpine").withDatabaseName("orders");
    private static final KafkaContainer KAFKA = new KafkaContainer("apache/kafka:4.4.0");
    private static final GenericContainer<?> REDIS = new GenericContainer<>("redis:7-alpine").withExposedPorts(6379);
    private static final GenericContainer<?> WIREMOCK = new GenericContainer<>("wiremock/wiremock:3.9.1")
            .withNetwork(NETWORK).withNetworkAliases("wiremock").withExposedPorts(8080)
            .waitingFor(Wait.forHttp("/__admin/mappings").forPort(8080));
    private static final ToxiproxyContainer TOXIPROXY = new ToxiproxyContainer("ghcr.io/shopify/toxiproxy:2.9.0").withNetwork(NETWORK);

    private static Proxy payment;
    private static Proxy shipping;
    private static JdbcTemplate ordersDb;
    private static JdbcTemplate ledgerDb;
    private static RestClient wiremock;

    static {
        Startables.deepStart(POSTGRES, KAFKA, REDIS, WIREMOCK, TOXIPROXY).join();
        ordersDb = connect("orders");
        ordersDb.execute("create database ledger");       // second database, on the same server to save memory
        ledgerDb = connect("ledger");
    }

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", () -> url("orders"));
        registry.add("spring.datasource.username", POSTGRES::getUsername);
        registry.add("spring.datasource.password", POSTGRES::getPassword);
        registry.add("ledger.datasource.url", () -> url("ledger"));
        registry.add("ledger.datasource.username", POSTGRES::getUsername);
        registry.add("ledger.datasource.password", POSTGRES::getPassword);
        registry.add("spring.data.redis.host", REDIS::getHost);
        registry.add("spring.data.redis.port", REDIS::getFirstMappedPort);
        registry.add("spring.kafka.bootstrap-servers", KAFKA::getBootstrapServers);
        registry.add("payment.base-url", () -> "http://" + TOXIPROXY.getHost() + ":" + TOXIPROXY.getMappedPort(8666));
        registry.add("shipping.base-url", () -> "http://" + TOXIPROXY.getHost() + ":" + TOXIPROXY.getMappedPort(8667));
    }

    @BeforeAll
    static void partners() throws IOException {
        var toxiproxy = new ToxiproxyClient(TOXIPROXY.getHost(), TOXIPROXY.getControlPort());
        payment = toxiproxy.createProxy("payment", "0.0.0.0:8666", "wiremock:8080");
        shipping = toxiproxy.createProxy("shipping", "0.0.0.0:8667", "wiremock:8080");
        wiremock = RestClient.builder().requestFactory(new SimpleClientHttpRequestFactory())   // the JDK client tries HTTP/2 and WireMock resets it
                .baseUrl("http://" + WIREMOCK.getHost() + ":" + WIREMOCK.getMappedPort(8080)).build();
        stub("charge-ok", "/charges", 10, 200, "{\"status\": \"APPROVED\"}");
        stub("shipment-ok", "/shipments", 10, 200, "{\"status\": \"SCHEDULED\"}");
    }

    @Autowired KafkaTemplate<Object, Object> kafka;
    @Autowired StringRedisTemplate redis;
    @Autowired ObjectMapper json;

    private final String key = "it-" + UUID.randomUUID();
    private Runnable undo = () -> { };

    @AfterEach
    void undoFailure() {
        undo.run();                       // always, even when the test fails halfway
    }

    // ------------------------------------------------------------------ without a failure (never a known failure)

    @Test
    void everyEffectIsAppliedOnce() {
        send();
        assertEveryEffectAppliedOnce();
    }

    @Test
    void duplicateMessageIsAppliedOnce() {
        send();
        send();
        assertEveryEffectAppliedOnce();
    }

    // ------------------------------------------------------------------ one step fails

    @Test
    @KnownFailure(id = "F4", scenario = "order-fulfillment-01-order-error", description = "a 5 s database error sends the order to the DLT")
    void orderFails() {
        databaseStepFails(ordersDb, "orders", "", false);
    }

    @Test
    @KnownFailure(id = "F4", scenario = "order-fulfillment-02-stock-error", description = "a 5 s database error sends the order to the DLT")
    void stockFails() {
        databaseStepFails(ordersDb, "stock_movement", "", false);
    }

    @Test
    @KnownFailure(id = "F4", scenario = "order-fulfillment-03-charge-unavailable", description = "5 s without the partner send the order to the DLT")
    void chargeUnavailable() {
        partnerFails("/charges", 503, "");
    }

    @Test
    @KnownFailure(id = "F5", scenario = "order-fulfillment-03-charge-response-lost", description = "the customer is charged twice")
    void chargeResponseLost() {
        responseIsLost(payment, "/charges");
    }

    @Test
    @KnownFailure(id = "F2", scenario = "order-fulfillment-03-charge-error-in-body", description = "order completed without a charge")
    void chargeAnswersAnErrorInsideA200() {
        partnerFails("/charges", 200, "{\"status\": \"ERROR\"}");
    }

    @Test
    @KnownFailure(id = "F5", scenario = "order-fulfillment-04-ledger-error", description = "each redelivery charges the customer again")
    void ledgerFails() {
        databaseStepFails(ledgerDb, "ledger_entry", "", false);
    }

    @Test
    @KnownFailure(id = "F6", scenario = "order-fulfillment-06-shipment-unavailable", description = "charge, ledger and points are repeated")
    void shipmentUnavailable() {
        partnerFails("/shipments", 503, "");
    }

    @Test
    @KnownFailure(id = "F6", scenario = "order-fulfillment-06-shipment-response-lost", description = "charge, ledger, points and shipment are repeated")
    void shipmentResponseLost() {
        responseIsLost(shipping, "/shipments");
    }

    @Test
    @KnownFailure(id = "F3", scenario = "order-fulfillment-06-shipment-error-in-body", description = "order completed without a shipment")
    void shipmentAnswersAnErrorInsideA200() {
        partnerFails("/shipments", 200, "{\"status\": \"ERROR\"}");
    }

    @Test
    @KnownFailure(id = "F1", scenario = "order-fulfillment-07-invoice-error", description = "order completed without an invoice")
    void invoiceFails() {
        databaseStepFails(ledgerDb, "invoice", "", false);
    }

    @Test
    @KnownFailure(id = "F6", scenario = "order-fulfillment-08-complete-error", description = "every step outside the orders database is repeated")
    void completionFails() {
        databaseStepFails(ordersDb, "orders", "when (new.status = 'COMPLETED')", false);
    }

    @Test
    @KnownFailure(id = "F6", scenario = "order-fulfillment-90-commit-error", description = "every step outside the orders database is repeated")
    void commitFails() {
        databaseStepFails(ordersDb, "orders", "", true);
    }

    // ------------------------------------------------------------------ failures

    /** Temporary trigger: only this table fails. The sequence counts the hits because it survives the rollback. */
    private void databaseStepFails(JdbcTemplate db, String table, String when, boolean onlyOnCommit) {
        undo = () -> db.execute("drop trigger if exists chaos_fault on " + table
                + "; drop function if exists chaos_fault(); drop sequence if exists chaos_hits");
        undo.run();
        db.execute("create sequence chaos_hits; create function chaos_fault() returns trigger language plpgsql as $$ begin "
                + "perform nextval('chaos_hits'); raise exception 'chaos: injected failure' using errcode = '58030'; end $$");
        db.execute("create " + (onlyOnCommit ? "constraint trigger chaos_fault after" : "trigger chaos_fault before")
                + " insert or update on " + table + (onlyOnCommit ? " deferrable initially deferred" : "")
                + " for each row " + when + " execute function chaos_fault()");
        sendAndRecover(() -> db.queryForObject("select is_called from chaos_hits", Boolean.class));
    }

    /** Stub that beats the healthy one while it exists. */
    private void partnerFails(String path, int status, String body) {
        String id = stub("chaos-fault", path, 1, status, body);
        undo = () -> wiremock.delete().uri("/__admin/mappings/" + id).retrieve().toBodilessEntity();
        sendAndRecover(() -> calls(path, true) > 0);
    }

    /** The partner receives and applies the call; the app never gets the response. */
    private void responseIsLost(Proxy proxy, String path) {
        undo = () -> {
            try {
                for (var toxic : proxy.toxics().getAll()) {
                    toxic.remove();
                }
            } catch (IOException e) {
                throw new IllegalStateException(e);
            }
        };
        try {
            proxy.toxics().timeout("response-lost", ToxicDirection.DOWNSTREAM, 0);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        sendAndRecover(() -> calls(path, false) > 0);
    }

    private void sendAndRecover(BooleanSupplier failureHit) {
        send();
        // Not an assertion on purpose: a failure that was not injected is a broken test, never a known failure.
        await("the failure to hit the step").atMost(Duration.ofSeconds(30)).until(failureHit::getAsBoolean);
        await().pollDelay(OUTAGE).atMost(OUTAGE.plusSeconds(5)).until(() -> true);
        undo.run();
        undo = () -> { };
        assertEveryEffectAppliedOnce();
    }

    // ------------------------------------------------------------------ effects

    private void send() {
        try {
            var message = Map.of("orderId", key, "customerId", key, "sku", "SKU-1", "quantity", 2, "total", PRICE);   // ADJUST
            kafka.send(TOPIC, key, json.writeValueAsString(message)).get();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    /** How many times each step was applied for this message, in the order of the flow. ADJUST: one line per step. */
    private Map<String, Integer> effects() {
        var effects = new LinkedHashMap<String, Integer>();
        effects.put("order", count(ordersDb, "orders where id = ?"));
        effects.put("stock", count(ordersDb, "stock_movement where order_id = ?"));
        effects.put("charge", calls("/charges", false));
        effects.put("ledger", count(ledgerDb, "ledger_entry where order_id = ?"));
        String points = redis.opsForValue().get("points:" + key);
        effects.put("points", points == null ? 0 : Integer.parseInt(points) / PRICE);
        effects.put("shipment", calls("/shipments", false));
        effects.put("invoice", count(ledgerDb, "invoice where order_id = ?"));
        effects.put("complete", completed());
        return effects;
    }

    private int completed() {
        return count(ordersDb, "orders where id = ? and status = 'COMPLETED'");
    }

    private void assertEveryEffectAppliedOnce() {
        var once = new LinkedHashMap<String, Integer>();
        effects().keySet().forEach(step -> once.put(step, 1));
        // Waits for the end of the flow, whatever it is; then looks again, to catch late duplicates.
        long deadline = System.nanoTime() + SETTLE.toNanos();
        while (completed() == 0 && !inDeadLetterTopic() && System.nanoTime() < deadline) {
            pause(500);
        }
        pause(2_000);
        assertThat(effects()).as("times each step was applied; dead letter topic: %s", inDeadLetterTopic() ? "yes" : "no")
                .isEqualTo(once);
    }

    private int count(JdbcTemplate db, String from) {
        return db.queryForObject("select count(*) from " + from, Integer.class, key);
    }

    private static void pause(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }

    /**
     * Calls for this message. failed = answered by the failure stub. Otherwise, how many the partner applied: 2xx, and the
     * ones with the same Idempotency-Key count once, as in a partner that deduplicates. ADJUST: confirm that yours does.
     */
    private int calls(String path, boolean failed) {
        JsonNode requests = wiremock.get().uri("/__admin/requests").retrieve().body(JsonNode.class).path("requests");
        int count = 0;
        Set<String> keys = new HashSet<>();
        for (JsonNode event : requests) {
            JsonNode request = event.path("request");
            if (!request.path("url").asText().equals(path) || !request.path("body").asText().contains(key)) {
                continue;
            }
            boolean byFailure = event.path("stubMapping").path("name").asText().equals("chaos-fault");
            if (failed || byFailure) {
                count += failed && byFailure ? 1 : 0;
                continue;
            }
            String idempotencyKey = request.path("headers").path("Idempotency-Key").asText("");
            if (idempotencyKey.isEmpty()) {
                count++;
            } else {
                keys.add(idempotencyKey);
            }
        }
        return count + keys.size();
    }

    private static final Set<String> DEAD_LETTERS = new HashSet<>();
    private static KafkaConsumer<String, String> deadLetters;

    private boolean inDeadLetterTopic() {
        if (deadLetters == null) {
            deadLetters = new KafkaConsumer<>(Map.of("bootstrap.servers", KAFKA.getBootstrapServers()), new StringDeserializer(), new StringDeserializer());
            var partition = new TopicPartition(DEAD_LETTER_TOPIC, 0);
            deadLetters.assign(List.of(partition));
            deadLetters.seekToBeginning(List.of(partition));
        }
        deadLetters.poll(Duration.ofMillis(200)).forEach(message -> DEAD_LETTERS.add(message.key()));
        return DEAD_LETTERS.contains(key);
    }

    private static String stub(String name, String path, int priority, int status, String body) {
        String id = UUID.randomUUID().toString();
        var response = Map.of("status", status, "headers", Map.of("Content-Type", "application/json"), "body", body);
        wiremock.post().uri("/__admin/mappings").contentType(MediaType.APPLICATION_JSON)
                .body(Map.of("id", id, "name", name, "priority", priority,
                        "request", Map.of("method", "POST", "urlPath", path), "response", response))
                .retrieve().toBodilessEntity();
        return id;
    }

    private static String url(String database) {
        return "jdbc:postgresql://" + POSTGRES.getHost() + ":" + POSTGRES.getFirstMappedPort() + "/" + database;
    }

    private static JdbcTemplate connect(String database) {
        return new JdbcTemplate(new DriverManagerDataSource(url(database), POSTGRES.getUsername(), POSTGRES.getPassword()));
    }
}
