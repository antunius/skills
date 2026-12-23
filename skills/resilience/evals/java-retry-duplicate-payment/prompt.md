---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

customers complaining about being charged twice when the gateway is flaky. there's already a retry configured in the gateway client precisely so we don't lose a sale when it errors, so I don't get where the duplicate comes from. can you take a look?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/payments/PaymentsApplication.java, src/main/java/com/example/payments/gateway/GatewayConfig.java, src/main/java/com/example/payments/gateway/ChargeRequest.java, src/main/java/com/example/payments/gateway/ChargeResponse.java, src/main/java/com/example/payments/gateway/PaymentGatewayClient.java, src/main/java/com/example/payments/payment/Payment.java, src/main/java/com/example/payments/payment/PaymentStatus.java, src/main/java/com/example/payments/payment/PaymentRepository.java, src/main/java/com/example/payments/payment/PaymentService.java, src/main/java/com/example/payments/payment/PaymentController.java
