---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

every time the database blips all the pods restart, and on deploys we lose requests (a bunch of 502s show up on the ingress for a few seconds). what can we adjust?

Input files: pom.xml, src/main/resources/application.yml, k8s/deployment.yaml, src/main/java/com/example/catalog/CatalogApplication.java, src/main/java/com/example/catalog/product/Product.java, src/main/java/com/example/catalog/product/ProductRepository.java, src/main/java/com/example/catalog/product/ProductController.java
