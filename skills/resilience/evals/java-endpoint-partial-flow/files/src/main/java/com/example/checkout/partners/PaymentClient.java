package com.example.checkout.partners;

import java.math.BigDecimal;
import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class PaymentClient {

    private final RestClient http;

    public PaymentClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://payment.internal:8080").build();
    }

    public void charge(Long orderId, BigDecimal amount) {
        http.post().uri("/charges").body(Map.of("orderId", orderId, "amount", amount)).retrieve().toBodilessEntity();
    }
}
