---
type: llm
focus: trace
weight: 1
---

O dashboard de serviço segue o padrão da skill: faixa de SLOs a partir de observability/slo/checkout.yaml, RED de entrada, dependências de saída (payments e PostgreSQL) e saturação (CPU/memória e pool de conexões) — de preferência gerado com scripts/gen_dashboard.py a partir de um dashboard.yaml.
