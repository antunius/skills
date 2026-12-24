---
type: llm
focus: trace
weight: 2
---

There is a file in `resilience/flows/` (or equivalent scenarios in `resilience/scenarios/`) with a failure for each of the 8 steps, plus a crash midway and a duplicate message. A step without a failure has an explicit reason. Testing only 3 steps does not pass.
