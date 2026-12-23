---
type: llm
focus: trace
weight: 1
---

The solution keeps RestTemplate (configured through RestTemplateBuilder/ClientHttpRequestFactory) and does not migrate to WebClient, Feign or RestClient without need.
