# Cobertura de observabilidade — <serviço>

> Gerado pela skill `observability` (modos `plan`/`audit`). Atualize a cada mudança de pontos de entrada/saída.
> Data: <AAAA-MM-DD> · Referência: `references/coverage.md`

**Legenda:** ✅ coberto · ⚠️ parcial (explique na coluna ou abaixo) · ❌ ausente · — não se aplica
**Criticidade:** C = crítica (entra no SLI da jornada) · N = não crítica

## Matriz

| Ponto | Tipo | Crit. | Métrica | Span | Propagação | Log correlacionado | Erro classificado | SLO | Alerta |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `POST /checkout` | inbound HTTP | C | ✅ | ✅ | ✅ | ⚠️ sem `trace_id` | ❌ 4xx conta como erro | ✅ | ✅ |
| `GET /orders/{id}` | inbound HTTP | N | ✅ | ✅ | ✅ | ✅ | ✅ | — | — |
| `orders` (consumer) | inbound fila | C | ❌ | ✅ | ❌ headers não extraídos | ✅ | ❌ | ❌ | ❌ |
| relatório noturno | inbound cron | N | ❌ | ❌ | — | ⚠️ só sucesso | ❌ | — | ❌ sem alerta de ausência |
| Stripe API | outbound HTTP | C | ✅ | ✅ | — terceiro | ✅ | ✅ | ✅ no SLI | ⚠️ sem runbook |
| PostgreSQL | outbound banco | C | ✅ | ✅ | — | ✅ | ✅ | — | — |
| `orders` (producer) | outbound fila | C | ⚠️ sem duração | ✅ | ✅ | ✅ | ✅ | — | — |
| OpenAI | outbound LLM | N | ❌ tokens/custo | ✅ | — terceiro | ✅ | ⚠️ 429 ignorado | — | ❌ |

<Substitua as linhas de exemplo pelos pontos reais do serviço. Uma linha por ponto.>

## Lacunas, por impacto

| # | Ponto | Lacuna | Correção | Anti-pattern |
|---|---|---|---|---|
| 1 | `orders` (consumer) | contexto não extraído dos headers; trace para na fila | extrair `traceparent` e criar span `CONSUMER` com link | `ASY-04` |
| 2 | relatório noturno | job pode não rodar sem ninguém saber | gauge de último sucesso + alerta de ausência | `ALR-06` |
| 3 | `POST /checkout` | 4xx marcado como erro | só 5xx/timeout no inbound | `ERR-01` |

## Notas

- <Decisões de criticidade, exceções, pontos fora do escopo.>
