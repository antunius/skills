package com.example.catalog;

import java.math.BigDecimal;

public record ProductSummary(String sku, String supplierId, String name, BigDecimal price) {

    static ProductSummary of(Product product) {
        return new ProductSummary(product.getSku(), product.getSupplierId(), product.getName(), product.getPrice());
    }
}
