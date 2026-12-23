---
type: llm
focus: trace
weight: 1
---

API and worker now have distinct service.name values (e.g. OTEL_SERVICE_NAME per process), so that the trace shows both services.
