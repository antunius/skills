---
type: regex
target: { source: file, path: observability/audits/audit.md }
flags: i
weight: 2
pattern: '^(?=[\s\S]*\|[^|\n]*ordersCreated[^\n]*\|)(?=[\s\S]*\|[^|\n]*orders\.declined[^\n]*\|)(?=[\s\S]*\|[^|\n]*orders\.payment\.duration[^\n]*\|)'
---
