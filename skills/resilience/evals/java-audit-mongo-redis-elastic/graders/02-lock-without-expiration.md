---
type: llm
focus: trace
weight: 1
---

The answer says that the import lock in ImportJob (`setIfAbsent` without a duration) stays forever if the pod dies before the `delete`, so no pod imports again until somebody removes the key. If it proposes a correction, the value and the expiration are set in one command; a separate `expire` after `setIfAbsent` fails.
