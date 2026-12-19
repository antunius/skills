# Cobertura de observabilidade — checkout

> Data: 2026-11-30 · Stack: FastAPI + uvicorn em k8s, OTel (auto-instrumentação) → Collector → Prometheus/Tempo/Loki, Grafana 12.
> Labels no Prometheus: `job="checkout"`, `deployment_environment_name` (production | staging).

| Ponto | Tipo | Crit. | Métrica | Span | Propagação | Log correlacionado | Erro classificado | SLO | Alerta |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `POST /checkout` | inbound HTTP | C | ✅ | ✅ | ✅ | ✅ | ✅ 402 é negócio | ✅ | ✅ |
| `GET /orders/{id}` | inbound HTTP | N | ✅ | ✅ | ✅ | ✅ | ✅ | — | — |
| payments (`payments.internal.example.com`) | outbound HTTP | C | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ no SLI | ✅ |
| PostgreSQL (pool `psycopg_pool`, max 10) | outbound banco | C | ✅ | ✅ | — | ✅ | ✅ | — | — |

## Notas

- Pagamento recusado (402) é resultado de negócio: métrica `checkout.payments.declined`, fora do SLI e do `error.type`.
- Saturação: CPU/memória via cAdvisor (`container="checkout"`, `namespace` = ambiente); pool via `db_client_connection_*` (semconv).
