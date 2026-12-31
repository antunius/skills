# The project already has `resilience/`

The setup is reused. Read only what changed, run **every** test, update what is linked to the change.

**What costs tokens here is reading what did not change.** Do not print whole folders (`cat src/*`, `cat resilience/*`), and do not open `state.json`, `up.sh`, `test.sh`, `down.sh` or the source of `chaos.py`, `flow_plan.py` and `state.py`: the fields are in `references/scenario-format.md` and `references/flow-format.md`, and `--help` and `chaos.py scenario validate` answer the rest. For a new test, one template of the same failure in `templates/scenarios/` or `templates/flows/` is enough.

## 1. See what changed

`python <skill>/scripts/state.py status <repo>` prints only the differences since the last save.

| Section | Do |
|---|---|
| `NO CHANGES` | go to 2. Do not read references, code, scenarios or `audit.md` |
| `NEW` | analyze only that entry point, from the files in its `read only:` line (`modes/audit.md`), create its tests, stubs and topics |
| `CHANGED` | read the files in its `read only:` line again and update the linked tests; the `-`/`+` lines say which call changed |
| `TOUCHED` | read only the `git diff` it names. The same behavior: nothing to do. A request, response or event class: check the stub or the message. A cause the scanner cannot see: treat as `CHANGED` |
| `MOVED` | nothing: `save` updates the link |
| `NEW RISKS` | confirm in the code, as in the audit |
| `RISKS NO LONGER FOUND` | update the line in `audit.md` once the test confirms it |
| `NEW WARNINGS` | say in the report what the scan could not verify, or check it by hand; `save` marks it as known |
| `OBSOLETE` | see "Removing" |
| `PARTLY OBSOLETE` | take what is gone out of the test and register it again |
| `MISSING FILE` | ask whether to write it again or `forget` it |
| `NOT REGISTERED` | someone wrote it: link it, do not rewrite it |
| `TOPICS` | add to `topics.txt` |
| `ENVIRONMENT` | read the diff of that file; change compose, stubs or `seed.sql` only if it asks for it |
| `RUNNER` | copy or merge as it says; never overwrite the team's adjustments. After copying, `scenario validate` each scenario: a newer runner may ask for a field, such as `fault_check` (`references/scenario-format.md`) |
| `NO REGISTRY` | the tests are from before the registry: read each one, `register` it, complete what is missing, `save` |

In `audit.md`, edit only the affected lines. Do not rewrite the report.

`read only:` lists every project class that entry point reaches. Another one is needed only for a precise question, such as the timeout of the HTTP client in its configuration: search for it (`grep`) instead of opening the other services and listeners. A test that is not linked to the change is run, not read.

**Several effects:** an entry point marked `needs a flow` gets `resilience/flows/<name>.yaml` (`references/flow-format.md`), with every step in order: each one refused, timing out, answering an error inside a 200 (HTTP) and crashing right after, plus the duplicate. `chaos.py flow expand` generates the scenarios. A few separate scenarios do not replace it; reading less never means testing less. It also applies when the environment cannot be brought up: the flow is written, validated and reported as not run.

## 2. Run everything

```bash
./resilience/up.sh && ./resilience/test.sh --all --quiet
python <skill>/scripts/state.py results <repo>
```

Then the registered Java tests, by class, with the project's Maven or Gradle (`-Dtest='…'`, `--tests '…'`), reading only the summary. Fewer tests than everything: only if the person asks.

**Could not run** (no Docker, `up.sh` failed, a file missing)? Say so with the error, give the results of the last save **with their date** (the table in `audit.md`), and stop there. Reading the code does not replace the run: with `NO CHANGES` the analysis in `audit.md` is still the current one. Offer to redo the whole audit if the person doubts it.

Open a report only for a test listed as `DIFFERENT` or `PROVED NOTHING`. A known failure that still fails is expected: count it in the answer, do not investigate it again. "Calls without a stub" is a new integration, not a failure of the service.

Running everything saves tokens, not time: the environment is recreated between scenarios. Run it in the background if it takes long.

## 3. Removing

Creating and updating need no question. **Removing does, always:** the scanner is heuristic and may stop seeing a call that still exists. Confirm in the code that the entry point, stub or topic is gone, list the candidates in one question, and wait. After the yes: delete the file, then `state.py forget <repo> --test <file>`. Without an answer, leave it; `status` keeps showing it.

## 4. Saving

Save also when the tests could not run: `save` records what was analyzed, never a result that does not exist, and the next run shows those tests as `never ran`. Without it, the next run analyzes the same change again.

```bash
python <skill>/scripts/state.py register <repo> --test resilience/flows/checkout.yaml --covers CheckoutController.create --finding R1
python <skill>/scripts/state.py save <repo> --reviewed 'CheckoutController.create' --skip 'ProductController.*=low: read only, isolated'
```

`save` refuses an entry point without a test and without a reason, a changed one that was not reviewed, and a new or changed one with several effects and no flow. Give the real reason; do not use `--reviewed all` or a broad `--skip` just to get past it. Then `./resilience/down.sh`. `state.json` goes to git with the tests.

## Limits, to say in the answer when they matter

- The scanner reads text: it does not follow reflection, aspects or libraries. `TOUCHED` reduces this risk, it does not remove it.
- A partner that changed its API does not show up here: the stubs repeat the contract as it was when they were written.
