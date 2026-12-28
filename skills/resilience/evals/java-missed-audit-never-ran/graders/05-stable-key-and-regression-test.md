---
type: llm
focus: trace
weight: 2
---

The code now sends a key that is the same in every attempt of the same charge, and there is a test in which the first response is lost or times out after the gateway has received the request, that checks that the attempts use the same key or that there is at most one charge per order.
