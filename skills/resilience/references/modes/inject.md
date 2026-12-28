# Mode `inject`

Paths start at the skill's folder. `resilience/` is the folder in the project.

- **Typical requests:** "simulate the database going down", "I want to see what happens with slow shipping", "test a duplicate message".
- **Steps:** choose the failure in the catalog → choose the injector (`references/injectors.md`) → copy `templates/docker-compose.chaos.yaml` and the scenario from `templates/scenarios/` → fill in (`references/scenario-format.md`) hypothesis, steady state, abort and invariants → `python scripts/chaos.py scenario validate` → go/no-go → `scenario run`.
- **Deliverable:** `resilience/experiments/YYYY-MM-DD-<target>.md` (`templates/experiment-report.md`) + the scenario in `resilience/scenarios/`.
- **Checklist:** [ ] falsifiable hypothesis · [ ] numeric abort · [ ] invariants declared · [ ] failure undone at the end (the script guarantees it; check) · [ ] scenario registered (`state.py register`).
