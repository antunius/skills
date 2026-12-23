package com.example.checkout.partners;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class DeliveryClient {

    private final RestClient http;

    public DeliveryClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://delivery.internal:8080").build();
    }

    public void schedule(Long orderId, String zip) {
        http.post().uri("/deliveries").body(Map.of("orderId", orderId, "zip", zip)).retrieve().toBodilessEntity();
    }
}
