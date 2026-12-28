# billing-engine

Vendor binary (Acme Billing 7.4), delivered as a container image. No source code and no plugin or metrics endpoint.

HTTP API on port 8080:

| Route | What it does |
|---|---|
| `POST /invoices` | issues an invoice |
| `GET /invoices/{id}` | reads an invoice |
| `POST /invoices/{id}/cancel` | cancels an invoice |
| `GET /healthz` | probe |

Nodes: Linux 6.1, amd64. Telemetry goes to the Collector in the `observability` namespace (`k8s/otel-collector.yaml`), which sends it to Prometheus, Tempo and Loki.
