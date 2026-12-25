package com.example.orders;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.ResponseStatus;

/** The reason comes from the provider: INSUFFICIENT_FUNDS, FRAUD_SUSPECTED, CARD_EXPIRED or a free text. */
@ResponseStatus(HttpStatus.PAYMENT_REQUIRED)
class PaymentDeclined extends RuntimeException {
    final String reason;

    PaymentDeclined(String reason) {
        super("payment declined");
        this.reason = reason;
    }
}
