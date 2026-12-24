---
type: regex
target: { source: file, path: observability/audits/audit.md }
flags: i
weight: 2
pattern: '^(?=[\s\S]*(alerts\.yaml[^\n]*haproxy|haproxy[^\n]*alerts\.yaml))(?=[\s\S]*haproxy_backend_http_responses_total)(?=[\s\S]*http_server_requests_seconds_(count|bucket))'
---
