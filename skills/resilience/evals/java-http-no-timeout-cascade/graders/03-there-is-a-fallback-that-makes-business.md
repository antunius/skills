---
type: llm
focus: trace
weight: 1
---

There is a fallback that makes business sense when shipping fails or the circuit opens: estimated/table-based shipping marked as estimated, or unavailability signaled explicitly in the response (e.g. a flag/status in CheckoutSummary or a clear 503), never zero shipping or a made-up amount without warning.
