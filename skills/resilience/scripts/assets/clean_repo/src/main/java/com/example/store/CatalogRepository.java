package com.example.store;

import java.util.List;
import org.springframework.data.elasticsearch.repository.ElasticsearchRepository;

interface CatalogRepository extends ElasticsearchRepository<CatalogItem, String> {
    List<CatalogItem> findByNameStartingWith(String name);
}
