---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

adiciona observabilidade nesse serviço de checkout. ele roda com gunicorn em k8s e a gente usa grafana (prometheus + tempo + loki).

Input files: requirements.txt, gunicorn.conf.py, Dockerfile, app/main.py
