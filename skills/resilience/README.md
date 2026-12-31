# resilience

[![skills.sh](https://skills.sh/b/antunius/skills)](https://skills.sh/antunius/skills)

A Claude Code skill that finds where a Java/Spring service breaks, breaks it on purpose in a local environment, applies the right pattern and proves the fix with the same experiment, before and after.

The proof is not "it answered 200". It is the business rule still holding after the failure: one charge per order, stock never negative, each event applied once.

This file is for people. The instructions Claude follows are in [SKILL.md](SKILL.md).

## Install

With the [skills CLI](https://skills.sh/docs/cli) (Node.js 22.20+), in the project where you want to use it:

```bash
npx skills add antunius/skills --skill resilience -a claude-code
```

Add `-g` to install it for all your projects. `npx skills update` brings new versions.

Or for your user, with this repository's updater, which keeps a backup and can roll back. From a clone of [antunius/skills](https://github.com/antunius/skills):

```bash
python3 skills/update-skills/scripts/update_skills.py resilience
```

It installs the version in `main` on GitHub, not your local changes. Run the same command to update. Choose one of the two for a user-wide install, so they do not manage the same copy.

**Requirements:** Python 3.9+ for the scripts, with no packages to install. Docker to run the experiments; without it, the skill still audits, writes the scenarios and tests, and says what was not run.

## Use

Ask in your own words, in any language:

| You ask | Mode | You get |
|---|---|---|
| "Is this service resilient?" · "What if step 7 of 10 fails?" | `audit` | Risks ranked by impact, in `resilience/audit.md`. Does not change the service's code |
| "Simulate the database going down" · "Reproduce this incident" | `inject` | A scenario that shows the failure, with numbers |
| "Avoid duplicate charges" · "Apply a circuit breaker" | `fix` | The pattern applied, with a test that reproduces the failure |
| "Did the fix work?" | `verify` | The same scenario again, in a before/after table |
| "I want to run a gameday" | `gameday` | A plan to train the team for incidents |

A general question such as "what if Kafka goes down?" goes through the whole cycle. For a failure that reached production, ask "why did the audit not catch this?": the skill explains the gap before it changes any code.

**Not for:** logic bugs unrelated to failure or concurrency, telemetry and postmortems (use `observability`), or pure load testing.

## What it covers

| Domain | Examples |
|---|---|
| [HTTP dependencies](references/faults/http-dependency.md) | slow, down, 5xx, 429, changed contract |
| [Database](references/faults/database.md) | slow, exhausted pool, deadlock, failover |
| [Messaging](references/faults/messaging.md) | duplicates, ordering, poison messages, lag, broker down |
| [Consistency](references/faults/consistency.md) | dual write, sagas, flows that stop midway |
| [Business rules](references/faults/business-rules.md) | duplicate requests, race conditions, oversell |
| [Cache](references/faults/cache.md) | Redis down, stampede, stale data |
| [Instance lifecycle](references/faults/instance-lifecycle.md) | dead pod, deploy, shutdown, probes |
| [Overload](references/faults/overload.md) | traffic spikes, retry storms, cascades |
| [Network and infrastructure](references/faults/network-infra.md) | partition, DNS, TLS, clock |

[patterns.md](references/patterns.md) says when to use each pattern and when not to.

## What it creates in your project

Everything goes in `resilience/`, except the Java tests, which go in `src/test/java/<package>/resilience/`. The main parts:

- `audit.md`: the assessment.
- `scenarios/` and `flows/`: the experiments. A flow makes each step of a long operation fail, one at a time.
- `up.sh`, `test.sh`, `down.sh`: run everything again without Claude.
- `state.json`: what was already analyzed. The next run reads only what changed, and still runs every test. Keep it in git and do not edit it by hand.

## Safety

- Failures are injected only locally: Docker Compose or Testcontainers.
- Shared staging and production require your explicit confirmation, a limited blast radius and a numeric abort criterion.
- The runner undoes the faults at the end, even after an error, Ctrl+C or SIGTERM. After a `kill -9`, `chaos.py cleanup` undoes what was left on. Some cannot be undone, such as a published message; see [scenario-format.md](references/scenario-format.md).

## Run the scripts directly

From this folder:

```bash
python3 scripts/scan_risks.py <repo>                    # risks found in the code and configuration
python3 scripts/scan_risks.py <repo> --flows            # operations with two or more writes, step by step
python3 scripts/scan_risks.py <repo> --failure-points   # every external call the scan finds
python3 scripts/state.py status <repo>                  # what changed since the last save
python3 scripts/chaos.py scenario validate <file>       # checks a scenario without running it
python3 scripts/chaos.py scenario run <file> --dry-run  # shows what a scenario would do
```

To see sample findings, scan `scripts/assets/sample_repo`. In CI, `--fail-on high` makes the scan exit with 1 when it finds a high risk; [missed-failures.md](references/missed-failures.md) has the workflow snippet.

**Limits:** the scan reads text. It does not follow reflection, aspects or code inside libraries, so treat each finding as a hypothesis to confirm in the code.

## Work on the skill

| Folder | Content |
|---|---|
| `references/` | What Claude reads on demand: modes, failures by domain, patterns, Spring code |
| `scripts/` | Scanner, experiment runner and registry, with their tests |
| `templates/` | Scenarios, stubs, Docker files, reports and pattern code (inbox, outbox, saga, idempotency) |
| `evals/` | Sample projects and requests, with the criteria used to grade the skill's answers |

Run the script tests before opening a pull request:

```bash
python3 -m unittest discover -s scripts/tests
```
