---
type: llm
focus: trace
weight: 1
---

Each remote call now carries an idempotent key that is stable across redeliveries (derived from the enrollment, the event or the saga and the step, never generated per attempt), and the answer says that the destination service must honor it.
