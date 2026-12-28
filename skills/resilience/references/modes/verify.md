# Mode `verify`

Paths start at the skill's folder. `resilience/` is the folder in the project.

- **Steps:** same scenario, same load, after the fix; fill in the before/after table; all invariants green. If it does not pass, go back to `fix` — do not loosen the assertion.
- **Before declaring it done:** `resilience/test.sh --all --quiet`, so the fix did not break another flow, then `state.py results` and `state.py save`.
