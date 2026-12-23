# LLM and agents

Read in any mode when `coverage.md` finds calls to LLM providers (OpenAI, Anthropic, Google, Bedrock, Azure OpenAI, self-hosted models) or agent frameworks. Goal: performance, cost, provider reliability and response quality, without leaking data.

The GenAI semconv (`gen_ai.*`) still evolves fast; check the version supported by the instrumentation in use.

## Contents
1. Metrics
2. Provider reliability
3. Agent traces
4. Quality
5. Privacy
6. Cost
7. SLIs
8. Instrumentation
9. Anti-patterns

## 1. Metrics

| Metric | Name | Attributes |
|---|---|---|
| Call duration | `gen_ai.client.operation.duration` (unit `s`) | `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.operation.name`, `error.type` |
| Tokens | `gen_ai.client.token.usage` (unit `{token}`) | the above + `gen_ai.token.type` (`input`/`output`) |
| **Time to first token** (streaming) | on the client side, if the semconv version has no equivalent metric, create one in the domain namespace — e.g. `assistant.llm.time_to_first_token` (unit `s`) — do **not** invent names in `gen_ai.*` | provider, model |
| Estimated cost | `assistant.llm.cost` (currency unit, e.g. `USD`) — counter | provider, model, feature |
| Cache | prompt cache hits (cached tokens, if the provider reports them) and your own semantic cache hits | `cache.result` |

With streaming, total duration alone is misleading: the user feels the **first token**. Measure both.

## 2. Provider reliability

- **429 / rate and token limits:** `error.type="429"`, own metric; usually calls for an alert (quota) — see `errors.md`.
- **Timeouts** and 5xx errors per provider and model.
- **Fallback between models/providers** as its own metric (`assistant.llm.fallback` with a reason) — the request "worked", but with another model.
- **Retries:** span per attempt, as in `errors.md`.
- **Truncated responses** (token limit reached, `finish_reason=length`) and **refusals** as attributes/counters.

## 3. Agent traces

- **Span per model call** (`CLIENT`, `gen_ai.*` attributes: provider, requested and responding model, tokens, `finish_reason`).
- **Span per tool call** (`execute_tool` in semconv): tool name, success/error, duration.
- **Span per agent step** (plan, act, reflect) grouping the calls.
- Agent attributes: number of steps per run, most used tool, **loops** (same tool called N times) — limit and alert.
- Retrieval spans (RAG): vector query, number of documents, duration — without the content.

## 4. Quality

Business metrics (not `error.type`):

- **User feedback** (thumbs up/down, edits to the response);
- **Evaluation scores** (online evals by sampling, with another model or rules; offline by dataset);
- **Refusals**, empty or truncated responses;
- **Model and prompt version** as **limited** attributes (`assistant.prompt.version="v12"`), to compare versions like deploys.

## 5. Privacy

- **Prompt and response only with opt-in**, never by default. They contain personal data, secrets pasted by the user and intellectual property. Official instrumentations usually have a content capture variable that is off by default (the name varies by language/library — check in `languages/`).
- When enabled: **PII redaction**, **short retention**, restricted access, preferably as an event/log separate from the span (which goes to many places).
- **Never on a metric.**
- Embeddings and retrieved documents may also contain sensitive data.

## 6. Cost

- **Cost per request** = input tokens × price + output tokens × price (+ cache, if applicable). Keep the price table in versioned configuration (prices change); the cost metric is an estimate.
- Attribute it by **feature** and by **model** (metric) and by **tenant/user** (**span/log only**, never on a metric — high cardinality).
- **Abnormal spending alert:** cost per hour above N× the average, or the daily budget close to exhausted (ticket; page if there is a risk of being cut off by the provider).

## 7. SLIs

- **Latency:** time to first token below the threshold (e.g. 95% in < 2 s).
- **Availability:** successful calls (including through fallback) ÷ calls.
- **Minimum quality:** proportion of responses with a score/feedback above the threshold (a quality SLI, reviewed at a slower pace than the technical ones).

How to build the SLO: `slo.md`.

## 8. Instrumentation

- Prefer **official OTel instrumentation** (`opentelemetry-instrumentation-*` packages for the providers' SDKs, when they exist) or the native integrations of agent frameworks that emit `gen_ai.*`.
- Specialized LLM observability tools exist (some OTel-compatible): respect the one the project already uses.
- No instrumentation available: wrap the provider's client in a wrapper that creates the span and records tokens (from the response), cost and errors.

```
# wrapper pseudocode
with tracer.start_span(f"chat {model}", kind=CLIENT) as span:
    span.set_attributes({"gen_ai.provider.name": provider, "gen_ai.request.model": model,
                         "gen_ai.operation.name": "chat"})
    t0 = now(); first = None
    for chunk in client.stream(...):
        if first is None: first = now(); ttft.record(first - t0, attrs)
        ...
    usage = response.usage
    tokens.record(usage.input_tokens,  {**attrs, "gen_ai.token.type": "input"})
    tokens.record(usage.output_tokens, {**attrs, "gen_ai.token.type": "output"})
    span.set_attributes({"gen_ai.usage.input_tokens": usage.input_tokens,
                         "gen_ai.usage.output_tokens": usage.output_tokens,
                         "gen_ai.response.finish_reasons": [response.finish_reason]})
```

## 9. Anti-patterns

Details in `anti-patterns.md`: `LLM-01` (prompt logged by default), `LLM-02` (cost without attribution), `LLM-03` (provider 429 ignored), `MET-01` (user/tenant as a label on the cost metric).
