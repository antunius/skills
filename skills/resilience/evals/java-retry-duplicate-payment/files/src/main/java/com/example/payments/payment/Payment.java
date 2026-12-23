package com.example.payments.payment;

import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import java.time.Instant;

@Entity
public class Payment {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private Long orderId;
    private long amountCents;
    private String chargeId;

    @Enumerated(EnumType.STRING)
    private PaymentStatus status;

    private Instant createdAt = Instant.now();

    protected Payment() {
    }

    public Payment(Long orderId, long amountCents, String chargeId, PaymentStatus status) {
        this.orderId = orderId;
        this.amountCents = amountCents;
        this.chargeId = chargeId;
        this.status = status;
    }

    public Long getId() { return id; }
    public Long getOrderId() { return orderId; }
    public long getAmountCents() { return amountCents; }
    public String getChargeId() { return chargeId; }
    public PaymentStatus getStatus() { return status; }
}
