---
type: llm
focus: trace
weight: 1
---

The shipping call is protected by a Resilience4j circuit breaker and/or bulkhead: pom.xml gains `resilience4j-spring-boot3` and `spring-boot-starter-aop`, and there is instance configuration (application.yml or code) applied to ShippingClient or to the service.
