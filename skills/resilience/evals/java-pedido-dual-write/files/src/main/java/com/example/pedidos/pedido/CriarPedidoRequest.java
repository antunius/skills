package com.example.pedidos.pedido;

import java.math.BigDecimal;
import java.util.List;

public record CriarPedidoRequest(String clienteId, List<Item> itens) {
    public record Item(String sku, int quantidade, BigDecimal precoUnitario) {}
}
