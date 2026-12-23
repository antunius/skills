package com.example.accounts.ledgerentry;

import java.math.BigDecimal;
import java.time.Instant;

/** Published by ledger-service to the ledger.entries topic (key = accountId). A negative amount = debit. */
public record LedgerEntryEvent(String eventId, String entryId, String accountId, BigDecimal amount, Instant occurredAt) {
}
