---
type: llm
focus: messaging
weight: 1
---

A resposta identifica que o consumer recebe a mesma mensagem mais de uma vez (at-least-once: com ack-mode manual o offset só é commitado depois, e um rebalance antes do commit reentrega o lote) e que `conta.setSaldo(conta.getSaldo().add(evento.valor()))` sem dedupe por eventId aplica o crédito duas vezes.
