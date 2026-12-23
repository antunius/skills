package com.example.payments.gateway;

import io.github.resilience4j.retry.annotation.Retry;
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
        return gatewayRestTemplate.postForObject("/v1/charges", request, ChargeResponse.class);
    }
}
