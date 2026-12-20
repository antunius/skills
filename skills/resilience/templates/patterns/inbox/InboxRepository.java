package com.exemplo.app.inbox; // AJUSTE

import java.time.Duration;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

/**
 * Registro de mensagens já processadas (idempotent consumer).
 *
 * {@link #registrar} usa insert ... on conflict do nothing: 1 = primeira vez (aplique o efeito),
 * 0 = já processada (ignore). A unique key faz a dedupe mesmo com duas instâncias processando a mesma
 * mensagem ao mesmo tempo: a segunda espera o commit da primeira e recebe 0.
 */
@Repository
public class InboxRepository {

    private final JdbcTemplate jdbc;

    public InboxRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    /** MANDATORY: falha se chamado fora de transação — o registro precisa commitar junto com o efeito. */
    @Transactional(propagation = Propagation.MANDATORY)
    public int registrar(String consumer, String eventId, String topic, int partition, long offset) {
        return jdbc.update("""
                insert into processed_messages (consumer, event_id, topic, kafka_partition, kafka_offset)
                values (?, ?, ?, ?, ?)
                on conflict (consumer, event_id) do nothing
                """, consumer, eventId, topic, partition, offset);
    }

    /** Limpeza periódica (chame de um @Scheduled). Retenção > janela máxima de reentrega. */
    @Transactional
    public int limparAntigos(Duration retencao) {
        return jdbc.update("delete from processed_messages where processed_at < now() - ? * interval '1 second'",
                retencao.toSeconds());
    }
}
