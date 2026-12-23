package com.example.checkout.partners;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class EmailClient {

    private final RestClient http;

    public EmailClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://email.internal:8080").build();
    }

    public void confirm(Long orderId, String email) {
        http.post().uri("/messages").body(Map.of("orderId", orderId, "to", email)).retrieve().toBodilessEntity();
    }
}
