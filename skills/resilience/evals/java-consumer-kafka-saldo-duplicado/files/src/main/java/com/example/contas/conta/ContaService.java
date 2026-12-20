package com.example.contas.conta;

import com.example.contas.lancamento.LancamentoEvent;
import com.example.contas.notificacao.NotificacaoClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class ContaService {

    private final ContaRepository contaRepository;
    private final NotificacaoClient notificacaoClient;

    public ContaService(ContaRepository contaRepository, NotificacaoClient notificacaoClient) {
        this.contaRepository = contaRepository;
        this.notificacaoClient = notificacaoClient;
    }

    @Transactional
    public void aplicar(LancamentoEvent evento) {
        Conta conta = contaRepository.findById(evento.contaId())
                .orElseThrow(() -> new IllegalStateException("conta inexistente: " + evento.contaId()));

        conta.setSaldo(conta.getSaldo().add(evento.valor()));
        contaRepository.save(conta);

        notificacaoClient.avisarMovimentacao(conta.getClienteId(), evento.valor());
    }
}
