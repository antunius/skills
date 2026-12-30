package com.example.store;

import co.elastic.clients.elasticsearch.ElasticsearchClient;
import co.elastic.clients.elasticsearch._types.Refresh;
import co.elastic.clients.elasticsearch.core.BulkRequest;
import co.elastic.clients.elasticsearch.core.SearchResponse;
import java.io.IOException;
import org.springframework.stereotype.Component;

@Component
class CatalogSearch {
    private final ElasticsearchClient client;

    CatalogSearch(ElasticsearchClient client) {
        this.client = client;
    }

    // RES-ES-02: brand is analyzed text, so "ACME" never matches
    SearchResponse<CatalogItem> byBrand(String brand) throws IOException {
        return client.search(s -> s.index("catalog").query(q -> q.term(t -> t.field("brand").value(brand))), CatalogItem.class);
    }

    // RES-ES-03: each write forces a refresh
    void index(CatalogItem item, String id) throws IOException {
        client.index(i -> i.index("catalog").id(id).document(item).refresh(Refresh.True));
    }

    // RES-ES-04: the refused documents are lost
    void indexAll(BulkRequest request) throws IOException {
        client.bulk(request);
    }
}
