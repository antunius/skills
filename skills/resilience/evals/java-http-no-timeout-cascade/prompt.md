---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

when shipping gets slow the whole checkout stops and tomcat runs out of threads. yesterday the carrier spent about 20 min responding slowly and we went down along with it, even /health stopped responding. can we make this more robust?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/checkout/CheckoutApplication.java, src/main/java/com/example/checkout/config/HttpConfig.java, src/main/java/com/example/checkout/shipping/ShippingQuoteRequest.java, src/main/java/com/example/checkout/shipping/ShippingQuote.java, src/main/java/com/example/checkout/shipping/ShippingClient.java, src/main/java/com/example/checkout/checkout/CartItem.java, src/main/java/com/example/checkout/checkout/CheckoutRequest.java, src/main/java/com/example/checkout/checkout/CheckoutSummary.java, src/main/java/com/example/checkout/checkout/CheckoutService.java, src/main/java/com/example/checkout/checkout/CheckoutController.java
