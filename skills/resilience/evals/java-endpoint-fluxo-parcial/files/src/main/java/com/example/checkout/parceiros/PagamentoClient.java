package com.example.checkout.parceiros;

import java.math.BigDecimal;
import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class PagamentoClient {

    private final RestClient http;

    public PagamentoClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://pagamento.internal:8080").build();
    }

    public void cobrar(Long pedidoId, BigDecimal valor) {
        http.post().uri("/cobrancas").body(Map.of("pedidoId", pedidoId, "valor", valor)).retrieve().toBodilessEntity();
    }
}
