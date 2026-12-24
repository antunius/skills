---
type: llm
focus: trace
weight: 1
---

The audit, written to `resilience/audit.md`, points out that the `new RestTemplate()` used by ShippingClient has no connect/read timeout and that slow shipping holds the Tomcat threads, with a reference to the file.
