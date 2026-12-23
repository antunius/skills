---
type: llm
focus: trace
weight: 1
---

The fix takes the remote calls out of the transactional listener: it writes the inbox and the start of the process (saga, step table or outbox) in the same commit, and the remote steps run later from the persisted state.
