package com.example.store;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

@Component
public class PaymentListener {
    private final AccountRepository accounts;
    private final InboxRepository inbox;

    public PaymentListener(AccountRepository accounts, InboxRepository inbox) {
        this.accounts = accounts;
        this.inbox = inbox;
    }

    @KafkaListener(topics = "payments", groupId = "store")
    @Transactional
    public void on(PaymentApproved e, Acknowledgment ack) {
        if (inbox.register(e.eventId()) > 0) {      // insert ... on conflict do nothing
            accounts.credit(e.accountId(), e.amount());
        }
        ack.acknowledge();
    }
}
