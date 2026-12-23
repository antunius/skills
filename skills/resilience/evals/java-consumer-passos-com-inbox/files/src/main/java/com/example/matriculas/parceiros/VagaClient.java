package com.example.matriculas.parceiros;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class VagaClient {

    private final RestClient http;

    public VagaClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://vagas.internal:8080").build();
    }

    public void reservar(String matriculaId, String turmaId) {
        http.post().uri("/reservas").body(Map.of("matriculaId", matriculaId, "turmaId", turmaId)).retrieve().toBodilessEntity();
    }
}
