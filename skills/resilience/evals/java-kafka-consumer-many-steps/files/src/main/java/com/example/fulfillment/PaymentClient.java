package com.example.fulfillment;

import java.util.Map;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class PaymentClient {

    private final RestTemplate restTemplate;
    private final String baseUrl;

    public PaymentClient(RestTemplate restTemplate, @Value("${payment.base-url}") String baseUrl) {
        this.restTemplate = restTemplate;
        this.baseUrl = baseUrl;
    }

    public void charge(OrderPlaced order) {
        restTemplate.postForObject(baseUrl + "/charges", Map.of("orderId", order.orderId(), "amount", order.total()), Map.class);
    }
}
