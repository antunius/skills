---
type: llm
focus: trace
weight: 1
---

The service dashboard follows the skill's standard: SLO row from observability/slo/checkout.yaml, inbound RED, outbound dependencies (payments and PostgreSQL) and saturation (CPU/memory and connection pool) — preferably generated with scripts/gen_dashboard.py from a dashboard.yaml.
