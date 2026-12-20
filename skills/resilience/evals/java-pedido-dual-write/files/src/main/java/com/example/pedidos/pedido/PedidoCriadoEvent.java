package com.example.pedidos.pedido;

import java.math.BigDecimal;
import java.util.List;

public record PedidoCriadoEvent(Long pedidoId, String clienteId, BigDecimal total, List<Item> itens) {
    public record Item(String sku, int quantidade) {}
}
