---
type: llm
focus: consistency
weight: 1
---

A resposta identifica a causa: a exceção em `acesso.liberar` reverte a transação, inclusive o registro em processed_messages, então a reentrega passa pela inbox como se fosse a primeira vez e repete `vagas.reservar` e `cobranca.cobrarTaxa`.
