package com.example.stock.product;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class Product {

    @Id
    private Long id;

    @Column(unique = true, nullable = false)
    private String sku;

    private String name;

    private int quantity;

    protected Product() {
    }

    public Product(Long id, String sku, String name, int quantity) {
        this.id = id;
        this.sku = sku;
        this.name = name;
        this.quantity = quantity;
    }

    public Long getId() { return id; }
    public String getSku() { return sku; }
    public String getName() { return name; }
    public int getQuantity() { return quantity; }
    public void setQuantity(int quantity) { this.quantity = quantity; }
}
