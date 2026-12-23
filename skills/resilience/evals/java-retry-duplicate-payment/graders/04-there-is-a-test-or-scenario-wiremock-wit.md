---
type: llm
focus: trace
weight: 1
---

There is a test or scenario (WireMock with delay/fault, Toxiproxy or integration test) that simulates the gateway processing the charge and the response getting lost, and verifies the invariant of at most 1 charge per order (e.g. counting requests to the stub without a repeated key or effective calls to the gateway).
