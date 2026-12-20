---
type: llm
focus: business-rules
weight: 1
---

Há teste com requisições concorrentes (threads/latch, MockMvc ou chamadas HTTP em paralelo, de preferência com Postgres via Testcontainers) para o mesmo carrinho/chave, verificando que existe exatamente 1 pedido no banco e que as respostas apontam para o mesmo id.
