package com.exemplo.loja;

import io.github.resilience4j.circuitbreaker.annotation.CircuitBreaker;
import io.github.resilience4j.retry.annotation.Retry;
import org.springframework.retry.annotation.Retryable;
import org.springframework.stereotype.Component;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestTemplate;

@Component
public class PagamentoGateway {
    private final RestTemplate rest;

    public PagamentoGateway(RestTemplate rest) {
        this.rest = rest;
    }

    @Retry(name = "pagamento")
    @CircuitBreaker(name = "pagamento")
    public Recibo cobrar(Cobranca cobranca) {
        return rest.postForObject("/cobrancas", cobranca, Recibo.class);
    }

    @Retryable(retryFor = ResourceAccessException.class, maxAttempts = 3)
    public StatusPagamento consultar(String id) {
        return rest.getForObject("/cobrancas/{id}", StatusPagamento.class, id);
    }
}
