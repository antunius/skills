---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

quando o usuário clica duas vezes no botão de finalizar, às vezes cria dois pedidos. o mais estranho é que eu já checo se existe pedido pra aquele carrinho antes de salvar. o front vai colocar debounce mas queria resolver no backend também

Input files: pom.xml, src/main/resources/application.yml, src/main/resources/db/migration/V1__pedidos.sql, src/main/java/com/example/loja/LojaApplication.java, src/main/java/com/example/loja/pedido/Pedido.java, src/main/java/com/example/loja/pedido/PedidoRepository.java, src/main/java/com/example/loja/pedido/PedidoDuplicadoException.java, src/main/java/com/example/loja/pedido/CriarPedidoRequest.java, src/main/java/com/example/loja/pedido/PedidoResponse.java, src/main/java/com/example/loja/pedido/PedidoService.java, src/main/java/com/example/loja/pedido/PedidoController.java
