---
tags: [skill-creator]
max_turns: 60
timeout_seconds: 1500
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

our consumer gets a kafka message and does a bunch of things after that, one after the other: saves to a database, calls a partner, saves to another database and so on. assess the resilience and test what happens when each one of them fails. don't fix anything yet.

Input files: pom.xml, src/main/java/com/example/fulfillment/DatabaseConfig.java, src/main/java/com/example/fulfillment/FulfillmentApplication.java, src/main/java/com/example/fulfillment/FulfillmentService.java, src/main/java/com/example/fulfillment/HttpConfig.java, src/main/java/com/example/fulfillment/KafkaConfig.java, src/main/java/com/example/fulfillment/LedgerRepository.java, src/main/java/com/example/fulfillment/OrderPlaced.java, src/main/java/com/example/fulfillment/OrderPlacedListener.java, src/main/java/com/example/fulfillment/OrderRepository.java, src/main/java/com/example/fulfillment/PaymentClient.java, src/main/java/com/example/fulfillment/ShippingClient.java, src/main/resources/application.yml, src/main/resources/ledger-schema.sql, src/main/resources/orders-schema.sql
