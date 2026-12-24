package com.example.checkout;

import java.math.BigDecimal;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class PaymentClient {
    private static final Logger log = LoggerFactory.getLogger(PaymentClient.class);
    private final RestClient rest;

    public PaymentClient(RestClient.Builder builder, @Value("${partners.payment:http://localhost:8089}") String url) {
        this.rest = builder.baseUrl(url).build();
    }

    public boolean charge(String orderId, BigDecimal amount) {
        try {
            rest.post().uri("/charges").header("Idempotency-Key", orderId)
                    .body(Map.of("orderId", orderId, "amount", amount)).retrieve().toBodilessEntity();
            return true;
        } catch (Exception e) {
            log.error("payment failed for order {}", orderId, e);
            return false;
        }
    }
}
