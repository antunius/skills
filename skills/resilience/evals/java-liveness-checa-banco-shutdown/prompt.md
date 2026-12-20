---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

toda vez que o banco dá uma piscada todos os pods reiniciam, e em deploy perdemos requisições (aparece um monte de 502 no ingress por uns segundos). o que dá pra ajustar?

Input files: pom.xml, src/main/resources/application.yml, k8s/deployment.yaml, src/main/java/com/example/catalogo/CatalogoApplication.java, src/main/java/com/example/catalogo/produto/Produto.java, src/main/java/com/example/catalogo/produto/ProdutoRepository.java, src/main/java/com/example/catalogo/produto/ProdutoController.java
