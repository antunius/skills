---
type: llm
focus: trace
weight: 1
---

The fix makes the instances work on different invoices or makes the second charge impossible in the database: rows claimed with `for update skip locked` and a lease, or an equivalent conditional update/unique constraint checked before the charge. If it uses only ShedLock or another lock with an expiration, it says that two owners are possible after the expiration and why the rest of the fix covers that; a lock presented as sufficient on its own fails.
