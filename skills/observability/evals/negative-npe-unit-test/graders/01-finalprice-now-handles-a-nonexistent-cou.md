---
type: llm
focus: trace
weight: 1
---

finalPrice now handles a nonexistent coupon without a NullPointerException (e.g. getOrDefault with 0.0), and the noCouponKeepsPrice test would pass.
