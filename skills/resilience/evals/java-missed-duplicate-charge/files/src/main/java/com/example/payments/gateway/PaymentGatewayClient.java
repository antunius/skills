package com.example.payments.gateway;

import io.github.resilience4j.retry.annotation.Retry;
import java.util.UUID;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class PaymentGatewayClient {

    private final RestTemplate gatewayRestTemplate;

    public PaymentGatewayClient(RestTemplate gatewayRestTemplate) {
        this.gatewayRestTemplate = gatewayRestTemplate;
    }

    @Retry(name = "gateway")
    public ChargeResponse charge(ChargeRequest request) {
        HttpHeaders headers = new HttpHeaders();
        headers.set("Idempotency-Key", UUID.randomUUID().toString());
        return gatewayRestTemplate.postForObject("/v1/charges", new HttpEntity<>(request, headers), ChargeResponse.class);
    }
}
