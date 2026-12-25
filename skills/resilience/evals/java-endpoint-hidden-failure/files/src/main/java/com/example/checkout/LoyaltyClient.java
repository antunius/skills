package com.example.checkout;

import java.math.BigDecimal;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class LoyaltyClient {
    private final RestClient rest;

    public LoyaltyClient(RestClient.Builder builder, @Value("${partners.loyalty:http://localhost:8089}") String url) {
        this.rest = builder.baseUrl(url).build();
    }

    @Async
    public void addPoints(String customerId, BigDecimal amount) {
        rest.post().uri("/points").body(Map.of("customerId", customerId, "amount", amount))
                .retrieve().toBodilessEntity();
    }
}
