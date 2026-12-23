package com.example.checkout.parceiros;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class EmailClient {

    private final RestClient http;

    public EmailClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://email.internal:8080").build();
    }

    public void confirmar(Long pedidoId, String email) {
        http.post().uri("/envios").body(Map.of("pedidoId", pedidoId, "para", email)).retrieve().toBodilessEntity();
    }
}
