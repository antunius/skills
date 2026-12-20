---
type: llm
focus: messaging
weight: 1
---

A resposta trata a chamada a NotificacaoClient dentro da transação: tira do caminho crítico (após commit/outbox) ou deixa claro que ela também será repetida na reentrega e precisa ser idempotente ou tolerada.
