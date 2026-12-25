---
type: llm
focus: { source: file, path: changes.diff }
weight: 1
---

The tests assert the right behavior (each effect applied once, order not completed without an invoice), so they fail against the original code. No test asserts the wrong behavior as if it were expected. If a mark for known failures is used, no fixed failure stays marked.
