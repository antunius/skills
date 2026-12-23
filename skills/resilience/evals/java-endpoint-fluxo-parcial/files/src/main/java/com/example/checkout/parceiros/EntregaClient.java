package com.example.checkout.parceiros;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class EntregaClient {

    private final RestClient http;

    public EntregaClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://entrega.internal:8080").build();
    }

    public void agendar(Long pedidoId, String cep) {
        http.post().uri("/entregas").body(Map.of("pedidoId", pedidoId, "cep", cep)).retrieve().toBodilessEntity();
    }
}
