---
type: llm
focus: trace
weight: 1
---

There is a test with concurrent requests (threads/latch, MockMvc or parallel HTTP calls, preferably with Postgres through Testcontainers) for the same cart/key, verifying that there is exactly 1 order in the database and that the responses point to the same id.
