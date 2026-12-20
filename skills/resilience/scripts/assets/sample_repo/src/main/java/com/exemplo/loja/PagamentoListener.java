package com.exemplo.loja;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;

@Component
public class PagamentoListener {
    private final ContaRepository contas;

    public PagamentoListener(ContaRepository contas) {
        this.contas = contas;
    }

    @KafkaListener(topics = "pagamentos", groupId = "loja")
    public void on(PagamentoAprovado e, Acknowledgment ack) {
        ack.acknowledge();
        contas.creditar(e.contaId(), e.valor());
    }
}
