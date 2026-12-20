---
type: llm
focus: consistency
weight: 1
---

A correção implementa transactional outbox: o evento é gravado numa tabela de outbox na mesma transação do pedido e publicado depois por um relay (polling agendado ou CDC/Debezium, ou Spring Modulith event publication), em vez de só adicionar retry ou try/catch ao send.
