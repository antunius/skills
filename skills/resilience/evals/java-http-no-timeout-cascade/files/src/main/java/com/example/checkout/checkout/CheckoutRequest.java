package com.example.checkout.checkout;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotEmpty;
import java.util.List;

public record CheckoutRequest(@NotBlank String customerId, @NotBlank String destinationZip, @NotEmpty List<CartItem> items) {
}
