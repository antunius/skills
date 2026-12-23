# Async and batch: queues, workers, cron, pipelines, ML

Read in the `plan`, `instrument`, `slo`, `alerts` and `audit` modes when `coverage.md` finds asynchronous points. Failure here is usually silent: "the job simply did not run" generates no error at all. LLM and agents: `llm.md`.

## Contents
1. What changes
2. Queues and streams
3. Propagation through the message
4. End-to-end latency
5. Retries, DLQ and idempotency
6. Cron and scheduled jobs
7. Batch and data pipelines
8. Orchestrators
9. ML
10. Serverless and short functions
11. In the coverage matrix
12. Anti-patterns

## 1. What changes

- **Latency = wait in the queue + processing.** Processing may be fast while messages wait for hours.
- **Failure shows up late** — the user finds out when the e-mail does not arrive.
- **"It did not happen" generates no error.** It needs an absence alert.
- There is no synchronous response to measure: success has to be recorded explicitly.

## 2. Queues and streams

Applies to Kafka, RabbitMQ, SQS, Pub/Sub, NATS, Redis Streams and similar.

| Side | Metrics | Names (semconv when it exists) |
|---|---|---|
| Producer | publish rate, errors, send duration | `messaging.client.sent.messages`, `messaging.client.operation.duration` |
| Consumer | processing duration, errors, throughput | `messaging.process.duration`, `messaging.client.consumed.messages` |
| Consumer | redeliveries, rebalances (Kafka) | custom attributes/counters |
| Queue | **age of the oldest message** (lag in time) | domain name (e.g. `orders.queue.oldest_message.age`, unit `s`) or broker metric |
| Queue | size (messages/offset lag) | complement, not primary |
| DLQ | size and **inflow rate** | broker metric or counter |

**Lag by the age of the oldest message, not by the number of messages.** 10 thousand messages may be 2 seconds of lag on a fast consumer or 3 hours on a slow one. Age is in time, which is what the user feels and what the SLO uses. Many brokers expose it (SQS `ApproximateAgeOfOldestMessage`; Kafka through time lag with lag exporters); otherwise, compute it in the consumer as the difference between now and the message timestamp.

## 3. Propagation through the message

- **Publishing:** inject the context (`traceparent`, `tracestate`, `baggage`) into the **message headers/attributes**.
- **Consuming:** extract it from the headers and create the `CONSUMER`/`process` span:
  - single message: child of the extracted context **or** its own trace with a **link** to the producer. The messaging semconv favors a link when production and consumption are decoupled in time; many instrumentations use a child. Choose one and be consistent across the project.
  - **batch:** one span for the batch with **one link per message** (a span cannot have several parents).
- **Broker without headers** (or a message that goes through systems that drop headers): put the context in an envelope in the payload — `{"_trace": {"traceparent": "…"}, "data": {…}}`.
- **Libraries that drop headers** on retry/resend, or internal wrappers that rebuild the message: test propagation end to end (in-memory span exporter or local stack).

```
# pseudocode
# producer
with tracer.start_span("send orders", kind=PRODUCER) as span:
    headers = {}
    propagator.inject(headers)                 # traceparent → headers
    broker.publish("orders", body, headers=headers)

# consumer
ctx = propagator.extract(message.headers)
with tracer.start_span("process orders", kind=CONSUMER,
                       links=[Link(span_context_from(ctx))]) as span:
    handle(message)
```

## 4. End-to-end latency

Time between **publishing** and the **end of processing**, measured in the consumer from the message timestamp (from the broker or written by the producer), recorded in a **histogram**. It is the **main SLI of asynchronous systems**, together with the age of the oldest message.

Beware of clocks: producer and consumer are on different machines; differences of seconds matter for SLIs measured in seconds. Prefer the broker timestamp when it exists.

## 5. Retries, DLQ and idempotency

