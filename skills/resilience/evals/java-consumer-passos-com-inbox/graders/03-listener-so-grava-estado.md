---
type: llm
focus: consistency
weight: 1
---

A correção tira as chamadas remotas do listener transacional: ele grava inbox e o início do processo (saga, tabela de passos ou outbox) no mesmo commit, e os passos remotos rodam depois a partir do estado persistido.
