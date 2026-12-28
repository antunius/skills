# Mode `fix`

Paths start at the skill's folder. `resilience/` is the folder in the project.

- **Typical requests:** "how do I fix this?", "apply a circuit breaker", "avoid duplicate charges".
- **Steps:** symptom from the experiment → pattern in `references/faults/<domain>.md` → "when NOT to use" in `references/patterns.md` → implement with `references/java-spring.md` and `templates/patterns/` → integration test (`templates/FaultInjectionIT.java`) that fails before and passes after.
- **Cycle for a failure proven in Docker,** one at a time:
  1. write the test in the cheapest level that still proves it (`references/java-spring.md` §10) and run it **without** the mark: it has to fail for the same reason seen in Docker. If it passes, the test is wrong;
  2. fix. Steps that can simply be repeated: `templates/patterns/idempotent-steps/`. Steps that may be refused after another one that has to be undone: `templates/patterns/saga/`;
  3. remove `@KnownFailure` if it was there; the test now passes, and the ones without a failure still pass;
  4. repeat the same scenario in Docker (`verify`), update the table in `audit.md` and run `state.py save --reviewed <entry>`. Never loosen an assertion to make it pass: what is still failing stays marked, with the reason.
- **Done, in a flow with several external effects** (with or without the template):
  - every call that may repeat **sends** a stable key per step; "the partner should deduplicate by id" is a question to ask, not a protection;
  - the listener only writes inbox + initial state; the remote calls run outside it and outside a transaction;
  - the listener's retry window covers the outage the business wants to survive: `FixedBackOff(1000, 2)` gives up after 2 s, and an ordinary restart of a partner sends the orders to the DLT. Once the steps can be repeated, widen it (`KafkaErrorHandlerExample.java`), or say the current window in seconds and ask;
  - a permanent refusal has a destination at **every** step: compensate the previous ones, or be unable to happen after the point of no return. Nothing retries forever;
  - attempts are limited, and whatever exhausts them becomes a visible state with an alert;
  - an accessory step (e-mail, push) neither blocks nor takes down the flow;
  - there is a written test that fails a middle step and checks the effects at the destination. If there is no way to run it, deliver the test anyway and say that it was not run.
- **Checklist:** [ ] pattern chosen by symptom, not by fashion · [ ] common mistake avoided · [ ] time budget closed · [ ] metrics exposed · [ ] test reproduces the failure.
