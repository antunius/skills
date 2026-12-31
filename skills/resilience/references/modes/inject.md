# Mode `inject`

Paths start at the skill's folder. `resilience/` is the folder in the project.

- **Typical requests:** "simulate the database going down", "I want to see what happens with slow shipping", "test a duplicate message", "reproduce the incident".
- **Reproducing something that happened:** start from what triggered it, and confirm that the symptom of the scenario is the one seen in production. If it is different, the hypothesis is wrong.
- **Steps:** choose the failure in the catalog → choose the injector (`references/injectors.md`) → copy `templates/docker-compose.chaos.yaml` and the scenario from `templates/scenarios/` → fill in (`references/scenario-format.md`) hypothesis, steady state, abort, `fault_check`, `recovery` and invariants → `python scripts/chaos.py scenario validate` → go/no-go → `scenario run`.
- **Deliverable:** `resilience/experiments/YYYY-MM-DD-<target>.md` (`templates/experiment-report.md`) + the scenario in `resilience/scenarios/`.
- **Checklist:** [ ] falsifiable hypothesis · [ ] numeric abort · [ ] invariants declared · [ ] `fault_check` shows that the failure reached the app · [ ] `recovery` measured · [ ] failure undone at the end (the script guarantees it; check) · [ ] scenario registered (`state.py register`).
