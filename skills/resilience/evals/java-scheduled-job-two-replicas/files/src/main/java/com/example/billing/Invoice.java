package com.example.billing;

import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import java.math.BigDecimal;
import java.time.LocalDate;

@Entity
public class Invoice {

    public enum Status { DUE, PAID, FAILED }

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;
    private Long customerId;
    private BigDecimal amount;
    private LocalDate dueDate;
    @Enumerated(EnumType.STRING)
    private Status status = Status.DUE;
    private String chargeId;

    protected Invoice() {
    }

    public Invoice(Long customerId, BigDecimal amount, LocalDate dueDate) {
        this.customerId = customerId;
        this.amount = amount;
        this.dueDate = dueDate;
    }

    public void paid(String chargeId) {
        this.status = Status.PAID;
        this.chargeId = chargeId;
    }

    public void failed() {
        this.status = Status.FAILED;
    }

    public Long getId() {
        return id;
    }

    public Long getCustomerId() {
        return customerId;
    }

    public BigDecimal getAmount() {
        return amount;
    }

    public Status getStatus() {
        return status;
    }
}
