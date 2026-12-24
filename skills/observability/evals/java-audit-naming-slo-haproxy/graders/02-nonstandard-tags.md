---
type: regex
target: { source: file, path: observability/audits/audit.md }
flags: i
weight: 2
pattern: '^(?=[\s\S]*(userId[^\n]*(ATR-03|MET-01)|(ATR-03|MET-01)[^\n]*userId))(?=[\s\S]*(paymentMethod[^\n]*ATR-03|ATR-03[^\n]*paymentMethod))(?=[\s\S]*(\bReason\b[^\n]*ATR-03|ATR-03[^\n]*\bReason\b))(?=[\s\S]*(salesChannel[^\n]*ATR-03|ATR-03[^\n]*salesChannel))'
---
