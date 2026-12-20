---
type: llm
focus: business-rules
weight: 1
---

A resposta identifica como causa o `@Retry(name = "gateway")` repetindo o POST /v1/charges, que não é idempotente: num ResourceAccessException por read timeout o gateway pode já ter cobrado, e a nova tentativa cria uma segunda cobrança.
