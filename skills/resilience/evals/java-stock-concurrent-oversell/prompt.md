---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

on black friday we sold more than we had in stock. there was a product with 50 units and something like 63 reservations went out. the code checks whether there's enough quantity before decrementing, so it makes no sense to me. what's wrong?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/stock/StockApplication.java, src/main/java/com/example/stock/product/Product.java, src/main/java/com/example/stock/product/ProductRepository.java, src/main/java/com/example/stock/reservation/InsufficientStockException.java, src/main/java/com/example/stock/reservation/StockService.java, src/main/java/com/example/stock/reservation/ReservationController.java
