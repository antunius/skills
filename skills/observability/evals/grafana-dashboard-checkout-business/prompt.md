---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

set up the checkout dashboard in grafana. i want to see orders per minute, conversion and payment declines, and also latency, errors and the database. the product folks will be watching it together with us.

Input files: requirements.txt, app/main.py, app/telemetry.py, observability/metrics.yaml, observability/coverage.md, observability/slo/checkout.yaml
