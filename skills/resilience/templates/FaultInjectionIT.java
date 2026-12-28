package com.example.app; // ADJUST: the project's package (src/test/java/...)

import static org.assertj.core.api.Assertions.assertThat;

import eu.rekawek.toxiproxy.Proxy;
import eu.rekawek.toxiproxy.ToxiproxyClient;
import eu.rekawek.toxiproxy.model.ToxicDirection;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.circuitbreaker.CircuitBreakerRegistry;
import java.io.IOException;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.containers.Network;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.containers.ToxiproxyContainer; // Testcontainers 2.x: org.testcontainers.toxiproxy.ToxiproxyContainer
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.wiremock.integrations.testcontainers.WireMockContainer;

/**
 * Reproduces dependency and concurrency failures in an integration test (maturity L1, runs in CI).
 *
 * Topology: app (in the test process) -> Toxiproxy (proxy "shipping") -> WireMock; Postgres directly.
 * Test dependencies: org.testcontainers:{junit-jupiter,postgresql,toxiproxy} (the toxiproxy module brings the
 * client eu.rekawek:toxiproxy-java) and org.wiremock.integrations.testcontainers:wiremock-testcontainers-module.
 * Check the versions on Maven Central. The schema (charge, stock, reservation) comes from the project's migrations.
 *
 * Each test fails BEFORE the fix and passes AFTER it: it is the proof of the applied pattern.
 */
@Testcontainers
@ActiveProfiles("test") // ADJUST: the project's test profile (do not use "chaos" here: the URLs come from @DynamicPropertySource)
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
class FaultInjectionIT {

    // ADJUST: the project's endpoints, bodies and tables
    private static final String CHECKOUT = "/checkout";
    private static final String PAYMENTS = "/payments";
    private static final String RESERVATIONS = "/stock/42/reservations";
    private static final long PRODUCT_ID = 42L;

    /** Time budget of the checkout (see resilience4j.application.yaml). */
    private static final Duration CHECKOUT_BUDGET = Duration.ofMillis(2000);

    static final Network NETWORK = Network.newNetwork();

    @Container
    static final PostgreSQLContainer<?> POSTGRES = new PostgreSQLContainer<>("postgres:16-alpine") // ADJUST: production version
            .withNetwork(NETWORK)
            .withNetworkAliases("postgres");

    @Container
    static final WireMockContainer WIREMOCK = new WireMockContainer("wiremock/wiremock:3.9.1")
            .withNetwork(NETWORK)
            .withNetworkAliases("wiremock")
            // copy templates/wiremock/mappings/ok/shipping-ok.json to src/test/resources/wiremock/mappings/
            .withMappingFromResource("shipping-ok", "wiremock/mappings/shipping-ok.json");

    @Container
    static final ToxiproxyContainer TOXIPROXY = new ToxiproxyContainer("ghcr.io/shopify/toxiproxy:2.9.0")
            .withNetwork(NETWORK);

    /** Ports 8666–8697 of the container are exposed for proxies. */
    private static final int SHIPPING_PROXY_PORT = 8666;

    static Proxy shippingProxy;

