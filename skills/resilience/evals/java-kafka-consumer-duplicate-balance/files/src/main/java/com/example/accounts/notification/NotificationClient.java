package com.example.accounts.notification;

import java.math.BigDecimal;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class NotificationClient {

    private final RestClient restClient = RestClient.create("http://notifications.internal:8080");

    public void notifyMovement(String customerId, BigDecimal amount) {
        restClient.post()
                .uri("/v1/movements")
                .body(new Notice(customerId, amount))
                .retrieve()
                .toBodilessEntity();
    }

    record Notice(String customerId, BigDecimal amount) {}
}
