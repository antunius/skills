package com.example.store.order;

import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.math.BigDecimal;
import java.time.Instant;

@Entity
@Table(name = "orders")
public class Order {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private String customerId;
    private String cartId;
    private BigDecimal total;
    private String status;
    private Instant createdAt = Instant.now();

    protected Order() {
    }

    public Order(String customerId, String cartId, BigDecimal total) {
        this.customerId = customerId;
        this.cartId = cartId;
        this.total = total;
        this.status = "AWAITING_PAYMENT";
    }

    public Long getId() { return id; }
    public String getCustomerId() { return customerId; }
    public String getCartId() { return cartId; }
    public BigDecimal getTotal() { return total; }
    public String getStatus() { return status; }
    public Instant getCreatedAt() { return createdAt; }
}
