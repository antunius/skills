---
type: llm
focus: trace
weight: 1
---

The solution does not use `synchronized`, ReentrantLock or another in-memory JVM lock as the fix (it does not work with several instances), and if it uses a pessimistic lock (`PESSIMISTIC_WRITE`) it justifies the choice.
