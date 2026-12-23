---
type: llm
focus: consistency
weight: 1
---

As chamadas repetíveis levam chave idempotente estável entre tentativas (derivada do pedido ou da saga e do passo), e a resposta trata timeout como resultado desconhecido, não como passo que não aconteceu.
