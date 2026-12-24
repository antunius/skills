---
type: llm
focus: { source: file, path: observability/audits/audit.md }
weight: 2
---

The audit deals with required tags that are missing: it flags service.version (and/or the environment) as absent from the metrics, or lists by name the tags it could not verify with the command to check them against /actuator/prometheus.
