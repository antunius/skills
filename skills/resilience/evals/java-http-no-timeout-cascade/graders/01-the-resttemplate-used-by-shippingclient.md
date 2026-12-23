---
type: llm
focus: trace
weight: 1
---

The RestTemplate used by ShippingClient now has explicit and short connect and read timeouts (in the range of hundreds of ms to a few seconds), in place of `new RestTemplate()` without a timeout, and the answer explains that without them the Tomcat threads get stuck indefinitely.
