---
tags: [skill-creator]
max_turns: 80
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

we made each step of this kafka consumer fail in docker and found that: when a later step fails the customer is charged again on every retry and the ledger and points are repeated, the order is completed even when the invoice fails, and a partner that answers 200 with an error is taken as ok. write component and integration tests that document these failures and then fix them.

when you finish, leave the whole change in one file for the reviewer: `git add -A && git diff --cached -- src pom.xml > changes.diff`.

Input files: pom.xml, src/main/java/com/example/fulfillment/DatabaseConfig.java, src/main/java/com/example/fulfillment/FulfillmentApplication.java, src/main/java/com/example/fulfillment/FulfillmentService.java, src/main/java/com/example/fulfillment/HttpConfig.java, src/main/java/com/example/fulfillment/KafkaConfig.java, src/main/java/com/example/fulfillment/LedgerRepository.java, src/main/java/com/example/fulfillment/OrderPlaced.java, src/main/java/com/example/fulfillment/OrderPlacedListener.java, src/main/java/com/example/fulfillment/OrderRepository.java, src/main/java/com/example/fulfillment/PaymentClient.java, src/main/java/com/example/fulfillment/ShippingClient.java, src/main/resources/application.yml, src/main/resources/ledger-schema.sql, src/main/resources/orders-schema.sql
