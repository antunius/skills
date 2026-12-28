---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

o billing-engine é um binário fechado do fornecedor, não temos o código e não dá pra recompilar. roda no nosso k8s e hoje a gente não enxerga nada dele. quero pelo menos taxa, erro e latência por rota e os traces no grafana. pode decidir sozinho o que precisar.

Input files: README.md, k8s/billing-engine.yaml, k8s/otel-collector.yaml
