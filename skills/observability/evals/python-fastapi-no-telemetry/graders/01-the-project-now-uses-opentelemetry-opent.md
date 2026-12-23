---
type: llm
focus: trace
weight: 1
---

The project now uses OpenTelemetry (opentelemetry-* packages in the dependencies) with OTLP export configured through OTEL_* variables, without a hardcoded endpoint.
