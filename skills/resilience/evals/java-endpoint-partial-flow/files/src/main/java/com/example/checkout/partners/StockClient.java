package com.example.checkout.partners;

import java.util.Map;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class StockClient {

    private final RestClient http;

    public StockClient(RestClient.Builder builder) {
        this.http = builder.baseUrl("http://stock.internal:8080").build();
    }

    public void reserve(Long orderId, String sku, int quantity) {
        http.post().uri("/reservations").body(Map.of("orderId", orderId, "sku", sku, "quantity", quantity)).retrieve().toBodilessEntity();
    }
}
