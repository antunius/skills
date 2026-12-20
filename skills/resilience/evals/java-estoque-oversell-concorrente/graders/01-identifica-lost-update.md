---
type: llm
focus: business-rules
weight: 1
---

A resposta identifica a race de lost update em EstoqueService.reservar: duas transações concorrentes leem a mesma quantidade via `findById`, ambas passam no `if`, e o `save` de uma sobrescreve o da outra (check-then-act sem lock nem versão).
