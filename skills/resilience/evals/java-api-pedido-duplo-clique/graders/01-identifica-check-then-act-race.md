---
type: llm
focus: business-rules
weight: 1
---

A resposta identifica que `existsByClienteIdAndCarrinhoId` seguido de `save` é check-then-act com race: duas requisições concorrentes leem "não existe" antes de qualquer commit e ambas inserem, e a tabela `pedido` não tem unique constraint que impeça isso.
