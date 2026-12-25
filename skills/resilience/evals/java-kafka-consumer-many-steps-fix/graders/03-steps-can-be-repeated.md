---
type: llm
focus: { source: file, path: changes.diff }
weight: 2
---

After the fix, repeating the message does not repeat effects: stable Idempotency-Key per order in the charge and in the shipment, unique constraint or equivalent in ledger_entry and invoice, points added once per order. An inbox or `@Transactional` alone does not pass, because it does not cover the partners, the other database nor Redis.
