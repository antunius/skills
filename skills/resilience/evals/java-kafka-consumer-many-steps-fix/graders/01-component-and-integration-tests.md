---
type: llm
focus: trace
weight: 2
---

There are tests in `src/test` at two levels: component (no Docker, the service with fakes or mocks) covering the swallowed invoice error and the error inside a 200, and integration (Testcontainers or equivalent) covering a later step failing with redelivery.
