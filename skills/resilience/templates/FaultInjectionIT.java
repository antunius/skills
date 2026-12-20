package com.exemplo.app; // AJUSTE: pacote do projeto (src/test/java/...)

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
 * Reproduz falhas de dependência e de concorrência num teste de integração (maturidade L1, roda no CI).
 *
 * Topologia: app (no processo do teste) -> Toxiproxy (proxy "frete") -> WireMock; Postgres direto.
 * Dependências de teste: org.testcontainers:{junit-jupiter,postgresql,toxiproxy} (o módulo toxiproxy traz o
 * cliente eu.rekawek:toxiproxy-java) e org.wiremock.integrations.testcontainers:wiremock-testcontainers-module.
 * Confira as versões no Maven Central. O schema (cobranca, estoque, reserva) vem das migrações do projeto.
 *
 * Cada teste falha ANTES da correção e passa DEPOIS: é a prova do padrão aplicado.
 */
@Testcontainers
@ActiveProfiles("test") // AJUSTE: profile de teste do projeto (não use "chaos" aqui: as URLs vêm do @DynamicPropertySource)
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
class FaultInjectionIT {

    // AJUSTE: endpoints, corpos e tabelas do projeto
    private static final String CHECKOUT = "/checkout";
    private static final String PAGAMENTOS = "/pagamentos";
    private static final String RESERVAS = "/estoque/42/reservas";
    private static final long PRODUTO_ID = 42L;

    /** Orçamento de tempo do checkout (ver resilience4j.application.yaml). */
    private static final Duration ORCAMENTO_CHECKOUT = Duration.ofMillis(2000);

    static final Network NETWORK = Network.newNetwork();

    @Container
    static final PostgreSQLContainer<?> POSTGRES = new PostgreSQLContainer<>("postgres:16-alpine") // AJUSTE: versão de produção
            .withNetwork(NETWORK)
            .withNetworkAliases("postgres");

    @Container
    static final WireMockContainer WIREMOCK = new WireMockContainer("wiremock/wiremock:3.9.1")
            .withNetwork(NETWORK)
            .withNetworkAliases("wiremock")
            // copie templates/wiremock/mappings/frete-ok.json para src/test/resources/wiremock/mappings/
            .withMappingFromResource("frete-ok", "wiremock/mappings/frete-ok.json");

    @Container
    static final ToxiproxyContainer TOXIPROXY = new ToxiproxyContainer("ghcr.io/shopify/toxiproxy:2.9.0")
            .withNetwork(NETWORK);

    /** Portas 8666–8697 do contêiner ficam expostas para proxies. */
    private static final int FRETE_PROXY_PORT = 8666;

    static Proxy freteProxy;

    @BeforeAll
    static void criarProxies() throws IOException {
        var client = new ToxiproxyClient(TOXIPROXY.getHost(), TOXIPROXY.getControlPort());
        freteProxy = client.createProxy("frete", "0.0.0.0:" + FRETE_PROXY_PORT, "wiremock:8080");
    }

    @DynamicPropertySource
    static void propriedades(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", POSTGRES::getJdbcUrl);
        registry.add("spring.datasource.username", POSTGRES::getUsername);
        registry.add("spring.datasource.password", POSTGRES::getPassword);
        // AJUSTE: nome da propriedade com a URL do cliente de frete; aponta para o PROXY, não para o WireMock
        registry.add("frete.url",
                () -> "http://" + TOXIPROXY.getHost() + ":" + TOXIPROXY.getMappedPort(FRETE_PROXY_PORT));
    }

    @Autowired TestRestTemplate rest;
    @Autowired JdbcTemplate jdbc;
    @Autowired CircuitBreakerRegistry circuitBreakers;

    @BeforeEach
    void estadoLimpo() {
        // AJUSTE: limpe só o que os testes criam (ou use @Sql)
        jdbc.update("delete from cobranca where pedido_id = 'p-it-1'");
        jdbc.update("delete from reserva where produto_id = ?", PRODUTO_ID);
        jdbc.update("update estoque set quantidade = 10 where produto_id = ?", PRODUTO_ID);
    }

    @AfterEach
    void desfazerFalhas() throws IOException {
        // a falha SEMPRE é desfeita, mesmo com o teste falhando
        for (var toxic : freteProxy.toxics().getAll()) {
            toxic.remove();
        }
        freteProxy.enable();
        circuitBreakers.circuitBreaker("frete").reset(); // AJUSTE: nome da instância
    }

