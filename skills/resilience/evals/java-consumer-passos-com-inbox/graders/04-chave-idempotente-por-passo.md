---
type: llm
focus: consistency
weight: 1
---

Cada chamada remota passa a levar uma chave idempotente estável entre reentregas (derivada da matrícula, do evento ou da saga e do passo, nunca gerada por tentativa), e a resposta diz que o serviço de destino precisa honrá-la.
