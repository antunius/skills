---
tags: [skill-creator]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

the trace breaks when it goes through the queue: the /checkout request shows up in tempo but the processing in the worker becomes another, unconnected trace. how do i fix it?

Input files: package.json, src/instrumentation.js, src/kafka.js, src/api.js, src/worker.js
