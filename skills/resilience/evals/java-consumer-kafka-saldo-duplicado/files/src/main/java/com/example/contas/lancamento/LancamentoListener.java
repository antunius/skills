package com.example.contas.lancamento;

import com.example.contas.conta.ContaService;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;

@Component
public class LancamentoListener {

    private final ContaService contaService;

    public LancamentoListener(ContaService contaService) {
        this.contaService = contaService;
    }

    @KafkaListener(topics = "ledger.lancamentos")
    public void onLancamento(LancamentoEvent evento, Acknowledgment ack) {
        ack.acknowledge();
        contaService.aplicar(evento);
    }
}
