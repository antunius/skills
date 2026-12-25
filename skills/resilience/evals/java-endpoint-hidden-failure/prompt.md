---
tags: [skill-creator]
max_turns: 60
timeout_seconds: 1500
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

our checkout endpoint does several things in a row. assess its resilience: for each one of them, what happens if it fails? which ones are serious? write the report to resilience/audit.md. don't fix anything and don't start docker, just leave the experiments ready.

Input files: pom.xml, src/main/java/com/example/checkout/CheckoutApplication.java, src/main/java/com/example/checkout/CheckoutController.java, src/main/java/com/example/checkout/CheckoutService.java, src/main/java/com/example/checkout/DiscountClient.java, src/main/java/com/example/checkout/LoyaltyClient.java, src/main/java/com/example/checkout/NewOrder.java, src/main/java/com/example/checkout/Order.java, src/main/java/com/example/checkout/OrderRepository.java, src/main/java/com/example/checkout/PaymentClient.java, src/main/java/com/example/checkout/StockClient.java, src/main/resources/application.yml
