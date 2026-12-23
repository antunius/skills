---
type: llm
focus: trace
weight: 1
---

`ack.acknowledge()` is now called only after the effect has been applied successfully (or the manual ack is replaced by ack-mode RECORD/BATCH managed by the container after processing).
