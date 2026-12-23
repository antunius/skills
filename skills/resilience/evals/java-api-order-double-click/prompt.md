---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

when the user clicks the checkout button twice, it sometimes creates two orders. the weirdest part is that I already check whether there's an order for that cart before saving. the front end is going to add a debounce but I'd like to fix it on the backend too

Input files: pom.xml, src/main/resources/application.yml, src/main/resources/db/migration/V1__orders.sql, src/main/java/com/example/store/StoreApplication.java, src/main/java/com/example/store/order/Order.java, src/main/java/com/example/store/order/OrderRepository.java, src/main/java/com/example/store/order/DuplicateOrderException.java, src/main/java/com/example/store/order/CreateOrderRequest.java, src/main/java/com/example/store/order/OrderResponse.java, src/main/java/com/example/store/order/OrderService.java, src/main/java/com/example/store/order/OrderController.java