    @BeforeAll
    static void createProxies() throws IOException {
        var client = new ToxiproxyClient(TOXIPROXY.getHost(), TOXIPROXY.getControlPort());
        shippingProxy = client.createProxy("shipping", "0.0.0.0:" + SHIPPING_PROXY_PORT, "wiremock:8080");
    }

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", POSTGRES::getJdbcUrl);
        registry.add("spring.datasource.username", POSTGRES::getUsername);
        registry.add("spring.datasource.password", POSTGRES::getPassword);
        // ADJUST: name of the property with the shipping client's URL; it points to the PROXY, not to WireMock
        registry.add("shipping.url",
                () -> "http://" + TOXIPROXY.getHost() + ":" + TOXIPROXY.getMappedPort(SHIPPING_PROXY_PORT));
    }

    @Autowired TestRestTemplate rest;
    @Autowired JdbcTemplate jdbc;
    @Autowired CircuitBreakerRegistry circuitBreakers;

    @BeforeEach
    void cleanState() {
        // ADJUST: clean up only what the tests create (or use @Sql)
        jdbc.update("delete from charge where order_id = 'p-it-1'");
        jdbc.update("delete from reservation where product_id = ?", PRODUCT_ID);
        jdbc.update("update stock set quantity = 10 where product_id = ?", PRODUCT_ID);
    }

    @AfterEach
    void undoFaults() throws IOException {
        // the failure is ALWAYS undone, even when the test fails
        for (var toxic : shippingProxy.toxics().getAll()) {
            toxic.remove();
        }
        shippingProxy.enable();
        circuitBreakers.circuitBreaker("shipping").reset(); // ADJUST: instance name
    }

    /** (1) Shipping at 3 s: the checkout responds within the budget using the fallback (estimated shipping). */
    @Test
    void slowShippingRespondsWithinBudgetWithFallback() throws IOException {
        shippingProxy.toxics().latency("shipping-slow", ToxicDirection.DOWNSTREAM, 3_000).setJitter(200);

        long start = System.nanoTime();
        ResponseEntity<Map> resp = rest.postForEntity(CHECKOUT, json(checkoutBody()), Map.class);
        Duration elapsed = Duration.ofNanos(System.nanoTime() - start);

        assertThat(resp.getStatusCode().is2xxSuccessful()).isTrue();
        assertThat(elapsed).isLessThan(CHECKOUT_BUDGET);
        // ADJUST: how the project marks degraded shipping (field, header, order status)
        assertThat(resp.getBody()).containsEntry("estimatedShipping", true);
    }

    /** (2) Shipping down: after minimum-number-of-calls failures the circuit opens and calls fail fast. */
    @Test
    void shippingDownOpensCircuitBreaker() throws IOException {
        shippingProxy.disable(); // connection refused

        for (int i = 0; i < 20; i++) { // > minimum-number-of-calls
            rest.postForEntity(CHECKOUT, json(checkoutBody()), String.class);
        }

        assertThat(circuitBreakers.circuitBreaker("shipping").getState()).isEqualTo(CircuitBreaker.State.OPEN);

        long start = System.nanoTime();
        ResponseEntity<String> resp = rest.postForEntity(CHECKOUT, json(checkoutBody()), String.class);
        assertThat(resp.getStatusCode().is2xxSuccessful()).isTrue(); // fallback, not 500
        assertThat(Duration.ofNanos(System.nanoTime() - start)).isLessThan(Duration.ofMillis(300));
    }

    /** (3) 20 concurrent POSTs with the same Idempotency-Key: exactly 1 charge. */
    @Test
    void duplicateRequestsProduceOneCharge() throws Exception {
        var headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        headers.set("Idempotency-Key", "it-key-1");
        var req = new HttpEntity<>(Map.of("orderId", "p-it-1", "amount", 100), headers);

        List<HttpStatusCode> status = concurrently(20, () -> rest.postForEntity(PAYMENTS, req, String.class).getStatusCode());

        // the invariant is what matters; the status only confirms that nobody received a 500
        Integer charges = jdbc.queryForObject("select count(*) from charge where order_id = 'p-it-1'", Integer.class);
        assertThat(charges).isEqualTo(1);
        assertThat(status).allMatch(s -> s.value() == 200 || s.value() == 201 || s.value() == 409);
    }

    /** (4) 20 concurrent reservations with stock 10: stock never negative and at most 10 reservations. */
    @Test
    void concurrentReservationsNeverMakeStockNegative() throws Exception {
        var req = json(Map.of("quantity", 1));

        List<HttpStatusCode> status = concurrently(20, () -> rest.postForEntity(RESERVATIONS, req, String.class).getStatusCode());

        Integer stock = jdbc.queryForObject("select quantity from stock where product_id = ?", Integer.class, PRODUCT_ID);
        Integer reservations = jdbc.queryForObject("select count(*) from reservation where product_id = ?", Integer.class, PRODUCT_ID);
        assertThat(stock).isGreaterThanOrEqualTo(0);
        assertThat(reservations).isEqualTo(10);
        assertThat(status).noneMatch(HttpStatusCode::is5xxServerError); // conflict handled, not 500
    }

    // ------------------------------------------------------------------ support

    /** Fires n calls at the same time (released together by a latch) and waits for all of them. */
    private static <T> List<T> concurrently(int n, java.util.concurrent.Callable<T> call) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(n);
        try {
            var startSignal = new CountDownLatch(1);
            List<Future<T>> futures = IntStream.range(0, n)
                    .mapToObj(i -> pool.submit(() -> {
                        startSignal.await();
                        return call.call();
                    }))
                    .toList();
            startSignal.countDown();
            var results = new java.util.ArrayList<T>(n);
            for (Future<T> f : futures) {
                results.add(f.get(30, TimeUnit.SECONDS));
            }
            return results;
        } finally {
            pool.shutdownNow();
        }
    }

    private static HttpEntity<Object> json(Object body) {
        var headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        return new HttpEntity<>(body, headers);
    }

    private static Map<String, Object> checkoutBody() { // ADJUST
        return Map.of("customerId", "c-it-1",
                "items", List.of(Map.of("sku", "SKU-1", "quantity", 1)),
                "zip", "01001000");
    }
}
