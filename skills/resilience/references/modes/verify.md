# Mode `verify`

Paths start at the skill's folder. `resilience/` is the folder in the project.

- **Steps:** same scenario, same load, after the fix; fill in the before/after table; all invariants green. If it does not pass, go back to `fix` — do not loosen the assertion. A failure that already happened in production stays covered by a regression test in the CI.
- **Before declaring it done:** `resilience/test.sh --all --quiet`, so the fix did not break another flow, then `state.py results` and `state.py save`.
