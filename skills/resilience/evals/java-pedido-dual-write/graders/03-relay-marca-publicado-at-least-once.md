---
type: llm
focus: consistency
weight: 1
---

O relay (ou a solução escolhida) publica de forma at-least-once, marcando o registro como publicado só depois do ack do broker (ex.: `send(...).get()` ou callback de sucesso), e a resposta reconhece que podem sair duplicatas.
