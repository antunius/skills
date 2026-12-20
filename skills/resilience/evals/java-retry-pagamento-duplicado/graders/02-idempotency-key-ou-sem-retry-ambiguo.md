---
type: llm
focus: business-rules
weight: 1
---

O código passa a enviar ao gateway uma idempotency key estável derivada do pedido (ex.: header `Idempotency-Key` com o pedidoId ou um id de tentativa persistido), reutilizada em todas as tentativas, e/ou remove o retry em erros ambíguos como read timeout, mantendo retry só onde repetir é seguro.
