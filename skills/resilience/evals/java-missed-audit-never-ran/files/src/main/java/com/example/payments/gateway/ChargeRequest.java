package com.example.payments.gateway;

public record ChargeRequest(long amountCents, String currency, String cardToken, String description) {
}
