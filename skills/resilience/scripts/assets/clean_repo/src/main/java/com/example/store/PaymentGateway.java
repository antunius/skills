package com.example.store;

import io.github.resilience4j.circuitbreaker.CallNotPermittedException;
import io.github.resilience4j.circuitbreaker.annotation.CircuitBreaker;
import io.github.resilience4j.retry.annotation.Retry;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.retry.annotation.Backoff;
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

    // the same Idempotency-Key on every attempt: the provider returns the stored response
    @Retry(name = "payment")
    @CircuitBreaker(name = "payment", fallbackMethod = "pending")
    public Receipt charge(Charge charge) {
        var headers = new HttpHeaders();
        headers.set("Idempotency-Key", charge.orderId());
        return rest.postForObject("/charges", new HttpEntity<>(charge, headers), Receipt.class);
    }

    private Receipt pending(Charge charge, CallNotPermittedException e) {
        return Receipt.pending(charge.orderId());
    }

    @Retryable(retryFor = ResourceAccessException.class, maxAttempts = 3,
               backoff = @Backoff(delay = 200, multiplier = 2, random = true))
    public PaymentStatus getStatus(String id) {
        return rest.getForObject("/charges/{id}", PaymentStatus.class, id);
    }
}
