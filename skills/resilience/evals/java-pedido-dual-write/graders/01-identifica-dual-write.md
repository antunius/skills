---
type: llm
focus: consistency
weight: 1
---

A resposta identifica o dual write em PedidoService.criar: o `kafkaTemplate.send` não participa da transação do banco, então o evento pode se perder (broker fora, commit depois) ou sair para um pedido cuja transação foi revertida (ex.: falha no `historicoRepository.save` depois do send).
