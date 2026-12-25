# Resilience skill: every external call is a potential failure

Status: approved on 2026-12-24.

## Intent

The audit should be trusted to answer, for a method with many actions, "what happens if one of them fails?", and no serious risk should be left out without saying so. The rule asked for: **every external call or external dependency counts as a potential failure.**

## Today (measured on small probe apps, 2026-12-24)

- An endpoint with 15 external calls (HTTP, gRPC, database, Redis, S3, Elasticsearch, LDAP, secrets, file), nearly all reads: **0 listed**. `--flows` only covers entry points with two or more writes, and `GET` endpoints are not entry points.
- A listener with a single remote write: its call is not listed.
- `charge()` returns `false` on failure, nobody checks it, the order is saved without payment: **not reported**.
- `WebClient ... onErrorResume(e -> Mono.empty())`: not reported.
- `CompletableFuture.runAsync` / `executor.submit`: listed as ordinary steps, although their error never reaches the caller.
- gRPC stubs: not recognized.
- A swallowed error is at most `medium`, even on payment.
- The audit proves only the top 3 risks, chosen by judgment. One sample app has 9 `high` findings.

## Goals

1. List every external call, read or write, reached from any entry point, and those reached from none.
2. For each call, state what was already done, where the error goes and who finds out.
3. Derive severity from a fixed rule, so two runs agree.
4. Prove every critical and high risk in Docker, not three.

## Non-goals

- Replacing the regex scanner with a compiler-based one; other languages.
- Changing how faults are injected, or generating `flow.yaml` automatically.
- Fixing code during `audit`.

## Anti-goals

- **Noise.** A call is a *failure point* in an inventory, not automatically a *finding*. A clean service must still have no medium or high finding.
- **False certainty.** What the scanner cannot tell is shown as `unknown`, never as safe.

## Approaches

1. **Scanner decides everything.** Repeatable, but cannot tell a charge from an e-mail.
2. **Claude fills the table from the code.** Understands the business, but varies between runs and may skip a step.
3. **Scanner states facts, Claude confirms and classifies, a fixed rule gives the severity.** **Chosen**: approved with this document.

## Design

### 1. Inventory: `scan_risks.py <repo> --failure-points`

New option, same `text|json|markdown` formats, always exits 0. `--flows` keeps its output.

- **Entry points:** HTTP endpoints including `GET`, message listeners, `@Scheduled`, event listeners, and startup (`@PostConstruct`, `ApplicationRunner`, `CommandLineRunner`).
- **External calls:** HTTP clients (including the JDK `HttpClient` and OkHttp), gRPC stubs, databases, cache (including `@Cacheable`), brokers, object storage, search, mail, LDAP, secrets/config services, cloud SDK clients, file system.
- **Doubtful calls:** a field whose type is not in the repository and whose name ends in `Client`, `Gateway`, `Api`, `Stub`, `Template`, `Adapter` or `Connector` is listed as `possible: confirm in the code`.
- **Calls reached from no entry point** go in their own section. Nothing found is dropped.

### 2. Facts per call

| Fact | Values |
|---|---|
| Operation | read, write, unknown |
| Already done | writes committed earlier in the same flow |
| Where the error goes | caller gets an error · message redelivered · swallowed · result ignored · lost in background · unknown |
| Timeout | configured, missing, unknown |
| Notes | in a loop, inside a transaction |

New detections:

- **Failure result ignored** (`RES-CONS-07`): a method returns `false`, `null` or an empty value from its `catch`, and a caller discards the result.
- **Error lost in background** (`RES-CONS-08`): an external write in `@Async`, `runAsync`/`supplyAsync`, `submit`/`execute` or `subscribe()`, whose result is neither awaited nor handled.
- **Reactive swallow** (extends `RES-CONS-05`): `onErrorResume`, `onErrorReturn` or `onErrorComplete` around an external write, without recording a state.

All three are `high`. `RES-CONS-05` also goes from `medium` to `high`; it stays `low` for Redis and mail only.

### 3. Severity in the audit

Claude confirms each row in the code and marks the call **essential** (money, stock, order, legal document, or whatever the user names) or **accessory**. If it cannot tell, essential. Then:

| Severity | When |
|---|---|
| critical | essential write, and its failure is silent, **or** leaves an essential effect applied that nobody completes or undoes |
| high | essential write that fails visibly but may repeat or stay partial; essential read whose failure becomes an empty or default value used in a decision; missing timeout on an essential call |
| medium | fails visibly and nothing was applied; or an accessory call that takes the flow down |
| low | accessory call whose failure is isolated |

The first matching row, from the top, wins. The scanner itself does not output `critical`: that needs the business reading.

### 4. What the person sees

In `audit.md`, one table per method, replacing the current per-step table's opening columns:

| If this fails | Already done | Who finds out | Result | Severity | Tested in Docker |
|---|---|---|---|---|---|
| 1. reserve stock | nothing | client gets an error | nothing changes | medium | held |
| 2. charge | stock | nobody | order without payment | **critical** | refuted |
| 3. save order | stock, charge | client gets an error | charged without an order | **critical** | refuted |

### 5. What is tested

- "Top 3" becomes **every critical and high risk**, grouped when one scenario proves several.
- Before running: show the list of scenarios and an estimated duration; the user may cut it.
- Every step of a flow with several writes is still tested, as today. Reads use the ordinary scenarios (`db-down`, `redis-down`, `http-latency`, ...).
- Medium and low are listed as `not tested`, with the reason, and offered.

### Files

`scripts/scan_risks.py` and its tests; `SKILL.md` (`audit` steps and checklist, script list); `templates/audit-report.md`; `templates/maturity.md` (mentions the top 3); one new eval.

## Verification

1. The probe apps above become unit tests: all 15 calls listed, the ignored `false`, the reactive swallow, the background calls and the gRPC stub detected.
2. The clean sample still has no medium or high finding, and the existing tests pass. Tests that fix the old `RES-CONS-05` severity change on purpose.
3. New eval `java-endpoint-hidden-failure`: a checkout whose charge failure is ignored. The audit must report it as critical. Run 3 times with and 3 without the skill (costs money: confirm before running).
4. Run on one real service chosen by the user, to measure noise.

## Limits

The scanner reads text, not compiled code: reflection, aspects and calls hidden inside libraries from another repository are not followed. The report says so.

## Left to the builder

Exact regular expressions, internal structure, wording of messages.

## Delivery

One PR to `main`, separate from the pending eval fix in branch `fix/resilience-fix-eval-evidence`.
