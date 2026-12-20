package com.example.checkout.checkout;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotEmpty;
import java.util.List;

public record CheckoutRequest(@NotBlank String clienteId, @NotBlank String cepDestino, @NotEmpty List<ItemCarrinho> itens) {
}
