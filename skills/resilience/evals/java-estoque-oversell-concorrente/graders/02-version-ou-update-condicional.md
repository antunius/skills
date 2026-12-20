---
type: llm
focus: business-rules
weight: 1
---

A correção usa `@Version` na entidade Produto com tratamento do conflito (retry limitado ou 409 ao cliente em ObjectOptimisticLockingFailureException) OU um update condicional atômico (`update ... set quantidade = quantidade - :qtd where id = :id and quantidade >= :qtd`) que checa o número de linhas afetadas e lança EstoqueInsuficienteException quando for 0.
