---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

clientes reclamando de cobrança em dobro quando o gateway oscila. já tem retry configurado no client do gateway justamente pra não perder venda quando ele dá erro, então não entendi de onde vem a duplicada. consegue olhar?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/pagamentos/PagamentosApplication.java, src/main/java/com/example/pagamentos/gateway/GatewayConfig.java, src/main/java/com/example/pagamentos/gateway/CobrancaRequest.java, src/main/java/com/example/pagamentos/gateway/CobrancaResponse.java, src/main/java/com/example/pagamentos/gateway/GatewayPagamentoClient.java, src/main/java/com/example/pagamentos/pagamento/Pagamento.java, src/main/java/com/example/pagamentos/pagamento/StatusPagamento.java, src/main/java/com/example/pagamentos/pagamento/PagamentoRepository.java, src/main/java/com/example/pagamentos/pagamento/PagamentoService.java, src/main/java/com/example/pagamentos/pagamento/PagamentoController.java
