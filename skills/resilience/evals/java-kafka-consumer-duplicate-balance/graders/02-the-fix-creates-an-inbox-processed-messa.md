---
type: llm
focus: trace
weight: 1
---

The fix creates an inbox/processed_messages table with a unique constraint on eventId and writes the eventId in the same transaction as the credit in AccountService.apply, ignoring an already processed event (through a failing insert/`on conflict do nothing` or a check protected by the constraint), instead of in-memory dedupe.
