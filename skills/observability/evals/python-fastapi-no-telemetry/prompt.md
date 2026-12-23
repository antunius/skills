---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

add observability to this checkout service. it runs with gunicorn on k8s and we use grafana (prometheus + tempo + loki).

Input files: requirements.txt, gunicorn.conf.py, Dockerfile, app/main.py
