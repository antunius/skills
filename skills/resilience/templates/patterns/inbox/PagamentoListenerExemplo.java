package com.exemplo.app.conta; // AJUSTE

import com.exemplo.app.inbox.InboxRepository; // AJUSTE
import java.math.BigDecimal;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.KafkaHeaders;
import org.springframework.messaging.handler.annotation.Header;
import org.springframework.messaging.handler.annotation.Payload;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

/**
 * Listener transacional com inbox. Pontos que importam:
 *  - @Transactional no listener: registro no inbox + efeito no mesmo commit do banco.
 *  - O offset é comitado pelo container DEPOIS que o método retorna (AckMode padrão; nada de
 *    enable-auto-commit=true nem ack manual antes do efeito).
 *  - Exceção = rollback do banco + DefaultErrorHandler (retry com backoff e depois DLT; ver java-spring.md §4).
 *    Configure ErrorHandlingDeserializer para que JSON inválido vá para a DLT em vez de travar a partição.
 *  - Chave de partição = contaId (ordem por agregado).
 */
@Component
public class PagamentoListenerExemplo {

    private static final Logger log = LoggerFactory.getLogger(PagamentoListenerExemplo.class);
    private static final String CONSUMER = "conta-service.pagamentos"; // AJUSTE: estável entre deploys

    private final InboxRepository inbox;
    private final JdbcTemplate jdbc;

    public PagamentoListenerExemplo(InboxRepository inbox, JdbcTemplate jdbc) {
        this.inbox = inbox;
        this.jdbc = jdbc;
    }

    @KafkaListener(topics = "pagamentos", groupId = "conta-service") // AJUSTE
    @Transactional
    public void onPagamentoAprovado(@Payload PagamentoAprovado evento,
                                    @Header(KafkaHeaders.RECEIVED_TOPIC) String topic,
                                    @Header(KafkaHeaders.RECEIVED_PARTITION) int partition,
                                    @Header(KafkaHeaders.OFFSET) long offset) {
        if (inbox.registrar(CONSUMER, evento.eventId(), topic, partition, offset) == 0) {
            log.info("evento duplicado ignorado eventId={} offset={}", evento.eventId(), offset);
            return; // já aplicado: sem efeito, o offset é comitado normalmente
        }
        // efeito: lançamento + saldo no mesmo commit do registro no inbox
        jdbc.update("insert into lancamento (event_id, conta_id, valor) values (?, ?, ?)",
                evento.eventId(), evento.contaId(), evento.valor());
        jdbc.update("update conta set saldo = saldo + ? where id = ?", evento.valor(), evento.contaId());
    }

    /**
     * Eventos fora de ordem: além da dedupe, descarte o que é mais velho que o estado atual.
     * O update condicional é atômico; 0 linhas = evento obsoleto (ou pedido inexistente).
     */
    @KafkaListener(topics = "pedidos.status", groupId = "conta-service") // AJUSTE
    @Transactional
    public void onStatusPedido(@Payload StatusPedidoMudou evento,
                               @Header(KafkaHeaders.RECEIVED_TOPIC) String topic,
                               @Header(KafkaHeaders.RECEIVED_PARTITION) int partition,
                               @Header(KafkaHeaders.OFFSET) long offset) {
        if (inbox.registrar(CONSUMER + ".status", evento.eventId(), topic, partition, offset) == 0) {
            return;
        }
        int linhas = jdbc.update("update pedido set status = ?, versao = ? where id = ? and versao < ?",
                evento.status(), evento.versao(), evento.pedidoId(), evento.versao());
        if (linhas == 0) {
            log.info("evento obsoleto descartado pedido={} versao={}", evento.pedidoId(), evento.versao());
        }
    }

    public record PagamentoAprovado(String eventId, String contaId, BigDecimal valor) {}

    public record StatusPedidoMudou(String eventId, String pedidoId, String status, long versao) {}
}
