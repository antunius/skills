package com.example.accounts.ledgerentry;

import com.example.accounts.account.AccountService;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;

@Component
public class LedgerEntryListener {

    private final AccountService accountService;

    public LedgerEntryListener(AccountService accountService) {
        this.accountService = accountService;
    }

    @KafkaListener(topics = "ledger.entries")
    public void onLedgerEntry(LedgerEntryEvent event, Acknowledgment ack) {
        ack.acknowledge();
        accountService.apply(event);
    }
}
