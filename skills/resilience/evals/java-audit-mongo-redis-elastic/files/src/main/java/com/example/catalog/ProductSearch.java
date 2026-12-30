package com.example.catalog;

import co.elastic.clients.elasticsearch.ElasticsearchClient;
import co.elastic.clients.elasticsearch.core.BulkRequest;
import co.elastic.clients.elasticsearch.core.search.Hit;
import java.io.IOException;
import java.util.List;
import org.springframework.stereotype.Component;

@Component
public class ProductSearch {

    private static final String INDEX = "products";

    private final ElasticsearchClient client;

    public ProductSearch(ElasticsearchClient client) {
        this.client = client;
    }

    public List<ProductSummary> search(String text) throws IOException {
        return client.search(s -> s.index(INDEX)
                        .size(50)
                        .query(q -> q.match(m -> m.field("name").query(text))), ProductSummary.class)
                .hits().hits().stream()
                .map(Hit::source)
                .toList();
    }

    public void index(List<Product> products) throws IOException {
        BulkRequest.Builder request = new BulkRequest.Builder();
        for (Product product : products) {
            request.operations(op -> op.index(i -> i.index(INDEX)
                    .id(product.getSku())
                    .document(ProductSummary.of(product))));
        }
        client.bulk(request.build());
    }
}
