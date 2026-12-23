package com.example.accounts.account;

import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import java.math.BigDecimal;

@Entity
public class Account {

    @Id
    private String id;

    private String customerId;
    private BigDecimal balance = BigDecimal.ZERO;

    protected Account() {
    }

    public Account(String id, String customerId) {
        this.id = id;
        this.customerId = customerId;
    }

    public String getId() { return id; }
    public String getCustomerId() { return customerId; }
    public BigDecimal getBalance() { return balance; }
    public void setBalance(BigDecimal balance) { this.balance = balance; }
}
