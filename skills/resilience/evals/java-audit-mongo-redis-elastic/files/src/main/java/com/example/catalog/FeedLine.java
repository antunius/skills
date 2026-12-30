package com.example.catalog;

import java.math.BigDecimal;

public record FeedLine(String sku, String supplierId, String name, BigDecimal price) {

    static FeedLine parse(String line) {
        String[] columns = line.split(";");
        return new FeedLine(columns[0], columns[1], columns[2], new BigDecimal(columns[3]));
    }
}
