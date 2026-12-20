package com.example.loja.pedido;

import java.math.BigDecimal;
import java.time.Instant;

public record PedidoResponse(Long id, String status, BigDecimal total, Instant criadoEm) {
    static PedidoResponse de(Pedido p) {
        return new PedidoResponse(p.getId(), p.getStatus(), p.getTotal(), p.getCriadoEm());
    }
}
