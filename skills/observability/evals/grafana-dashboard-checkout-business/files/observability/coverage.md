# Observability coverage — checkout

> Date: 2026-11-30 · Stack: FastAPI + uvicorn on k8s, OTel (auto-instrumentation) → Collector → Prometheus/Tempo/Loki, Grafana 12.
> Labels in Prometheus: `job="checkout"`, `deployment_environment_name` (production | staging).

| Point | Type | Crit. | Metric | Span | Propagation | Correlated log | Classified error | SLO | Alert |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `POST /checkout` | inbound HTTP | C | ✅ | ✅ | ✅ | ✅ | ✅ 402 is business | ✅ | ✅ |
| `GET /orders/{id}` | inbound HTTP | N | ✅ | ✅ | ✅ | ✅ | ✅ | — | — |
| payments (`payments.internal.example.com`) | outbound HTTP | C | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ in the SLI | ✅ |
| PostgreSQL (pool `psycopg_pool`, max 10) | outbound database | C | ✅ | ✅ | — | ✅ | ✅ | — | — |

## Notes

- Declined payment (402) is a business outcome: metric `checkout.payments.declined`, outside the SLI and `error.type`.
- Saturation: CPU/memory through cAdvisor (`container="checkout"`, `namespace` = environment); pool through `db_client_connection_*` (semconv).
