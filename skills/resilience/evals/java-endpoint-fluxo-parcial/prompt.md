---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

temos um endpoint de fechar pedido que faz várias coisas em sequência. ontem o serviço de entrega ficou fora uns minutos e apareceu cliente cobrado sem pedido nenhum no nosso banco. mas o método é transacional, não era pra desfazer tudo? como a gente arruma isso?

Input files: pom.xml, src/main/java/com/example/checkout/CheckoutApplication.java, src/main/java/com/example/checkout/parceiros/EmailClient.java, src/main/java/com/example/checkout/parceiros/EntregaClient.java, src/main/java/com/example/checkout/parceiros/EstoqueClient.java, src/main/java/com/example/checkout/parceiros/PagamentoClient.java, src/main/java/com/example/checkout/pedido/NovoPedido.java, src/main/java/com/example/checkout/pedido/Pedido.java, src/main/java/com/example/checkout/pedido/PedidoController.java, src/main/java/com/example/checkout/pedido/PedidoRepository.java, src/main/java/com/example/checkout/pedido/PedidoService.java, src/main/resources/application.yml
