---
type: llm
focus: business-rules
weight: 1
---

Há teste ou cenário (WireMock com delay/fault, Toxiproxy ou teste de integração) que simula o gateway processando a cobrança e a resposta se perdendo, e verifica a invariante de no máximo 1 cobrança por pedido (ex.: contar requisições ao stub sem key repetida ou chamadas efetivas ao gateway).
