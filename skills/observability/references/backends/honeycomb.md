# Honeycomb

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; confira a documentação de "Send data with OpenTelemetry").
- **Docs:** https://docs.honeycomb.io/send-data/opentelemetry/ · https://docs.honeycomb.io/notify/alert/slos/

## 1. Detectar

`HONEYCOMB_API_KEY`, `x-honeycomb-team` em config de exporter, endpoint `api.honeycomb.io`, Terraform `honeycombio_*`, Refinery (tail sampling da Honeycomb).

## 2. Envio

- **OTLP nativo:** `api.honeycomb.io:443` (gRPC) ou `https://api.honeycomb.io` (HTTP), header `x-honeycomb-team: <api key>` (EU: `api.eu1.honeycomb.io`).
- **Tail sampling:** Collector `tail_sampling` ou **Refinery** (proxy de amostragem da Honeycomb), que também ajusta contagens pelo sample rate.
- O SDK OTel puro é o caminho padrão.

## 3. Peculiaridades do modelo de dados

- Modelo orientado a **eventos largos**: cada span é um evento com todas as colunas; **alta cardinalidade é bem-vinda** (`user.id`, `tenant.id` como colunas).
- Datasets por `service.name` (ambientes separados por environment/API key).
- Métricas OTel são suportadas, mas o forte é consultar spans: RED sai direto de queries sobre spans.
- Amostragem: a Honeycomb usa o sample rate para reponderar contagens — com Refinery/atributo `SampleRate` as contagens ficam corretas mesmo amostradas.

## 4. Receitas de query (Query Builder)

| Pergunta | Query |
|---|---|
| Taxa de requisições | `VISUALIZE COUNT` · `WHERE span.kind = server` · `GROUP BY http.route` |
| Taxa de erro por `error.type` | `VISUALIZE COUNT` · `WHERE error = true` (ou `error.type exists`) · `GROUP BY error.type`; razão com derived column |
| p95/p99 | `VISUALIZE P95(duration_ms), P99(duration_ms)` · `WHERE span.kind = server` |
| SLI | derived column booleana (ex.: `AND(LT($duration_ms, 800), NOT($error))`) usada pelo SLO |
| Burn rate | burn alerts do SLO |
| Rotas mais lentas | `VISUALIZE P95(duration_ms)` · `GROUP BY http.route` · `ORDER BY P95 desc` · `LIMIT 10` |
| Cardinalidade | não é custo em spans; para métricas, página de uso |
| Logs de um trace | logs OTel aparecem no trace (mesmo `trace.trace_id`) |
| Traces por atributo | `WHERE tenant.id = t_9 AND http.route = /checkout` → clique num trace |
| "Por que está diferente?" | **BubbleUp**: compara os eventos lentos/com erro com a linha de base em todas as colunas |

## 5. SLO e alertas

- **SLOs** baseados em uma derived column booleana (evento bom = true); janela configurável; traduza `good`/`total` do `slo.yaml` para a expressão da coluna.
- **Burn alerts** (exaustão do budget em N horas) para page/ticket.
- **Triggers** para alertas sobre queries (taxa de erro, ausência com `COUNT = 0`).
- **Como aplicar:** Terraform `honeycombio_derived_column`, `honeycombio_slo`, `honeycombio_burn_alert`, `honeycombio_trigger`.

## 6. Dashboards

Boards com queries salvas; Terraform `honeycombio_board`. Marcações (markers) de deploy via API/CLI.

## 7. Custo e uso

Cobrança por **eventos** (spans, logs) por mês, não por cardinalidade. Controle com amostragem (Refinery/tail sampling) e filtros de spans ruidosos. Confira a página de preços.

## 8. Limites e armadilhas

- Spans demais (granularidade fina) é o principal custo.
- Amostragem sem registrar o sample rate → contagens subestimadas.
- Colunas demais por dataset têm limite — evite atributos com nomes dinâmicos.
