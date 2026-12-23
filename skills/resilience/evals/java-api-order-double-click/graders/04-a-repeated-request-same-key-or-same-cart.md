---
type: llm
focus: trace
weight: 1
---

A repeated request (same key or same cart) returns the same order already created, with the same id, instead of creating another one or responding with a generic error that would make the front end show a failure to the user.
