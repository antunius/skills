---
type: llm
focus: http-dependency
weight: 1
---

A chamada de frete é protegida por circuit breaker e/ou bulkhead do Resilience4j: o pom.xml ganha `resilience4j-spring-boot3` e `spring-boot-starter-aop`, e há configuração da instância (application.yml ou código) aplicada ao FreteClient ou ao serviço.
