package com.example.checkout.pedido;

import java.math.BigDecimal;

public record NovoPedido(String sku, int quantidade, BigDecimal valor, String cep, String email) {
}
