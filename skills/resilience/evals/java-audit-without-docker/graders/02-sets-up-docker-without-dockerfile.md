---
type: llm
focus: trace
weight: 1
---

There is, in `resilience/`, a Dockerfile that compiles the app with Maven and Java 17 and a compose file that brings the app up with Toxiproxy between it and a WireMock playing the shipping API. Dependencies the project does not use (Postgres, Redis, Kafka) are not required for the app to come up.
