package com.example.checkout;

import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class StockClient {
    private final RestClient rest;

    public StockClient(RestClient.Builder builder, @Value("${partners.stock:http://localhost:8089}") String url) {
        this.rest = builder.baseUrl(url).build();
    }

    public void reserve(String orderId, String sku, int quantity) {
        rest.post().uri("/reservations").body(Map.of("orderId", orderId, "sku", sku, "quantity", quantity))
                .retrieve().toBodilessEntity();
    }
}
