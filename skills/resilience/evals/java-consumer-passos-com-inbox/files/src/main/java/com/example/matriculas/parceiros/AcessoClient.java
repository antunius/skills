package com.example.matriculas.parceiros;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class AcessoClient {

    private final RestClient http;

    public AcessoClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://acesso.internal:8080").build();
    }

    public void liberar(String matriculaId, String alunoId) {
        http.post().uri("/acessos").body(Map.of("matriculaId", matriculaId, "alunoId", alunoId)).retrieve().toBodilessEntity();
    }
}
