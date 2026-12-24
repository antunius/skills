package com.example.checkout.shipping;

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

    public ShippingQuote quote(ShippingQuoteRequest request) {
        return restTemplate.postForObject(baseUrl + "/v1/quotes", request, ShippingQuote.class);
    }
}
