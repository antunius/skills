# Datadog

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; detalhes de ingestão OTel mudam com frequência — confira a documentação "OpenTelemetry in Datadog").
- **Docs:** https://docs.datadoghq.com/opentelemetry/ · https://docs.datadoghq.com/service_management/service_level_objectives/

## 1. Detectar

`datadog.yaml`, `DD_API_KEY`/`DD_SITE`/`DD_SERVICE`/`DD_ENV`/`DD_VERSION`, bibliotecas `dd-trace*`/`ddtrace`, Helm `datadog`, Terraform `datadog_*`, `datadogexporter` em config do Collector.

## 2. Envio

| Caminho | Quando |
|---|---|
| **SDK OTel → Datadog Agent com ingestão OTLP** (`otlp_config` no Agent, portas 4317/4318) | Agent já instalado; quer manter OTel no código |
| **SDK OTel → Collector com `datadog` exporter** (contrib) ou a distribuição de Collector da Datadog (DDOT) | pipeline OTel completo, vários backends |
| **`dd-trace` (bibliotecas proprietárias)** | projeto já usa; recursos específicos (profiling, ASM) |

**Coexistência:** nunca `dd-trace` e SDK OTel instrumentando as mesmas bibliotecas (spans duplicados). `dd-trace` tem modo de API OTel (o código usa API OTel, o `dd-trace` implementa) — opção de migração gradual.

**Para não ficar preso:** código com API OTel + semconv; Datadog como destino.

## 3. Peculiaridades do modelo de dados

- **Unified service tagging:** `service.name` → `service`, `deployment.environment.name` → `env`, `service.version` → `version`. Defina os três sempre.
- **Temporality:** prefira **delta** para métricas OTel enviadas ao Datadog.
- **Histogramas:** OTel histogram → **distribution** (percentis calculados no servidor, agregáveis); confira o modo de mapeamento (distributions vs counters por bucket) no exporter.
- **Nomes:** métricas OTel mantêm o nome com pontos; spans HTTP viram operação + recurso (`http.route`).
- Correlação logs ↔ traces: `dd.trace_id`/`trace_id` no log; o Datadog aceita o ID OTel (128 bits) — confira a conversão na versão do pipeline.

## 4. Receitas de query

| Pergunta | Query (Datadog) |
|---|---|
| Taxa de requisições | `sum:http.server.request.duration.count{service:checkout} by {http.route}.as_rate()` (ou métricas `trace.*` do APM) |
| Taxa de erro por `error.type` | `sum:http.server.request.duration.count{service:checkout,!error.type:none} by {error.type}.as_count() / sum:http.server.request.duration.count{service:checkout}.as_count()` |
| p99 | `p99:http.server.request.duration{service:checkout}` (distribution) |
| SLI | SLO baseado em métrica (bons/total) ou em monitor (seção 5) |
| Burn rate | alerta de burn rate nativo do SLO |
| Rotas mais lentas | `top(p95:http.server.request.duration{service:checkout} by {http.route}, 10, 'mean', 'desc')` |
| Cardinalidade | **Metrics Summary** / "Usage" (custom metrics por métrica e tags) |
| Logs de um trace | `trace_id:<id>` no Log Explorer; ou aba Logs no trace |
| Traces por atributo | Trace Explorer: `service:checkout @http.route:/checkout status:error` |
| Exemplar → trace | gráficos de métricas APM levam ao trace; para métricas OTel, use Trace Explorer pelo período |

(Os nomes exatos das métricas dependem do mapeamento OTel → Datadog configurado — confira no Metrics Explorer.)

## 5. SLO e alertas

- **SLOs nativos:** baseados em métrica (bons ÷ total), em monitor, ou time-slice. Traduza o `slo.yaml`: `good`/`total` → numerador/denominador; janela 28d → use 30d (as janelas nativas são 7/30/90 dias) e registre a diferença.
- **Burn rate:** alerta de burn rate nativo do SLO (configure as janelas longa/curta de `alerting.md`).
- **Monitors:** metric, APM, log, composite; `notify_no_data` para ausência; `{{#is_alert}}` e link de runbook na mensagem; tags `team:` e `service:` para roteamento.
- **Como aplicar:** Terraform `datadog_service_level_objective`, `datadog_monitor`, `datadog_dashboard_json`. API direta não está na v1 da skill.

## 6. Dashboards

JSON de dashboard (export/import) ou Terraform `datadog_dashboard_json`. Template variables `service`, `env`, `version`. Marcações de deploy automáticas com `version`.

## 7. Custo e uso

Cobrança por host/container (infra/APM), **custom metrics por combinação única de métrica + tags**, spans indexados/ingeridos, logs ingeridos e indexados. Página **Usage** e **Metrics without Limits** (escolher quais tags indexar) para controlar cardinalidade. Confira a página de preços.

## 8. Limites e armadilhas

- Tags de alta cardinalidade em métricas custom → fatura.
- `env` ausente → dados misturados entre ambientes.
- Dois pipelines (Agent com dd-trace + Collector OTel) enviando a mesma telemetria.
- Retenção de spans: só os indexados ficam pesquisáveis por longo prazo (retention filters).
