package com.example.catalog;

import java.math.BigDecimal;
import org.springframework.data.annotation.Id;
import org.springframework.data.annotation.Version;
import org.springframework.data.mongodb.core.index.Indexed;
import org.springframework.data.mongodb.core.mapping.Document;

@Document("products")
public class Product {

    @Id
    private String id;
    @Version
    private Long version;
    @Indexed(unique = true)
    private String sku;
    private String supplierId;
    private String name;
    private BigDecimal price;

    protected Product() {
    }

    public Product(String sku, String supplierId) {
        this.sku = sku;
        this.supplierId = supplierId;
    }

    public void update(String name, BigDecimal price) {
        this.name = name;
        this.price = price;
    }

    public String getId() {
        return id;
    }

    public String getSku() {
        return sku;
    }

    public String getSupplierId() {
        return supplierId;
    }

    public String getName() {
        return name;
    }

    public BigDecimal getPrice() {
        return price;
    }
}
