# Elixir / Erlang (BEAM)

Frameworks foco: Phoenix, Ecto, Oban.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/erlang e hexdocs.
- **Versões:** `opentelemetry_api`, `opentelemetry`, `opentelemetry_exporter` 1.x (traces estáveis); **métricas e logs OTel na BEAM ainda experimentais**. Bibliotecas `opentelemetry_phoenix`, `opentelemetry_ecto`, `opentelemetry_oban`, `opentelemetry_bandit`/`opentelemetry_cowboy`, `opentelemetry_finch`/`opentelemetry_req`. Confira no Hex.
- **Docs:** https://opentelemetry.io/docs/languages/erlang/ · https://hexdocs.pm/opentelemetry

## 1. Detectar

- **Manifesto:** `mix.exs`, `mix.lock`.
- **Instrumentação existente:** `opentelemetry*`, `:telemetry`, `telemetry_metrics`, `prom_ex`, `telemetry_metrics_prometheus`, `appsignal`, `new_relic_agent`, `sentry`.
- **Entradas:** `router.ex` (`get "/users/:id"`), LiveView, `Oban.Worker`, consumers Broadway, `Quantum`.
- **Saídas:** `Finch`, `Req`, `Tesla`, `HTTPoison`; Ecto; `Redix`; producers Broadway/Kafka; SDKs.

## 2. Setup

```elixir
# mix.exs
{:opentelemetry_exporter, "~> 1.0"},
{:opentelemetry, "~> 1.0"},
{:opentelemetry_api, "~> 1.0"},
{:opentelemetry_phoenix, "~> 2.0"},
{:opentelemetry_bandit, "~> 0.2"},      # ou opentelemetry_cowboy
{:opentelemetry_ecto, "~> 1.0"},
{:opentelemetry_oban, "~> 1.0"},

# config/runtime.exs
config :opentelemetry,
  span_processor: :batch,
  traces_exporter: :otlp
config :opentelemetry_exporter,
  otlp_protocol: :http_protobuf,
  otlp_endpoint: System.get_env("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")

# application.ex — antes de iniciar o supervisor
OpentelemetryBandit.setup()
OpentelemetryPhoenix.setup(adapter: :bandit)
OpentelemetryEcto.setup([:my_app, :repo])
OpentelemetryOban.setup()
```

(As opções de `setup` mudam entre versões — confira o README de cada pacote.) Em releases, `:opentelemetry` deve iniciar antes da aplicação (`releases: [my_app: [applications: [opentelemetry: :temporary]]]`).

## 3. Resource attributes

`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, ou `config :opentelemetry, resource: [service: %{name: "checkout", version: "1.42.0"}]`.

## 4. Auto-instrumentação

Na BEAM a instrumentação se apoia em eventos **`:telemetry`** que as bibliotecas emitem; os pacotes `opentelemetry_*` transformam esses eventos em spans.

| Tipo | Pacote | Observação |
|---|---|---|
| Servidor | `opentelemetry_phoenix` + `opentelemetry_bandit`/`_cowboy` | rota do router (`/users/:id`) |
| Cliente HTTP | `opentelemetry_finch`, `opentelemetry_req`, `opentelemetry_tesla` | propagação: confira por pacote |
| Banco | `opentelemetry_ecto` | |
| Jobs | `opentelemetry_oban` | propaga contexto pelo job |

## 5. Métricas

O caminho estável na BEAM hoje é **`:telemetry` + `telemetry_metrics`** com um reporter (Prometheus via `PromEx`/`TelemetryMetricsPrometheus`, ou OTLP quando o SDK de métricas estabilizar). Defina as métricas com nomes e unidades da semconv:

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

Atributos (`tags`) seguem `attributes.md` — sem IDs.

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

Exceções: `Tracer.record_exception(e, __STACKTRACE__)` num `rescue`.

**Propagação manual:** `:otel_propagator_text_map.inject([])` retorna a lista de headers; `:otel_propagator_text_map.extract(headers)` no consumidor, e crie o span com `links: [OpenTelemetry.link(...)]`.

**Contexto por processo:** o contexto vive no dicionário do processo. **Um processo novo (`Task.async`, `spawn`, `GenServer.cast`) não herda.** Capture e reanexe:

```elixir
ctx = OpenTelemetry.Ctx.get_current()
Task.async(fn ->
  OpenTelemetry.Ctx.attach(ctx)
  do_work()
end)
```

Ou use `OpentelemetryProcessPropagator.Task` (pacote `opentelemetry_process_propagator`).

## 7. Logs

`Logger` com formatter JSON (`LoggerJSON`) e metadados `trace_id`/`span_id` do span atual (pacote de metadados de logger do OTel ou processo que copia do contexto para `Logger.metadata`). Padrão: stdout + `filelog`.

## 8. Erros

- Phoenix: a instrumentação registra exceções do endpoint; erros de domínio retornados como `{:error, _}` não são erro técnico (`errors.md`).
- `error.type` = módulo da exceção (`inspect(e.__struct__)`) ou átomo do erro (`:timeout`).
- Crashes de processo supervisionado: observe reinícios via `:telemetry` / logs do supervisor.

## 9. Convivência

`PromEx`/`telemetry_metrics_prometheus` existentes: mantenha. APMs proprietários (AppSignal, New Relic) também consomem `:telemetry` — evite spans duplicados.

## 10. Desligar com segurança

O `:opentelemetry` faz flush ao parar a aplicação; em scripts/`mix` tasks, chame `:otel_tracer_provider.force_flush()` antes de sair.

## 11. Testes

```elixir
# config/test.exs
config :opentelemetry, traces_exporter: :none
# no teste
:otel_simple_processor.set_exporter(:otel_exporter_pid, self())
authorize(order)
assert_receive {:span, span(name: "checkout.payment.authorize")}
```

(`span/1` via `Record.defrecord` a partir de `opentelemetry/include/otel_span.hrl`.)

## 12. Armadilhas

- Processos novos perdem contexto (seção 6) — o erro mais comum.
- Rotas com parâmetro: use a rota do router (`/users/:id`), não o path.
- Ordem de inicialização em releases (seção 2).

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_TRACES_EXPORTER=console iex -S mix phx.server
```
