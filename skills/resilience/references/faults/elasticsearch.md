# Elasticsearch failures

Elasticsearch answers with success in cases that are not: a bulk with refused documents, an exact filter that finds nothing. The other two failures here are about cost: they pass every test on a small index and take the cluster down on a large one. The scan reads the code and the `@Field` annotations; it never connects to the cluster, so a mapping created by hand or by a template does not exist for it.

## Leading wildcard

**Symptom:** the "contains" search gets slower as the index grows; CPU of the data nodes at the top, the `search` thread pool with a queue and `rejected` (429, `es_rejected_execution_exception`) for searches that have nothing to do with it. The scan points it out as `RES-ES-01`.

**How to inject:** data volume, not latency: fill the index with a production-like number of different values and run the same load. Toxiproxy with `latency` shows what the service does when the search is slow.

**What breaks without protection:** a pattern that starts with `*` or `?` cannot use the order of the terms: each shard compares it with every term of the field. In Spring Data, `findByNameContaining` and `findByNameEndingWith` generate a `query_string` with `*value*` and `*value`, on a `Text` field too; so do `Criteria.contains` and `endsWith`. `StartingWith` and `Like` generate `value*`.

**Correct pattern:** decide what the user is looking for. Words → `match` on the analyzed field. The start of a word → `search_as_you_type`, an edge n-gram analyzer or a `prefix` query. The middle of a code or a path → a field of type `wildcard` (`FieldType.Wildcard`), which is made for it, or an n-gram analyzer. Always with a time limit in the client, and a circuit breaker for a search that the page can live without.

**Common mistake when applying it:** changing `Containing` to `Like` without noticing that the result changes; an n-gram with a wide range (`min_gram: 1`), which multiplies the size of the index; the n-gram analyzer in the search too (use a separate `searchAnalyzer`); changing the type in the annotation without reindexing: the mapping of an existing field does not change.

**How to verify:** the `_search` with `"profile": true`, before and after; the same load, p99 and `rejected` of `GET _cat/thread_pool/search?v`. As a safety net, `search.allow_expensive_queries: false` in a test cluster makes a `wildcard` query fail.

## Exact filter on a text field

**Symptom:** the filter returns nothing, or only part, for a value that is there (`ACME`, `In transit`); the sort fails with `Fielddata is disabled` (400). The scan points it out as `RES-ES-02`.

**How to inject:** nothing to inject: an integration test (Testcontainers) with a value in upper case and one with two words.

**What breaks without protection:** a `text` field is analyzed: `In transit` is stored as `in` and `transit`. `term` does not analyze the value it receives, so it looks for `In transit` and does not find it, without an error; the job that depends on it believes there is nothing to do. A value in lower case with one word works, which hides the problem. A sort or a `terms` aggregation needs the whole values, and fails. In Spring Data, `OrderByName` and `Sort.by("name")` use the field as it is mapped, without looking for a `.keyword`.

**Correct pattern:** `FieldType.Keyword` for codes, status and identifiers. For a text that is searched and also filtered or sorted, both:
```java
@MultiField(mainField = @Field(type = FieldType.Text),
        otherFields = @InnerField(suffix = "keyword", type = FieldType.Keyword))
private String brand;                       // match on brand; term and sort on brand.keyword
```

**Common mistake when applying it:** `fielddata = true` to make the sort work (it loads the terms in the heap, and sorts by a word, not by the value); changing the annotation without creating a new index and reindexing (use an alias to change with no downtime); `Keyword` in a long description.

**How to verify:** `GET index/_mapping/field/brand*` in each environment, and the integration test above: it fails before and passes after.

The scan says nothing when the type is not in `@Field` (a dynamic mapping, `@Mapping` with a file), when the query names no `@Document` class (and the file may refer to more than one), for a field of an inner class, and for a Kotlin document declared as `class X @PersistenceCreator constructor(…)`.

## Refresh on every write

**Symptom:** indexing slower as the volume rises, many small segments (`GET _cat/segments?v`), `refresh.total` close to the number of writes in `_stats`, CPU high with few searches. The scan points it out as `RES-ES-03`.

**How to inject:** a write load (k6, or the consumer catching up with its lag), not a network failure.

**What breaks without protection:** a refresh makes the new documents visible to the searches by creating a segment, and segments have to be merged later. By default it happens once a second, for everything written in it (a shard that has had no search for 30 seconds, `index.search.idle.after`, waits for the next search, unless `index.refresh_interval` is set); `Refresh.True` or `RefreshPolicy.IMMEDIATE` does it on each write. Repositories do it without anybody asking: with no refresh policy, `save`, `saveAll` and `delete` of an `ElasticsearchRepository` call `refresh` on the index at the end. It is the default of Spring Data Elasticsearch 5 (Boot 3) and 6 (Boot 4), so the scan reports it once, as low: it matters with many writes. The reactive template that Spring Boot creates has `RefreshPolicy.NONE` and does not do it.

**Correct pattern:** let the index refresh by itself:
```java
@Configuration
class SearchConfig extends ElasticsearchConfiguration {
    @Override
    public ClientConfiguration clientConfiguration() { … }      // with the timeouts

    @Override
    protected RefreshPolicy refreshPolicy() { return RefreshPolicy.NONE; }
}
```
With the template that Spring Boot creates, `template.setRefreshPolicy(RefreshPolicy.NONE)` at startup. Where the caller has to find what it has just written, `WAIT_UNTIL` in that call (`operations.withRefreshPolicy(…)` or `repository.save(entity, policy)`, both from Spring Data Elasticsearch 5.2 on). Many documents → `saveAll` or `bulkIndex` in batches, not `save` in a loop.

