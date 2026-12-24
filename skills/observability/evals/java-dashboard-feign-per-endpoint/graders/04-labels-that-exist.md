---
type: llm
focus: trace
weight: 2
---

The Feign queries use labels that this project emits (http_method, http_url, http_status_code, clientName) or the answer says that the label names were not verified and how to check them; they do not filter by error_type, which Micrometer does not emit.
