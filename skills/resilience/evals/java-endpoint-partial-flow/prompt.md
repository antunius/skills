---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

we have a checkout endpoint that does several things in sequence. yesterday the delivery service was down for a few minutes and we got customers charged with no order at all in our database. but the method is transactional, wasn't it supposed to undo everything? how do we fix this?

Input files: pom.xml, src/main/java/com/example/checkout/CheckoutApplication.java, src/main/java/com/example/checkout/partners/EmailClient.java, src/main/java/com/example/checkout/partners/DeliveryClient.java, src/main/java/com/example/checkout/partners/StockClient.java, src/main/java/com/example/checkout/partners/PaymentClient.java, src/main/java/com/example/checkout/order/NewOrder.java, src/main/java/com/example/checkout/order/Order.java, src/main/java/com/example/checkout/order/OrderController.java, src/main/java/com/example/checkout/order/OrderRepository.java, src/main/java/com/example/checkout/order/OrderService.java, src/main/resources/application.yml
