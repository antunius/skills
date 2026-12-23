package com.example.store;

import io.github.resilience4j.circuitbreaker.annotation.CircuitBreaker;
import io.github.resilience4j.retry.annotation.Retry;
import org.springframework.retry.annotation.Retryable;
import org.springframework.stereotype.Component;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestTemplate;

@Component
public class PaymentGateway {
    private final RestTemplate rest;

    public PaymentGateway(RestTemplate rest) {
        this.rest = rest;
    }

    @Retry(name = "payment")
    @CircuitBreaker(name = "payment")
    public Receipt charge(Charge charge) {
        return rest.postForObject("/charges", charge, Receipt.class);
    }

    @Retryable(retryFor = ResourceAccessException.class, maxAttempts = 3)
    public PaymentStatus getStatus(String id) {
        return rest.getForObject("/charges/{id}", PaymentStatus.class, id);
    }
}
