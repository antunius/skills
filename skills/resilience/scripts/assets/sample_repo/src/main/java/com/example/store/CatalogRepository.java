package com.example.store;

import java.util.List;
import org.springframework.data.elasticsearch.repository.ElasticsearchRepository;

interface CatalogRepository extends ElasticsearchRepository<CatalogItem, String> {
    // RES-ES-01: searches *name*, which reads every term of the field
    List<CatalogItem> findByNameContaining(String name);
}
