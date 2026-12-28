# Mode `postmortem`

Paths start at the skill's folder. `resilience/` is the folder in the project.

- **Typical requests:** "we had an incident when X went down", "reproduce the incident".
- **Steps:** timeline → trigger failure → scenario that reproduces it locally → run and confirm it reproduces the symptom → fix → run again → the scenario becomes a regression test in CI.
