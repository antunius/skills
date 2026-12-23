---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

sometimes the order exists and stock never gets the event, and sometimes an event arrives for an order that doesn't exist in the database. the stock team swears their consumer is right. what could it be on our side?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/orders/OrdersApplication.java, src/main/java/com/example/orders/order/Order.java, src/main/java/com/example/orders/order/OrderItem.java, src/main/java/com/example/orders/order/OrderRepository.java, src/main/java/com/example/orders/order/OrderHistory.java, src/main/java/com/example/orders/order/OrderHistoryRepository.java, src/main/java/com/example/orders/order/OrderCreatedEvent.java, src/main/java/com/example/orders/order/CreateOrderRequest.java, src/main/java/com/example/orders/order/OrderService.java, src/main/java/com/example/orders/order/OrderController.java
