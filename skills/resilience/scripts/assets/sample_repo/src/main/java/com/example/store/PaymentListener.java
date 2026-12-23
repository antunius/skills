package com.example.store;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;

@Component
public class PaymentListener {
    private final AccountRepository accounts;

    public PaymentListener(AccountRepository accounts) {
        this.accounts = accounts;
    }

    @KafkaListener(topics = "payments", groupId = "store")
    public void on(PaymentApproved e, Acknowledgment ack) {
        ack.acknowledge();
        accounts.credit(e.accountId(), e.amount());
    }
}
