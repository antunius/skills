package com.example.pagamentos.gateway;

import io.github.resilience4j.retry.annotation.Retry;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class GatewayPagamentoClient {

    private final RestTemplate gatewayRestTemplate;

    public GatewayPagamentoClient(RestTemplate gatewayRestTemplate) {
        this.gatewayRestTemplate = gatewayRestTemplate;
    }

    @Retry(name = "gateway")
    public CobrancaResponse cobrar(CobrancaRequest request) {
        return gatewayRestTemplate.postForObject("/v1/charges", request, CobrancaResponse.class);
    }
}
