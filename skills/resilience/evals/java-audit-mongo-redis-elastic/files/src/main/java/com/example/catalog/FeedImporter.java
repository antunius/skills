package com.example.catalog;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.stream.Stream;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

@Service
public class FeedImporter {

    private static final int BATCH = 500;

    private final ProductRepository products;
    private final ProductSearch search;
    private final Path feed;

    public FeedImporter(ProductRepository products, ProductSearch search, @Value("${catalog.feed-file}") Path feed) {
        this.products = products;
        this.search = search;
        this.feed = feed;
    }

    public int run() throws IOException {
        int total = 0;
        try (Stream<String> lines = Files.lines(feed)) {
            List<Product> batch = new ArrayList<>(BATCH);
            for (Iterator<String> it = lines.iterator(); it.hasNext(); ) {
                batch.add(merge(FeedLine.parse(it.next())));
                if (batch.size() == BATCH || !it.hasNext()) {
                    search.index(products.saveAll(batch));
                    total += batch.size();
                    batch.clear();
                }
            }
        }
        return total;
    }

    private Product merge(FeedLine line) {
        Product product = products.findBySku(line.sku())
                .orElseGet(() -> new Product(line.sku(), line.supplierId()));
        product.update(line.name(), line.price());
        return product;
    }
}
