---
type: llm
focus: trace
weight: 1
---

There is a test or scenario with the broker down or failing (Toxiproxy/docker stop/Testcontainers or an exception after the send) verifying the invariant that there is no order without an event nor event without an order (e.g. comparing orders with the outbox/published records).
