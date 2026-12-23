---
type: llm
focus: trace
weight: 1
---

The fix implements a transactional outbox: the event is written to an outbox table in the same transaction as the order and published later by a relay (scheduled polling or CDC/Debezium, or Spring Modulith event publication), instead of only adding a retry or try/catch to the send.
