package com.example.catalog;

import java.io.IOException;
import java.util.List;
import org.springframework.data.domain.PageRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class CatalogController {

    private final ProductRepository products;
    private final ProductSearch search;

    public CatalogController(ProductRepository products, ProductSearch search) {
        this.products = products;
        this.search = search;
    }

    @GetMapping("/products/{sku}")
    public ResponseEntity<ProductSummary> product(@PathVariable String sku) {
        return ResponseEntity.of(products.findBySku(sku).map(ProductSummary::of));
    }

    @GetMapping("/products/search")
    public List<ProductSummary> search(@RequestParam("q") String text) throws IOException {
        return search.search(text);
    }

    @GetMapping("/suppliers/{supplierId}/products")
    public List<ProductSummary> bySupplier(@PathVariable String supplierId, @RequestParam(defaultValue = "0") int page) {
        return products.findBySupplierId(supplierId, PageRequest.of(page, 50)).stream().map(ProductSummary::of).toList();
    }
}
