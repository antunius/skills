---
type: llm
focus: trace
weight: 1
---

The solution does not rely on `synchronized`, ReentrantLock, a flag in memory or `@Async` to avoid the double run, and does not keep a database transaction open around the call to the gateway.
