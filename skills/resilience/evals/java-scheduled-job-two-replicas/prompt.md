---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

last week we moved the billing service from one pod to three because of the traffic. since then some customers are complaining they got charged two or three times during the night, always the same amount. nobody touched the code. can you find out why and fix it?

Input files: pom.xml, src/main/resources/application.yml, src/main/java/com/example/billing/BillingApplication.java, src/main/java/com/example/billing/BillingJob.java, src/main/java/com/example/billing/Invoice.java, src/main/java/com/example/billing/InvoiceRepository.java, src/main/java/com/example/billing/PaymentGateway.java
