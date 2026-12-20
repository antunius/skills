package com.example.contas.notificacao;

import java.math.BigDecimal;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class NotificacaoClient {

    private final RestClient restClient = RestClient.create("http://notificacoes.internal:8080");

    public void avisarMovimentacao(String clienteId, BigDecimal valor) {
        restClient.post()
                .uri("/v1/movimentacoes")
                .body(new Aviso(clienteId, valor))
                .retrieve()
                .toBodilessEntity();
    }

    record Aviso(String clienteId, BigDecimal valor) {}
}
