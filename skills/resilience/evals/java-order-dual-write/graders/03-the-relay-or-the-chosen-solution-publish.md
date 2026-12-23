---
type: llm
focus: trace
weight: 1
---

The relay (or the chosen solution) publishes at-least-once, marking the record as published only after the broker's ack (e.g. `send(...).get()` or a success callback), and the answer acknowledges that duplicates may go out.