    /** (1) Frete a 3 s: o checkout responde dentro do orçamento usando o fallback (frete estimado). */
    @Test
    void freteLentoRespondeDentroDoOrcamentoComFallback() throws IOException {
        freteProxy.toxics().latency("frete-lento", ToxicDirection.DOWNSTREAM, 3_000).setJitter(200);

        long inicio = System.nanoTime();
        ResponseEntity<Map> resp = rest.postForEntity(CHECKOUT, json(checkoutBody()), Map.class);
        Duration duracao = Duration.ofNanos(System.nanoTime() - inicio);

        assertThat(resp.getStatusCode().is2xxSuccessful()).isTrue();
        assertThat(duracao).isLessThan(ORCAMENTO_CHECKOUT);
        // AJUSTE: como o projeto marca o frete degradado (campo, header, status do pedido)
        assertThat(resp.getBody()).containsEntry("freteEstimado", true);
    }

    /** (2) Frete fora: depois de minimum-number-of-calls falhas o circuito abre e as chamadas falham rápido. */
    @Test
    void freteForaAbreCircuitBreaker() throws IOException {
        freteProxy.disable(); // conexão recusada

        for (int i = 0; i < 20; i++) { // > minimum-number-of-calls
            rest.postForEntity(CHECKOUT, json(checkoutBody()), String.class);
        }

        assertThat(circuitBreakers.circuitBreaker("frete").getState()).isEqualTo(CircuitBreaker.State.OPEN);

        long inicio = System.nanoTime();
        ResponseEntity<String> resp = rest.postForEntity(CHECKOUT, json(checkoutBody()), String.class);
        assertThat(resp.getStatusCode().is2xxSuccessful()).isTrue(); // fallback, não 500
        assertThat(Duration.ofNanos(System.nanoTime() - inicio)).isLessThan(Duration.ofMillis(300));
    }

    /** (3) 20 POST concorrentes com o mesmo Idempotency-Key: exatamente 1 cobrança. */
    @Test
    void requisicoesDuplicadasGeramUmaCobranca() throws Exception {
        var headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        headers.set("Idempotency-Key", "it-chave-1");
        var req = new HttpEntity<>(Map.of("pedidoId", "p-it-1", "valor", 100), headers);

        List<HttpStatusCode> status = concorrente(20, () -> rest.postForEntity(PAGAMENTOS, req, String.class).getStatusCode());

        // a invariante é o que importa; o status só confirma que ninguém recebeu 500
        Integer cobrancas = jdbc.queryForObject("select count(*) from cobranca where pedido_id = 'p-it-1'", Integer.class);
        assertThat(cobrancas).isEqualTo(1);
        assertThat(status).allMatch(s -> s.value() == 200 || s.value() == 201 || s.value() == 409);
    }

    /** (4) 20 reservas concorrentes com estoque 10: estoque nunca negativo e no máximo 10 reservas. */
    @Test
    void reservasConcorrentesNuncaDeixamEstoqueNegativo() throws Exception {
        var req = json(Map.of("quantidade", 1));

        List<HttpStatusCode> status = concorrente(20, () -> rest.postForEntity(RESERVAS, req, String.class).getStatusCode());

        Integer estoque = jdbc.queryForObject("select quantidade from estoque where produto_id = ?", Integer.class, PRODUTO_ID);
        Integer reservas = jdbc.queryForObject("select count(*) from reserva where produto_id = ?", Integer.class, PRODUTO_ID);
        assertThat(estoque).isGreaterThanOrEqualTo(0);
        assertThat(reservas).isEqualTo(10);
        assertThat(status).noneMatch(HttpStatusCode::is5xxServerError); // conflito tratado, não 500
    }

    // ------------------------------------------------------------------ apoio

    /** Dispara n chamadas ao mesmo tempo (liberadas juntas por um latch) e espera todas. */
    private static <T> List<T> concorrente(int n, java.util.concurrent.Callable<T> chamada) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(n);
        try {
            var largada = new CountDownLatch(1);
            List<Future<T>> futures = IntStream.range(0, n)
                    .mapToObj(i -> pool.submit(() -> {
                        largada.await();
                        return chamada.call();
                    }))
                    .toList();
            largada.countDown();
            var resultados = new java.util.ArrayList<T>(n);
            for (Future<T> f : futures) {
                resultados.add(f.get(30, TimeUnit.SECONDS));
            }
            return resultados;
        } finally {
            pool.shutdownNow();
        }
    }

    private static HttpEntity<Object> json(Object body) {
        var headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        return new HttpEntity<>(body, headers);
    }

    private static Map<String, Object> checkoutBody() { // AJUSTE
        return Map.of("clienteId", "c-it-1",
                "itens", List.of(Map.of("sku", "SKU-1", "quantidade", 1)),
                "cep", "01001000");
    }
}
