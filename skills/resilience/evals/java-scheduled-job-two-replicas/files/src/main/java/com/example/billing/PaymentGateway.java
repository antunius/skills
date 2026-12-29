package com.example.billing;

import java.math.BigDecimal;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class PaymentGateway {

    public record ChargeRequest(Long customerId, BigDecimal amount) {}

    public record ChargeResponse(String id) {}

    private final RestTemplate gatewayRestTemplate;

    public PaymentGateway(RestTemplate gatewayRestTemplate) {
        this.gatewayRestTemplate = gatewayRestTemplate;
    }

    public String charge(Long customerId, BigDecimal amount) {
        return gatewayRestTemplate
                .postForObject("/charges", new ChargeRequest(customerId, amount), ChargeResponse.class)
                .id();
    }
}
