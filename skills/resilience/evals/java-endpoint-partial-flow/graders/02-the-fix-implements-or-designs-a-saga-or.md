---
type: llm
focus: trace
weight: 1
---

The fix implements or designs a saga (or equivalent process) with the state of each step persisted in the database and resumption after a crash, instead of only wrapping the calls in try/catch with in-memory compensation or only adding a retry.
