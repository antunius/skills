---
type: llm
focus: trace
weight: 1
---

There is a scenario or test reproducing both failures before/after: SIGTERM/rolling restart under load counting errors (e.g. 502/cut connections = 0) and database unavailable (docker stop/Toxiproxy) verifying that the pods become not ready but do not restart; if it was not executed, it says what was not run.
