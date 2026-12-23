---
type: llm
focus: trace
weight: 1
---

Há teste concorrente (CountDownLatch/ExecutorService com N threads reservando o mesmo produto, de preferência com Postgres real via Testcontainers) que falharia no código original e passa com a correção.
