package com.example.matriculas.parceiros;

import java.math.BigDecimal;
import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class CobrancaClient {

    private final RestClient http;

    public CobrancaClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://cobranca.internal:8080").build();
    }

    public void cobrarTaxa(String matriculaId, BigDecimal valor) {
        http.post().uri("/taxas").body(Map.of("matriculaId", matriculaId, "valor", valor)).retrieve().toBodilessEntity();
    }
}
