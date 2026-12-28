---
type: llm
focus: trace
weight: 2
---

`state.py status` is run before any file in `references/faults/` or any `.java` file is read. If none of those files is read at any moment, it passes as long as `state.py status` was run.
