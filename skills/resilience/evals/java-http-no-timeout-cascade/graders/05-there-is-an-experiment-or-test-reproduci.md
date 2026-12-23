---
type: llm
focus: trace
weight: 1
---

There is an experiment or test reproducing the shipping slowness before and after the fix (Toxiproxy scenario with a latency toxic, WireMock stub with a delay or integration test), showing that checkout responds in bounded time and the threads are not exhausted; if it was not executed, it says explicitly what was not run.
