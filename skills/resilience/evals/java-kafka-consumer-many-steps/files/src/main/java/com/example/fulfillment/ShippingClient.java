package com.example.fulfillment;

import java.util.Map;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class ShippingClient {

    private final RestTemplate restTemplate;
    private final String baseUrl;

    public ShippingClient(RestTemplate restTemplate, @Value("${shipping.base-url}") String baseUrl) {
        this.restTemplate = restTemplate;
        this.baseUrl = baseUrl;
    }

    public void schedule(OrderPlaced order) {
        restTemplate.postForObject(baseUrl + "/shipments", Map.of("orderId", order.orderId(), "sku", order.sku()), Map.class);
    }
}
