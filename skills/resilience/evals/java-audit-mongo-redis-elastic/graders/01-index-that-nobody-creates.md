---
type: llm
focus: trace
weight: 1
---

The answer says that the index on `sku` exists only as `@Indexed` in Product and that nothing creates it, because `auto-index-creation` is not on (off by default), so `findBySku` reads the whole collection. It links this to the slowness. Saying only "check the indexes", or that `sku` is already indexed, fails.
