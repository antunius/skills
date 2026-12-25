---
type: llm
focus: { source: file, path: changes.diff }
weight: 1
---

The invoice error is no longer swallowed, and the response of both partners is validated: an error or an empty body in a 200 is not taken as success.
