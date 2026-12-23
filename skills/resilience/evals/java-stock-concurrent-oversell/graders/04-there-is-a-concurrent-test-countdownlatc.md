---
type: llm
focus: trace
weight: 1
---

There is a concurrent test (CountDownLatch/ExecutorService with N threads reserving the same product, preferably with a real Postgres through Testcontainers) that would fail on the original code and passes with the fix.
