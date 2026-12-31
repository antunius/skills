# observability

[![skills.sh](https://skills.sh/b/antunius/skills)](https://skills.sh/antunius/skills)

A Claude Code skill that plans, instruments, audits and operates observability with OpenTelemetry: metrics, logs, traces, SLOs, alerts and dashboards.

It starts from the questions operations needs answered, not from the data that happens to be available. Every new signal has to say what it answers, what it costs and who acts on it.

This file is for people. The instructions Claude follows are in [SKILL.md](SKILL.md).

## Install

With the [skills CLI](https://skills.sh/docs/cli) (Node.js 22.20+), in the project where you want to use it:

```bash
npx skills add antunius/skills --skill observability -a claude-code
```

Add `-g` to install it for all your projects. `npx skills update` brings new versions.

Or for your user, with this repository's updater, which keeps a backup and can roll back. From a clone of [antunius/skills](https://github.com/antunius/skills):

```bash
python3 skills/update-skills/scripts/update_skills.py observability
```

It installs the version in `main` on GitHub, not your local changes. Run the same command to update. Choose one of the two for a user-wide install, so they do not manage the same copy.

**Requirements:** Python 3.9+ for the scripts, with no packages to install. The exception is generating Grafana dashboards, which needs Python 3.11+ and `pip install 'grafana-foundation-sdk~=0.0.22'`.

## Use

Ask in your own words, in any language, or call a mode: `/observability <mode> [service, folder or journey]`.

| You ask | Mode | You get |
|---|---|---|
| "What should I monitor?" | `plan` | Inventory of entry and exit points, critical journeys and an instrumentation plan |
| "Add metrics" · "Add tracing" | `instrument` | The code changes, and how to see the signals arriving |
| "Is this well instrumented?" | `audit` | A report on every metric, tag, SLO, alert and dashboard. Changes nothing else |
| "What availability target?" | `slo` | One SLO per critical journey |
| "What should wake me up?" | `alerts` | Alert rules with tests, and their runbooks |
| "What should on-call do when X fires?" | `runbook` | The runbook, and first checks that run as queries |
| "Build a dashboard" | `dashboard` | A dashboard for all microservices, for one service or for a business flow |
| "Latency went up" · "I don't see the data in Grafana" | `debug` | Hypotheses with evidence, or the point where the signal stops |
| "Which alerts are noise?" | `oncall` | Load per shift and a verdict per alert |
| "Checkout is down" · "Write the postmortem" | `incident` | Help during the incident; afterwards, the postmortem and why nothing caught it earlier |
| "Can this go to production?" | `ready` | Ready, ready with risks or not ready, and what is missing |

Not sure where to start? Ask to "improve the observability here" and the skill asks what hurts most. A plain question, such as "what is burn rate?", gets an answer and creates no files.

Before some modes, the skill asks you to select what only you can decide, such as which journeys are critical. Then it runs to the end.

**Not for:** bugs unrelated to telemetry, Vercel metrics with `@vercel/functions`, or charts for business reports. To cause failures on purpose and fix them, use [`resilience`](https://github.com/antunius/skills/tree/main/skills/resilience).

## What it covers

- **Languages:** Java/Kotlin, Go, Python, Node/TypeScript, .NET, Ruby, PHP, Rust, Elixir, browser JavaScript, Android and iOS, in [references/languages/](references/languages/). Services whose code cannot be changed are covered by [zero-code.md](references/zero-code.md).
- **Backends:** Prometheus and Grafana, Datadog, New Relic, Honeycomb, Elastic, Sentry, CloudWatch, Azure Monitor and Google Cloud, in [references/backends/](references/backends/).
- **Beyond web services:** [frontend and mobile](references/frontend-mobile.md), [queues, jobs and pipelines](references/async-and-batch.md), [LLM calls and agents](references/llm.md).

It keeps the vendor and SDK your project already uses, and does not rename metrics without a migration plan.

## What it creates in your project

Each mode creates only its own part, in `observability/` unless the project already has another folder for it:

- `critical-journeys.yaml`: the journeys you confirmed; SLOs and alerts start from it.
- `coverage.md` and `instrumentation-plan.md`: what exists and what is missing.
- `slo/`, `alerts/`, `runbooks/` and `dashboards/`: versioned as code.
- `audits/` and `incidents/`: dated reports and postmortems.

## Safety

- Nothing is applied to Grafana without showing you the plan and getting your confirmation. `grafana_apply.py` changes nothing unless it gets `--apply`.
- The alert drill causes a real failure, so it injects only with `--apply`, and only against a local Prometheus unless you allow a shared one. Never use it in production.
- The skill instruments so that personal data and secrets are removed at the source, with the Collector as a second barrier.

## Run the scripts directly

From this folder:

```bash
python3 scripts/lint_metrics.py --scan <src> --inventory             # every metric created in the code
python3 scripts/lint_metrics.py --exposition <url or file>           # metrics the application really exports
python3 scripts/lint_rules.py <repo>/observability --summary         # SLOs, alerts and dashboards
python3 scripts/readiness.py <repo>/observability --service <name>   # can this service go on call?
python3 scripts/alert_review.py --prometheus <url> --days 28         # are the alerts worth it?
python3 scripts/investigate.py --alert <name> --prometheus <url> --runbooks <repo>/observability/runbooks   # first checks of an alert
python3 scripts/grafana_apply.py --path <repo>/observability         # what would change in Grafana
```

`grafana_apply.py` reads `GRAFANA_URL` and `GRAFANA_TOKEN` from the environment. For Prometheus, a token goes in `PROMETHEUS_TOKEN`, never in the command.

**Limits:** the code scan cannot read names built from variables or helpers. It lists them as `UNRESOLVED`, to check by hand. Metrics created by libraries only show up with `--exposition`.

## Work on the skill

| Folder | Content |
|---|---|
| `references/` | What Claude reads on demand: signals, SLOs, alerts, languages, backends |
| `scripts/` | Linters, dashboard generator, and alert, on-call and readiness tools, with their tests |
| `templates/` | SLOs, rules, runbooks, dashboards, Collector configuration and reports |
| `evals/` | Sample projects and requests, with the criteria used to grade the skill's answers |

Run the script tests before opening a pull request. Without the Grafana SDK, the dashboard tests are skipped:

```bash
python3 -m unittest discover -s scripts/tests
```
