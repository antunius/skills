package com.exemplo.app.outbox; // AJUSTE

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Publica o outbox no Kafka (polling). Requer @EnableScheduling.
 *
 * - "for update skip locked": várias instâncias rodam o relay sem pegar a mesma linha.
 * - Marca published_at só DEPOIS do ack do broker; crash entre o ack e o commit = publica de novo
 *   (at-least-once). Por isso o consumidor precisa ser idempotente (inbox por event_id).
 * - Chave da mensagem = aggregate_id: eventos do mesmo agregado vão para a mesma partição.
 * - Ordem por agregado com várias instâncias: skip locked pode publicar o evento 2 antes do 1 do mesmo
 *   agregado. Se a ordem importa, rode o relay numa instância só (ShedLock/líder) ou versione o evento
 *   e descarte o obsoleto no consumidor.
 * - Producer: acks=all, enable.idempotence=true, max.block.ms/delivery.timeout.ms curtos (broker fora
 *   não pode prender o relay por minutos).
 * Alternativas sem polling: Debezium (CDC) com outbox event router, ou Spring Modulith.
 */
@Component
public class OutboxRelay {

    private static final Logger log = LoggerFactory.getLogger(OutboxRelay.class);
    private static final int LOTE = 100;
    private static final int MAX_LOTES_POR_CICLO = 50;

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final KafkaTemplate<String, String> kafka;

    public OutboxRelay(JdbcTemplate jdbc, PlatformTransactionManager txManager, KafkaTemplate<String, String> kafka) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.tx.setTimeout(30); // s: um lote não segura os locks para sempre
        this.kafka = kafka;
    }

    @Scheduled(fixedDelayString = "${outbox.relay.interval-ms:500}")
    public void publicarPendentes() {
        for (int i = 0; i < MAX_LOTES_POR_CICLO; i++) {
            Integer publicados = tx.execute(status -> publicarLote());
            if (publicados == null || publicados < LOTE) {
                return; // drenou (ou parou num erro): espera o próximo ciclo
            }
        }
    }

    /** Um lote numa transação: trava as linhas, publica uma a uma esperando o ack e marca como publicadas. */
    private int publicarLote() {
        List<Pendente> pendentes = jdbc.query("""
                select id, event_id, aggregate_type, aggregate_id, event_type, payload::text as payload
                  from outbox
                 where published_at is null
                 order by id
                 limit ?
                   for update skip locked
                """,
                (rs, n) -> new Pendente(rs.getLong("id"), rs.getString("event_id"), rs.getString("aggregate_type"),
                        rs.getString("aggregate_id"), rs.getString("event_type"), rs.getString("payload")),
                LOTE);

        int publicados = 0;
        for (Pendente p : pendentes) {
            try {
                var record = new ProducerRecord<String, String>(topico(p), p.aggregateId(), p.payload());
                record.headers().add("eventId", p.eventId().getBytes(StandardCharsets.UTF_8));
                record.headers().add("eventType", p.eventType().getBytes(StandardCharsets.UTF_8));
                kafka.send(record).get(10, TimeUnit.SECONDS); // espera o ack: sem ack, não marca
                jdbc.update("update outbox set published_at = now(), attempts = attempts + 1, last_error = null where id = ?",
                        p.id());
                publicados++;
            } catch (Exception e) {
                if (e instanceof InterruptedException) {
                    Thread.currentThread().interrupt();
                }
                // para o lote aqui para não publicar eventos seguintes do mesmo agregado fora de ordem;
                // os já publicados neste lote ficam marcados (commit da transação)
                log.warn("falha ao publicar outbox id={} eventType={}: {}", p.id(), p.eventType(), e.toString());
                jdbc.update("update outbox set attempts = attempts + 1, last_error = ? where id = ?",
                        truncar(e.toString()), p.id());
                return -1;
            }
        }
        return publicados;
    }

    /** Limpeza: publicados há mais de 7 dias, em lotes. */
    @Scheduled(cron = "${outbox.cleanup-cron:0 0 3 * * *}")
    public void limparPublicados() {
        int removidos;
        do {
            removidos = jdbc.update("""
                    delete from outbox
                     where id in (select id from outbox
                                   where published_at < now() - interval '7 days'
                                   limit 1000)
                    """);
        } while (removidos == 1000);
        log.info("outbox: limpeza concluída");
    }

    private static String topico(Pendente p) {
        return p.aggregateType() + ".eventos"; // AJUSTE: convenção de tópicos do projeto (pedido -> pedido.eventos)
    }

    private static String truncar(String s) {
        return s.length() <= 1000 ? s : s.substring(0, 1000);
    }

    private record Pendente(long id, String eventId, String aggregateType, String aggregateId,
                            String eventType, String payload) {}
}
