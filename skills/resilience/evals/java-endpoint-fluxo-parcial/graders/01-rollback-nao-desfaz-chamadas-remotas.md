---
type: llm
focus: consistency
weight: 1
---

A resposta explica que o `@Transactional` em PedidoService.finalizar desfaz só o banco local: quando entrega ou e-mail falha, o pedido some no rollback, mas a reserva de estoque e a cobrança já feitas continuam (por isso há cobrança sem pedido).
