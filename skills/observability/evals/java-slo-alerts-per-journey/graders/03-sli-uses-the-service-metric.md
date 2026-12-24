---
type: llm
focus: trace
weight: 2
---

All SLIs and burn rate alerts use metrics emitted by the service itself (http_server_requests_seconds, spring_kafka_listener_seconds or equivalents), never haproxy_* metrics.
