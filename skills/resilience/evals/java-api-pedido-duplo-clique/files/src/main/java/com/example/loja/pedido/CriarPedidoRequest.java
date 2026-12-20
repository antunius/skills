package com.example.loja.pedido;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import java.math.BigDecimal;

public record CriarPedidoRequest(@NotBlank String clienteId, @NotBlank String carrinhoId, @NotNull @Positive BigDecimal total) {
}
