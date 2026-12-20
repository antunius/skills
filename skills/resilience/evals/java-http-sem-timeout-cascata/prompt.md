---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

quando o frete fica lento o checkout inteiro para e o tomcat fica sem threads. ontem a transportadora ficou uns 20 min respondendo devagar e a gente ficou fora do ar junto, até o /health parou de responder. dá pra deixar isso mais robusto?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/checkout/CheckoutApplication.java, src/main/java/com/example/checkout/config/HttpConfig.java, src/main/java/com/example/checkout/frete/CotacaoFreteRequest.java, src/main/java/com/example/checkout/frete/CotacaoFrete.java, src/main/java/com/example/checkout/frete/FreteClient.java, src/main/java/com/example/checkout/checkout/ItemCarrinho.java, src/main/java/com/example/checkout/checkout/CheckoutRequest.java, src/main/java/com/example/checkout/checkout/ResumoCheckout.java, src/main/java/com/example/checkout/checkout/CheckoutService.java, src/main/java/com/example/checkout/checkout/CheckoutController.java
