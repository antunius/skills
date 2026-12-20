package com.example.pagamentos.gateway;

public record CobrancaRequest(long amountCents, String currency, String cardToken, String description) {
}
