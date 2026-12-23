package com.exemplo.app.pedido; // AJUSTE

import com.exemplo.app.inbox.InboxRepository; // AJUSTE
import com.exemplo.app.saga.SagaDefinition;
import com.exemplo.app.saga.SagaDefinition.Contexto;
import com.exemplo.app.saga.SagaDefinition.Passo;
import com.exemplo.app.saga.SagaDefinition.RecusaDefinitiva;
import com.exemplo.app.saga.SagaDefinition.Tipo;
import com.exemplo.app.saga.SagaOrchestrator;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import java.util.function.Function;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.client.HttpClientErrorException;
import org.springframework.web.client.RestClient;

/**
 * Exemplo: pedido → reserva de estoque → cobrança → entrega → confirmação + e-mail.
 *
 * ANTES: os passos rodavam em sequência no método do endpoint (ou do listener).
 * DEPOIS: o endpoint/listener só grava pedido + saga e responde; o SagaOrchestrator executa os passos.
 * O endpoint devolve 202 com o pedido em PROCESSANDO, e o cliente consulta o status.
 */
@Configuration
public class PedidoSagaExemplo {

    public static final String TIPO = "pedido";

    /** O RestClient precisa de connect/read timeout, e a soma deles menor que a LEASE do orquestrador. */
    @Bean
    SagaDefinition pedidoSaga(JdbcTemplate jdbc, RestClient parceiros) {
        return new SagaDefinition(TIPO, Duration.ofMinutes(10), List.of( // AJUSTE: prazo de negócio
                // primeiro passo = último a ser compensado: o pedido só vira CANCELADO com tudo desfeito
                passo("pedido", Tipo.COMPENSAVEL,
                        ctx -> null,
                        ctx -> mudarStatus(jdbc, ctx.chaveNegocio(), "CANCELADO")),
                passo("estoque", Tipo.COMPENSAVEL,
                        ctx -> post(parceiros, "/estoque/reservas", ctx.chave(), ctx.payload()),
                        ctx -> post(parceiros, "/estoque/reservas/cancelamentos", ctx.chaveCompensacao(), original(ctx))),
                passo("pagamento", Tipo.PONTO_SEM_VOLTA,
                        ctx -> post(parceiros, "/cobrancas", ctx.chave(), ctx.payload()),
                        ctx -> post(parceiros, "/cobrancas/estornos", ctx.chaveCompensacao(), original(ctx))),
                passo("entrega", Tipo.REPETIVEL,
                        ctx -> post(parceiros, "/entregas", ctx.chave(), ctx.payload()),
                        ctx -> { }),
                // passo local. O e-mail sai daqui pelo outbox (patterns/outbox), nunca antes do ponto sem volta
                passo("confirmacao", Tipo.REPETIVEL,
                        ctx -> {
                            mudarStatus(jdbc, ctx.chaveNegocio(), "CONFIRMADO");
                            return null;
                        },
                        ctx -> { })));
    }

    /** Condicional: repetir não tem efeito, e um estado final nunca é sobrescrito. */
    private static void mudarStatus(JdbcTemplate jdbc, String pedidoId, String status) {
        jdbc.update("update pedido set status = ? where id = ? and status = 'PROCESSANDO'", status, pedidoId);
    }

    /** O destino cancela pela chave original, mesmo que nunca a tenha visto. */
    private static Map<String, String> original(Contexto ctx) {
        return Map.of("chaveOriginal", ctx.chave());
    }

    private static String post(RestClient http, String uri, String chave, Object corpo) {
        try {
            return http.post().uri(uri)
                    .header("Idempotency-Key", chave)
                    .header("Content-Type", "application/json")
                    .body(corpo)
                    .retrieve().body(String.class);
        } catch (HttpClientErrorException e) {
            // 408/409/425/429 = tente depois (409: a mesma chave ainda está em processamento lá).
            // 401/403 = credencial nossa, não recusa do negócio: repete e acaba em alerta.  AJUSTE ao contrato
            if (List.of(401, 403, 408, 409, 425, 429).contains(e.getStatusCode().value())) {
                throw e;
            }
            throw new RecusaDefinitiva(uri + " respondeu " + e.getStatusCode().value(), e);
        }
    }

    private static Passo passo(String nome, Tipo tipo, Function<Contexto, String> executar, Consumer<Contexto> compensar) {
        return new Passo() {
            @Override public String nome() { return nome; }
            @Override public Tipo tipo() { return tipo; }
            @Override public String executar(Contexto ctx) { return executar.apply(ctx); }
            @Override public void compensar(Contexto ctx) { compensar.accept(ctx); }
        };
    }

    /** Entrada pelo endpoint e pelo Kafka: nenhuma chamada remota aqui. */
    @Service
    public static class PedidoEntrada {

        private final JdbcTemplate jdbc;
        private final InboxRepository inbox;
        private final SagaOrchestrator sagas;

        public PedidoEntrada(JdbcTemplate jdbc, InboxRepository inbox, SagaOrchestrator sagas) {
            this.jdbc = jdbc;
            this.inbox = inbox;
            this.sagas = sagas;
        }

        /** Chamado pelo controller, que responde 202. pedidoId vem do cliente ou da Idempotency-Key. */
        @Transactional
        public void receber(String pedidoId, String payloadJson) {
            jdbc.update("insert into pedido (id, status) values (?, 'PROCESSANDO') on conflict (id) do nothing", pedidoId);
            sagas.iniciar(TIPO, pedidoId, payloadJson);
        }

        /** inbox + pedido + saga num commit só. Dura milissegundos: não estoura max.poll.interval.ms. */
        @KafkaListener(topics = "pedidos.recebidos", groupId = "pedido-service") // AJUSTE
        @Transactional
        public void onPedidoRecebido(PedidoRecebido evento) {
            if (inbox.registrar("pedido-service.recebidos", evento.eventId(), "pedidos.recebidos", 0, 0) == 0) {
                return;
            }
            receber(evento.pedidoId(), evento.payloadJson());
        }
    }

    public record PedidoRecebido(String eventId, String pedidoId, String payloadJson) {}
}
