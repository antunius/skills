package com.example.checkout.parceiros;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class EstoqueClient {

    private final RestClient http;

    public EstoqueClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://estoque.internal:8080").build();
    }

    public void reservar(Long pedidoId, String sku, int quantidade) {
        http.post().uri("/reservas").body(Map.of("pedidoId", pedidoId, "sku", sku, "quantidade", quantidade)).retrieve().toBodilessEntity();
    }
}
