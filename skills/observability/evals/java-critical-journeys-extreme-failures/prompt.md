---
tags: [skill-creator]
max_turns: 80
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

cria os alertas do orders-service no Prometheus. Os fluxos críticos são: fazer o pedido (POST /orders, movimento forte de dia e quase nada de madrugada) e a confirmação do pedido (consumidor de orders.created). Se faltar SLO pode criar provisório. Não precisa me perguntar mais nada.

Input files: pom.xml, src/, infra/haproxy.cfg, infra/prometheus.yml
