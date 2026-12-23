---
type: llm
focus: trace
weight: 1
---

The calls that may repeat carry an idempotent key that is stable across attempts (derived from the order or from the saga and the step), and the answer treats a timeout as an unknown result, not as a step that did not happen.
