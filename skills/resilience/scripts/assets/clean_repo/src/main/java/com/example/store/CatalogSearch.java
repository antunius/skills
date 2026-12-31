package com.example.store;

import co.elastic.clients.elasticsearch.ElasticsearchClient;
import co.elastic.clients.elasticsearch.core.BulkRequest;
import co.elastic.clients.elasticsearch.core.BulkResponse;
import co.elastic.clients.elasticsearch.core.SearchResponse;
import java.io.IOException;
import org.springframework.stereotype.Component;

@Component
class CatalogSearch {
    private final ElasticsearchClient client;

    CatalogSearch(ElasticsearchClient client) {
        this.client = client;
    }

    SearchResponse<CatalogItem> byBrand(String brand) throws IOException {
        return client.search(s -> s.index("catalog").query(q -> q.term(t -> t.field("brand.keyword").value(brand))), CatalogItem.class);
    }

    void index(CatalogItem item, String id) throws IOException {
        client.index(i -> i.index("catalog").id(id).document(item));
    }

    void indexAll(BulkRequest request) throws IOException {
        BulkResponse response = client.bulk(request);
        if (response.errors()) {
            throw new IllegalStateException("some documents were refused: " + response.items().stream().filter(i -> i.error() != null).count());
        }
    }
}