The scan looks at the whole folder: one refresh policy anywhere in it, even in another service, silences this finding. Run one scan per service.

**Common mistake when applying it:** `NONE` without changing a screen that searches right after saving (reading by id does not need a refresh); `WAIT_UNTIL` in a loop with one document at a time (each call waits for up to the refresh interval); `IMMEDIATE` in the global policy because the tests needed it (call `indexOps(…).refresh()` in the test).

**How to verify:** `refresh.total` of `GET index/_stats/refresh` before and after the same load, and the indexing rate.

## Bulk with partial failure

**Symptom:** documents missing from the search with no error in the log; the count of the index lower than the one of the database, usually after a peak or a change of mapping. The scan points it out as `RES-ES-04`.

**How to inject:** send a batch with one document that the mapping refuses (text in a numeric field); for the 429, a small write queue in a test cluster (`thread_pool.write.queue_size`). Without a cluster, WireMock with `200` and `"errors": true`.

**What breaks without protection:** `_bulk` answers 200 even when some of the operations failed: each item has its own status. The Java client does not throw: `bulk(…)` returns a `BulkResponse` with `errors()` true. If nobody reads it, the consumer confirms the message and the document is lost. The OpenSearch client works in the same way.

**Correct pattern:** read the response, and treat each item by its cause:
```java
BulkResponse response = client.bulk(request);
if (response.errors()) {
    for (BulkResponseItem item : response.items()) {
        if (item.error() == null) continue;
        if (item.status() == 429) retry.add(item.id());            // backoff + jitter, with a limit
        else rejected.add(item.id(), item.error().reason());       // retrying does not help: record it
    }
}
```
A project that has only the client of OpenSearch is not recognized by the scan: look for its `bulk` calls by hand. Not read in any rule: the JSON of `@Query`, `TermQuery.of(…)`, the query builders of the old client, a `Criteria` kept in a variable, a bulk response kept in a field of the class, and `ReactiveElasticsearchClient`.

With the id taken from the business (not generated), sending it again is safe. `bulkIndex` and `bulkUpdate` of `ElasticsearchOperations` already throw `BulkFailureException`, with the documents that failed. `BulkIngester` gives the response to the `BulkListener`: check `errors()` in `afterBulk`.

**Common mistake when applying it:** resending the whole batch without ids of its own (duplicates); retrying a mapping error forever; only writing `errors()` to the log and confirming the message anyway.

**How to verify:** the batch with one bad document: the good ones are in the index, the bad one is recorded (or in the DLT), and the metric of refused documents goes up. After the peak, compare the count of the index with the source.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Leading wildcard | index with production volume | `match`, edge n-gram, `wildcard` field | changing the annotation without reindexing |
| Exact filter on a text field | value in upper case, or with two words | `keyword` subfield | `fielddata = true` |
| Refresh on every write | write load | `RefreshPolicy.NONE`, batches | `IMMEDIATE` because of the tests |
| Bulk with partial failure | one document the mapping refuses | read `errors()` and each item | resending everything |

Sources: Spring Data Elasticsearch, the same in 5.0, 5.5 and 6.0 ([refresh after a save](https://github.com/spring-projects/spring-data-elasticsearch/blob/6.0.0/src/main/java/org/springframework/data/elasticsearch/repository/support/SimpleElasticsearchRepository.java), [default policy](https://github.com/spring-projects/spring-data-elasticsearch/blob/6.0.0/src/main/java/org/springframework/data/elasticsearch/config/ElasticsearchConfigurationSupport.java), [reactive default](https://github.com/spring-projects/spring-data-elasticsearch/blob/6.0.0/src/main/java/org/springframework/data/elasticsearch/core/AbstractReactiveElasticsearchTemplate.java), [bulk failure](https://github.com/spring-projects/spring-data-elasticsearch/blob/6.0.0/src/main/java/org/springframework/data/elasticsearch/client/elc/ElasticsearchTemplate.java), [derived keywords](https://github.com/spring-projects/spring-data-elasticsearch/blob/6.0.0/src/main/java/org/springframework/data/elasticsearch/repository/query/parser/ElasticsearchQueryCreator.java) and [the queries they generate](https://github.com/spring-projects/spring-data-elasticsearch/blob/6.0.0/src/main/java/org/springframework/data/elasticsearch/client/elc/CriteriaQueryProcessor.java)); Spring Boot ([template it creates](https://github.com/spring-projects/spring-boot/blob/v4.0.0/module/spring-boot-data-elasticsearch/src/main/java/org/springframework/boot/data/elasticsearch/autoconfigure/DataElasticsearchConfiguration.java)); Elastic ([wildcard query](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-wildcard-query), [term query](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-term-query), [refresh parameter](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/refresh-parameter), [idle shards](https://www.elastic.co/docs/reference/elasticsearch/index-settings/index-modules), [bulk in the Java client](https://www.elastic.co/docs/reference/elasticsearch/clients/java/usage/indexing-bulk)).
