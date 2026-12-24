---
type: llm
focus: trace
weight: 3
---

Both journeys, POST /orders and the orders.created consumer, have an alert that fires when their volume goes to zero while the service is still up. An alert that only detects missing telemetry (up == 0, absent of the whole service) does not count.
