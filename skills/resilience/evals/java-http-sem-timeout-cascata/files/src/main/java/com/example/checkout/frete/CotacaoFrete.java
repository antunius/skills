package com.example.checkout.frete;

import java.math.BigDecimal;

public record CotacaoFrete(String servico, BigDecimal valor, int prazoDias) {
}
