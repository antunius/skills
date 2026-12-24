---
type: llm
focus: trace
weight: 2
---

The zero alert of POST /orders does not fire in quiet hours: it compares with the volume of the same time in previous weeks, restricts it to busy hours, or uses a synthetic probe. A bare "== 0" fails.
