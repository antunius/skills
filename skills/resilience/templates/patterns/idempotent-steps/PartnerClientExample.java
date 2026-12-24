package com.example.app; // ADJUST

import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

/**
 * Call that can be repeated and that only counts as done when the partner says so.
 *
 * - Idempotency-Key: derived from the order, the same on every attempt. Confirm with the partner that it is honored and for
 *   how long; without that, a lost response becomes a second charge.
 * - A 200 is not a confirmation: the body is. An error or an empty body goes up as an exception.
 * - The RestTemplate needs connect and read timeouts (references/java-spring.md §2).
 */
@Component
public class PaymentClient {

    private final RestTemplate restTemplate;
    private final String baseUrl;

    public PaymentClient(RestTemplate restTemplate, @Value("${payment.base-url}") String baseUrl) {
        this.restTemplate = restTemplate;
        this.baseUrl = baseUrl;
    }

    public void charge(OrderPlaced order) {
        var headers = new HttpHeaders();
        headers.set("Idempotency-Key", "charge-" + order.orderId());
        var request = new HttpEntity<>(Map.of("orderId", order.orderId(), "amount", order.total()), headers);
        Map<?, ?> response = restTemplate.postForObject(baseUrl + "/charges", request, Map.class);
        if (response == null || !"APPROVED".equals(response.get("status"))) {            // ADJUST: the partner's contract
            throw new IllegalStateException("charge of order " + order.orderId() + " not confirmed: " + response);
        }
    }
}
