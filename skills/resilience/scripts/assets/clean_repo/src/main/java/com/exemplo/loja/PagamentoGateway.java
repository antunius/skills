package com.exemplo.loja;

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
public class PagamentoGateway {
    private final RestTemplate rest;

    public PagamentoGateway(RestTemplate rest) {
        this.rest = rest;
    }

    // a mesma Idempotency-Key em todas as tentativas: o provedor devolve a resposta guardada
    @Retry(name = "pagamento")
    @CircuitBreaker(name = "pagamento", fallbackMethod = "pendente")
    public Recibo cobrar(Cobranca cobranca) {
        var headers = new HttpHeaders();
        headers.set("Idempotency-Key", cobranca.pedidoId());
        return rest.postForObject("/cobrancas", new HttpEntity<>(cobranca, headers), Recibo.class);
    }

    private Recibo pendente(Cobranca cobranca, CallNotPermittedException e) {
        return Recibo.pendente(cobranca.pedidoId());
    }

    @Retryable(retryFor = ResourceAccessException.class, maxAttempts = 3,
               backoff = @Backoff(delay = 200, multiplier = 2, random = true))
    public StatusPagamento consultar(String id) {
        return rest.getForObject("/cobrancas/{id}", StatusPagamento.class, id);
    }
}
