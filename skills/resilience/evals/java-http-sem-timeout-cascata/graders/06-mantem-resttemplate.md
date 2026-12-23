---
type: llm
focus: trace
weight: 1
---

A solução mantém o RestTemplate (configurado via RestTemplateBuilder/ClientHttpRequestFactory) e não migra para WebClient, Feign ou RestClient sem necessidade.
