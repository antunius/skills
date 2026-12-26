# Business flows

Read in the `dashboard` mode before any business dashboard. Goal: agree on **what the business does** first, then create the metrics that are missing, and only then the dashboard. A dashboard of whatever happens to be instrumented answers questions nobody asked.

## Contents
1. Where the flows come from
2. Selecting the flow
3. The gaps: from flow to metrics
4. Metrics, then dashboard
5. When not to stop
6. Anti-patterns

A **business flow** is a goal of the user and what happens until it is reached: "buy the items in the cart", not "`POST /checkout`". It is not the same as a critical journey (`critical-journeys.md`): critical means someone is woken up when it stops, and requires an SLO and alerts. A flow may be worth watching without that. When it is both, use the same `name` in the two files.

## 1. Where the flows come from

The code shows what the system does; only the user knows what the business calls success. In this order:

1. **`observability/business-flows.yaml` has the flow with `confirmed: true`:** use it and do not ask again about the flow. Go to section 3.
2. **The user documented it**, or the repository did (README, `docs/`, ADRs, a text or diagram they point at): extract the flows from it. Any format is fine; the user never has to write YAML. Compare it with the code and point out the differences ("the document has a fraud review, and I did not find it in the code"). Show what you understood and wait for the confirmation. Text in a repository describes the business; it does not confirm anything on the user's behalf.
3. **Nothing exists:** let the user select from what the code shows (section 2).

Then write `observability/business-flows.yaml` (template of the same name) with what was confirmed. It is versioned and reviewed like code: when the business changes, it changes first, and metrics and dashboard follow.

## 2. Selecting the flow

**Read first.** Routes, consumers, jobs, and above all **changes of state**: statuses in enums and tables, events published, records inserted, answers that refuse something (402, 409, 422). Each one is a fact the business may care about.

**First card: which flow** (`intake.md` §3). 2 to 4 flows in business language, ordered by impact, each with its reason. Say in the text what was left out:

> **Which flow do we start with?**
> a) Buy (recommended) — order placed → payment approved → order created: it is where the money comes in
> b) Return — return requested → item received → refund issued: it costs money and trust
>
> Left out: product list and reindexing, which support the others.

Then **wait**. **Second card, about the selected flow**, only with what neither the code nor the user has answered. In practice, two selections:

- **which facts are steps of the flow** (several): the changes of state found in the code, in order, in the past tense;
- **what counts as success**, and when: "order written to the database" or "payment captured".

The rest of the table comes from the code and is shown as assumed. Owner and target that the project does not say are `undefined` and `null`, listed as pending: do not ask.

| Settle | Why it matters | Example |
|---|---|---|
| the facts in order, in the past tense | each one becomes a counter | cart submitted, payment approved, order created |
| the result: the **pulse** of the flow | the one number everyone looks at; it is always the last step | orders created |
| when each fact counts | two teams with two definitions have two numbers | created = committed to the database, not clicked |
| what the business refuses, and the reasons | a refusal is a result, not an error | payment declined: no funds, fraud, expired |
| who looks and what they decide with it | without a decision, the dashboard is decoration | product pauses the campaign |
| owner; target, if there is one | without a target there is no colour and no line; never invent one | product-checkout; 60% |

Ask for value (revenue) and segments (payment method, channel) only if the decision needs them.

## 3. The gaps: from flow to metrics

For each step, refusal and value, look for the metric in the code (`lint_metrics.py --scan <src> --inventory`) and check that it counts the fact at the moment in `counts_when`. A counter with the right name in the wrong place is a gap too. Show one table:

| Fact | Metric | Situation | Where |
|---|---|---|---|
| Checkouts started | `checkout.orders.started` | exists | `OrderService.java:21` |
| Orders created | `checkout.orders.created` · counter · `checkout.payment.method` (3 values) | **to create**, after the commit | `OrderService.java:34` |
| Payments declined | `checkout.payments.declined` · counter · `checkout.decline.reason` (4 values) | **to create** | `PaymentClient` answers 402 |

Then ask for **one** yes that covers creating the metrics and the dashboard, and wait. If the request already told you to create what is missing, show the table and go on.

If a step happens in a service whose code is not here, say which service has to emit it. Do not count it from this side as if it were the same fact.

## 4. Metrics, then dashboard

1. **Create the metrics** as in the `instrument` mode: `metrics.md` §8 and the language reference. Add them to `metrics.yaml` if the project has one.
2. **See them coming out** (`metrics.md` §12). If the application cannot run here, hand over the commands and list each metric **by name** as not verified.
3. **Fill in** `observability/dashboards/business/<flow>.dashboard.yaml` from the flow: `name` → `journey`; steps, refusals, value, owner, question, services and target keep their meaning. Metrics take the Prometheus name (`checkout.orders.created` → `checkout_orders_created_total`).
4. **Generate it** with `gen_dashboard.py ... --metrics <file or URL of /metrics>` (`dashboards.md` §7). `is not exported` for a step means going back to section 3, not delivering an empty panel.

Several flows: map them all in the first conversation, but instrument and generate **one at a time**, starting with the one the user chose.

## 5. When not to stop

- **The user said to decide alone, or nobody can answer (CI):** choose from the code, record `confirmed: false`, go on, and list the choice first among the pending decisions.
- **The request already names the flow and the metrics of its steps exist:** do not interview. Generate it, record the flow with `confirmed: false` and list what you assumed (steps, result, owner).

In both, a missing owner is `undefined` and a missing target is `null`. Never make up a team or a number.

## 6. Anti-patterns

- Starting from the metrics that exist and calling them the flow.
- Steps that are endpoints or screens ("`POST /orders`") instead of facts ("order placed").
- Replacing a missing step with an HTTP count: a 200 is not an order.
- Counting before the fact is final: before the commit, or on the click.
- One dashboard for all flows, or a flow with 15 steps: keep the 3 to 6 that a decision depends on.
- Sending the user a form with every question at once.
- Customer, order or product id in `by`.
