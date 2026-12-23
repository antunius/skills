# Elixir / Erlang (BEAM)

Focus frameworks: Phoenix, Ecto, Oban.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/erlang and hexdocs.
- **Versions:** `opentelemetry_api`, `opentelemetry`, `opentelemetry_exporter` 1.x (stable traces); **OTel metrics and logs on the BEAM are still experimental**. Libraries `opentelemetry_phoenix`, `opentelemetry_ecto`, `opentelemetry_oban`, `opentelemetry_bandit`/`opentelemetry_cowboy`, `opentelemetry_finch`/`opentelemetry_req`. Check on Hex.
- **Docs:** https://opentelemetry.io/docs/languages/erlang/ · https://hexdocs.pm/opentelemetry

## 1. Detect

- **Manifesto:** `mix.exs`, `mix.lock`.
- **Existing instrumentation:** `opentelemetry*`, `:telemetry`, `telemetry_metrics`, `prom_ex`, `telemetry_metrics_prometheus`, `appsignal`, `new_relic_agent`, `sentry`.
- **Entries:** `router.ex` (`get "/users/:id"`), LiveView, `Oban.Worker`, Broadway consumers, `Quantum`.
- **Exits:** `Finch`, `Req`, `Tesla`, `HTTPoison`; Ecto; `Redix`; Broadway/Kafka producers; SDKs.

## 2. Setup

```elixir
# mix.exs
{:opentelemetry_exporter, "~> 1.0"},
{:opentelemetry, "~> 1.0"},
{:opentelemetry_api, "~> 1.0"},
{:opentelemetry_phoenix, "~> 2.0"},
{:opentelemetry_bandit, "~> 0.2"},      # or opentelemetry_cowboy
{:opentelemetry_ecto, "~> 1.0"},
{:opentelemetry_oban, "~> 1.0"},

# config/runtime.exs
config :opentelemetry,
  span_processor: :batch,
  traces_exporter: :otlp
config :opentelemetry_exporter,
  otlp_protocol: :http_protobuf,
  otlp_endpoint: System.get_env("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")

# application.ex — before starting the supervisor
OpentelemetryBandit.setup()
OpentelemetryPhoenix.setup(adapter: :bandit)
OpentelemetryEcto.setup([:my_app, :repo])
OpentelemetryOban.setup()
```

(The `setup` options change between versions — check each package's README.) In releases, `:opentelemetry` must start before the application (`releases: [my_app: [applications: [opentelemetry: :temporary]]]`).

## 3. Resource attributes

`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, or `config :opentelemetry, resource: [service: %{name: "checkout", version: "1.42.0"}]`.

## 4. Auto-instrumentation

On the BEAM, instrumentation relies on **`:telemetry`** events emitted by the libraries; the `opentelemetry_*` packages turn those events into spans.

| Type | Package | Note |
|---|---|---|
| Server | `opentelemetry_phoenix` + `opentelemetry_bandit`/`_cowboy` | route from the router (`/users/:id`) |
| HTTP client | `opentelemetry_finch`, `opentelemetry_req`, `opentelemetry_tesla` | propagation: check per package |
| Database | `opentelemetry_ecto` | |
| Jobs | `opentelemetry_oban` | propagates context through the job |

## 5. Metrics

The stable path on the BEAM today is **`:telemetry` + `telemetry_metrics`** with a reporter (Prometheus through `PromEx`/`TelemetryMetricsPrometheus`, or OTLP once the metrics SDK stabilizes). Define the metrics with semconv names and units:

```elixir
def metrics do
  [
    distribution("checkout.payment.duration",
      event_name: [:checkout, :payment, :stop], measurement: :duration,
      unit: {:native, :second},
      reporter_options: [buckets: [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]]),
    counter("checkout.orders.created", event_name: [:checkout, :order, :created], tags: [:payment_method])
  ]
end

:telemetry.execute([:checkout, :order, :created], %{count: 1}, %{payment_method: "pix"})
```

Attributes (`tags`) follow `attributes.md` — no IDs.

## 6. Traces

```elixir
require OpenTelemetry.Tracer, as: Tracer

def authorize(order) do
  Tracer.with_span "checkout.payment.authorize", %{attributes: %{"order.id": order.id}} do
    case Gateway.authorize(order) do
      {:ok, auth} -> {:ok, auth}
      {:error, :timeout} = err ->
        Tracer.set_status(:error, "gateway timeout")
        err
    end
  end
end
```

Exceptions: `Tracer.record_exception(e, __STACKTRACE__)` in a `rescue`.

**Manual propagation:** `:otel_propagator_text_map.inject([])` returns the list of headers; `:otel_propagator_text_map.extract(headers)` in the consumer, and create the span with `links: [OpenTelemetry.link(...)]`.

**Context per process:** the context lives in the process dictionary. **A new process (`Task.async`, `spawn`, `GenServer.cast`) does not inherit it.** Capture and reattach:

```elixir
ctx = OpenTelemetry.Ctx.get_current()
Task.async(fn ->
  OpenTelemetry.Ctx.attach(ctx)
  do_work()
end)
```

Or use `OpentelemetryProcessPropagator.Task` (package `opentelemetry_process_propagator`).

## 7. Logs

`Logger` with a JSON formatter (`LoggerJSON`) and `trace_id`/`span_id` metadata from the current span (OTel's logger metadata package or a process that copies from the context to `Logger.metadata`). Default: stdout + `filelog`.

## 8. Errors

- Phoenix: the instrumentation records endpoint exceptions; domain errors returned as `{:error, _}` are not technical errors (`errors.md`).
- `error.type` = exception module (`inspect(e.__struct__)`) or the error atom (`:timeout`).
- Crashes of supervised processes: observe restarts through `:telemetry` / supervisor logs.

## 9. Coexistence

Existing `PromEx`/`telemetry_metrics_prometheus`: keep them. Proprietary APMs (AppSignal, New Relic) also consume `:telemetry` — avoid duplicated spans.

## 10. Shutting down safely

`:opentelemetry` flushes when the application stops; in scripts/`mix` tasks, call `:otel_tracer_provider.force_flush()` before exiting.

## 11. Tests

```elixir
# config/test.exs
config :opentelemetry, traces_exporter: :none
# in the test
:otel_simple_processor.set_exporter(:otel_exporter_pid, self())
authorize(order)
assert_receive {:span, span(name: "checkout.payment.authorize")}
```

(`span/1` through `Record.defrecord` from `opentelemetry/include/otel_span.hrl`.)

## 12. Pitfalls

- New processes lose context (section 6) — the most common mistake.
- Routes with parameters: use the router's route (`/users/:id`), not the path.
- Startup order in releases (section 2).

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_TRACES_EXPORTER=console iex -S mix phx.server
```
