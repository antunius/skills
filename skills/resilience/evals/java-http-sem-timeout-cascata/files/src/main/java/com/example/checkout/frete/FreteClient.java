package com.example.checkout.frete;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

@Component
public class FreteClient {

    private final RestTemplate restTemplate;
    private final String baseUrl;

    public FreteClient(RestTemplate restTemplate, @Value("${frete.base-url}") String baseUrl) {
        this.restTemplate = restTemplate;
        this.baseUrl = baseUrl;
    }

    public CotacaoFrete cotar(CotacaoFreteRequest request) {
        return restTemplate.postForObject(baseUrl + "/v1/cotacoes", request, CotacaoFrete.class);
    }
}
