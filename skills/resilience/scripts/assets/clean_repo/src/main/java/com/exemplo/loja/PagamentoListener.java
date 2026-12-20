package com.exemplo.loja;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

@Component
public class PagamentoListener {
    private final ContaRepository contas;
    private final InboxRepository inbox;

    public PagamentoListener(ContaRepository contas, InboxRepository inbox) {
        this.contas = contas;
        this.inbox = inbox;
    }

    @KafkaListener(topics = "pagamentos", groupId = "loja")
    @Transactional
    public void on(PagamentoAprovado e, Acknowledgment ack) {
        if (inbox.registrar(e.eventId()) > 0) {      // insert ... on conflict do nothing
            contas.creditar(e.contaId(), e.valor());
        }
        ack.acknowledge();
    }
}
