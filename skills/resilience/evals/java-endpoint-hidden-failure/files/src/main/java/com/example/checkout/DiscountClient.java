package com.example.checkout;

import java.math.BigDecimal;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class DiscountClient {
    private static final Logger log = LoggerFactory.getLogger(DiscountClient.class);
    private final RestClient rest;

    public DiscountClient(RestClient.Builder builder, @Value("${partners.discount:http://localhost:8089}") String url) {
        this.rest = builder.baseUrl(url).build();
    }

    public BigDecimal discountFor(String customerId) {
        try {
            return rest.get().uri("/discounts/{id}", customerId).retrieve().body(BigDecimal.class);
        } catch (Exception e) {
            log.warn("discount unavailable", e);
            return BigDecimal.ZERO;
        }
    }
}
