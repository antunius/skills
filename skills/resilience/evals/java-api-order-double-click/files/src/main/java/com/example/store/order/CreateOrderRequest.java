package com.example.store.order;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import java.math.BigDecimal;

public record CreateOrderRequest(@NotBlank String customerId, @NotBlank String cartId, @NotNull @Positive BigDecimal total) {
}