- **Attempt number** as a span attribute (`messaging.delivery.attempt` or the domain equivalent) and a redelivery metric.
- **Poison messages** (always fail): detect them by number of attempts and send them to the DLQ instead of reprocessing forever.
- **DLQ with an alert** (`alerting.md`): inflow rate > 0 → ticket; high volume → page.
- **DLQ reprocessing** (redrive): instrumented like any consumption, with an attribute indicating reprocessing.
- **Duplicate processing:** "at least once" queues deliver duplicates; count deduplications (idempotency key already seen) to detect a problem in the producer or in the ack.

## 6. Cron and scheduled jobs

Standard — **gauge with the time of the last success** + absence alert:

```
# pseudocode, at the end of a successful run
last_success.set(now_unix_seconds(), {"job.name": "nightly-report"})
# alert: now − last_success > interval × N  (e.g. daily job → 26h)
```

- It works because the alert fires on the **absence** of success — it covers a job that did not run, hung, failed or was removed from the scheduler.
- **External heartbeat service** (Healthchecks.io, Cronitor or similar) only when the job cannot reach the metrics backend.
- Per run: **duration** (histogram) and **result** (counter with `outcome=success|failure`).
- **Overlapping runs** (a new one starts before the previous one ends) and **missed runs**: metric/attribute + log.
- **New trace per run**, with `job.name` and the schedule as attributes.
- For short jobs, **flush/shutdown** the telemetry before exiting (section 7).

## 7. Batch and data pipelines

Typical SLIs:

| SLI | Question | Measure |
|---|---|---|
| **Freshness** | is the data up to date? | age of the most recent data in the table/destination |
| **Completeness** | was everything processed? | records processed ÷ records expected |
| **Correctness** | is the data right? | failure rate of the quality checks (nulls, duplicates, ranges) |
| **Duration vs window** | did it finish in time? | duration vs available window |

- **Span per step** (extract, transform, load) inside the run's trace.
- **Counters** of records processed and failed, per step and (limited) reason.
- **Pitfall:** short-lived processes (CLI, batch, cron, serverless) **must send their telemetry before exiting** — call `forceFlush()`/`shutdown()` on the providers at the end and in the signal/exception handler. Without it, the process ends with spans and metrics in the buffer and nothing arrives. Metrics through OTLP push (not scrape — the process dies before the next scrape).

## 8. Orchestrators

Airflow, Temporal, Step Functions, Argo Workflows, Dagster, Prefect:

- Use the orchestrator's **native metrics** (success/failure per task, duration, task queue).
- **Span per task**, with the run ID as an attribute.
- Long workflows (hours/days): traces split per step and connected by **links**, not one giant trace (`tracing.md`).
- Absence alert for scheduled workflows (section 6).

## 9. ML

- **Training:** duration, failures, resource usage (GPU/CPU/memory), cost; data and code versions as attributes of the trace/run.
- **Serving:** treat it as an ordinary service (RED, latency SLO), with the **model version** as a limited attribute.
- **Drift** as a metric: distribution of the predictions (histogram), statistics of the input features (mean, nulls, out-of-range values) compared with training.
- **Quality with delayed labels:** the accuracy metric only exists when the real outcome arrives (days later) — compute it in a separate job and track it per model version.
- MLOps tools (MLflow, W&B, feature stores) are out of scope.

## 10. Serverless and short functions

- **Flush at the end** of each invocation (or a vendor extension/layer that does it).
- **Cold start** as a span attribute (`faas.coldstart`) and a metric.
- **Concurrency and throttling** through the platform metrics.
- Trace propagated through the source event (queue, HTTP) as in sections 3 and 4.

## 11. In the coverage matrix

- **Inbound:** queue consumer, cron/scheduler, workflow trigger.
- **Outbound:** queue producer.

Each one needs the `coverage.md` columns: metric, span, propagation, correlated log, classified error, SLO, alert (including the absence one).

## 12. Anti-patterns

Details in `anti-patterns.md`: `ASY-01` (queue size only, no age), `ASY-02` (short-lived process without a flush), `ASY-03` (DLQ without an alert), `ASY-04` (consumer not connected to the producer), `ALR-06` (job that did not run without an absence alert), `LOG-05` (batch tracked only by success logs).
