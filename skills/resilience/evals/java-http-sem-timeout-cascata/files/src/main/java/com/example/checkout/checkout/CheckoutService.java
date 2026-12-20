package com.example.checkout.checkout;

import com.example.checkout.frete.CotacaoFrete;
import com.example.checkout.frete.CotacaoFreteRequest;
import com.example.checkout.frete.FreteClient;
import java.math.BigDecimal;
import org.springframework.stereotype.Service;

@Service
public class CheckoutService {

    private static final String CEP_CD = "06454-000";

    private final FreteClient freteClient;

    public CheckoutService(FreteClient freteClient) {
        this.freteClient = freteClient;
    }

    public ResumoCheckout resumir(CheckoutRequest request) {
        BigDecimal subtotal = request.itens().stream()
                .map(i -> i.precoUnitario().multiply(BigDecimal.valueOf(i.quantidade())))
                .reduce(BigDecimal.ZERO, BigDecimal::add);
        BigDecimal peso = request.itens().stream()
                .map(i -> i.pesoKg().multiply(BigDecimal.valueOf(i.quantidade())))
                .reduce(BigDecimal.ZERO, BigDecimal::add);

        CotacaoFrete cotacao = freteClient.cotar(new CotacaoFreteRequest(CEP_CD, request.cepDestino(), peso, subtotal));

        return new ResumoCheckout(subtotal, cotacao.valor(), cotacao.prazoDias(), subtotal.add(cotacao.valor()));
    }
}
