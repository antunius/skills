---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

às vezes o pedido existe e o estoque nunca recebe o evento, e às vezes chega evento de pedido que não existe no banco. o pessoal do estoque jura que o consumer deles tá certo. o que pode ser isso do nosso lado?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/pedidos/PedidosApplication.java, src/main/java/com/example/pedidos/pedido/Pedido.java, src/main/java/com/example/pedidos/pedido/ItemPedido.java, src/main/java/com/example/pedidos/pedido/PedidoRepository.java, src/main/java/com/example/pedidos/pedido/HistoricoPedido.java, src/main/java/com/example/pedidos/pedido/HistoricoPedidoRepository.java, src/main/java/com/example/pedidos/pedido/PedidoCriadoEvent.java, src/main/java/com/example/pedidos/pedido/CriarPedidoRequest.java, src/main/java/com/example/pedidos/pedido/PedidoService.java, src/main/java/com/example/pedidos/pedido/PedidoController.java
