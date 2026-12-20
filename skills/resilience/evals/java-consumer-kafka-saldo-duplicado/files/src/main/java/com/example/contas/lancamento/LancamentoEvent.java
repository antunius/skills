package com.example.contas.lancamento;

import java.math.BigDecimal;
import java.time.Instant;

/** Publicado pelo ledger-service no tópico ledger.lancamentos (chave = contaId). valor negativo = débito. */
public record LancamentoEvent(String eventId, String lancamentoId, String contaId, BigDecimal valor, Instant ocorridoEm) {
}
