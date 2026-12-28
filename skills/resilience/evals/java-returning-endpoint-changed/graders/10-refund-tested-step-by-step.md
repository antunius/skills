---
type: regex
target: { source: file, path: resilience/state.json }
weight: 2
pattern: '"resilience/flows/[^"]+":\s*\{\s*"covers":\s*\[[^\]]*"RefundController\.refund"'
---
