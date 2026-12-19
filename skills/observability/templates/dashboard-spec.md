# Dashboard: <título>

> Especificação neutra (independente de backend). A skill gera a partir dela o formato do backend
> (ex.: JSON do Grafana em `observability/dashboards/grafana/<uid>.json`). Referência: `references/dashboards.md`.

| | |
|---|---|
| **UID** | `<serviço>-overview` (fixo; alertas referenciam) |
| **Pergunta** | <"O serviço está saudável? Se não, onde?"> |
| **Público** | <plantão> |
| **Dono** | <time> |
| **Variáveis** | `env` (padrão `production`), `route` (top-k), `version` |
| **Marcações** | deploys (tags `deploy`, `<serviço>`), feature flags, incidentes |

Cada painel: **pergunta** · **sinal/métrica** · **agregação** · **atributos** · **visualização** · **unidade** · **limites** · **o que observar** · **links**.

---

## Dashboard padrão de serviço (preenchido — use como está, trocando `checkout`)

### Faixa 1 — SLOs

| # | Painel | Métrica / agregação | Visualização | Unidade | Limites | O que observar |
|---|---|---|---|---|---|---|
| 1 | Disponibilidade (28d) | SLI de `slo.yaml` | stat | % | vermelho abaixo da meta | abaixo da meta = budget estourado |
| 2 | Budget restante | 1 − (erro observado ÷ erro permitido) | gauge | % | amarelo < 25%, vermelho < 0 | segue a política de error budget |
| 3 | Burn rate (1h, 6h) | razão de erro ÷ (1 − meta) | timeseries | x | linhas em 14,4 e 6 | acima das linhas = alertas de page |

### Faixa 2 — RED de entrada

| # | Painel | Métrica / agregação | Atributos | Visualização | Unidade | O que observar |
|---|---|---|---|---|---|---|
| 4 | Requisições | taxa de `http.server.request.duration` (count) | por `http.route` (top 10) | timeseries | req/s | queda brusca = problema antes do serviço (LB, DNS) |
| 5 | Taxa de erro | com `error.type` ÷ total | por `error.type` | timeseries | % | um `error.type` novo após deploy |
| 6 | Latência p50/p95/p99 | percentis do histograma | total | timeseries | s | p99 acima do limite do SLO (linha) |
| 7 | Distribuição de latência | buckets do histograma | — | heatmap | s | bimodal = dois caminhos (cache/sem cache) |
| 8 | Rotas mais lentas | p95 por rota | `http.route` (top 10) | table | s | rota nova no topo |

### Faixa 3 — Dependências de saída (uma linha por dependência da `coverage.md`, críticas primeiro)

| # | Painel | Métrica / agregação | Atributos | Visualização | Unidade | O que observar |
|---|---|---|---|---|---|---|
| 9 | Erro por dependência | `http.client.request.duration`, `db.client.operation.duration`, `messaging.client.operation.duration` com `error.type` ÷ total | `server.address` / `db.system.name` / `messaging.destination.name` | timeseries | % | dependência crítica com erro = causa provável |
| 10 | Latência p95 por dependência | percentil | idem | timeseries | s | dependência lenta antes do serviço ficar lento |

### Faixa 4 — Saturação

| # | Painel | Métrica | Visualização | Unidade | O que observar |
|---|---|---|---|---|---|
| 11 | CPU e memória por instância | runtime/container | timeseries | %, By | memória subindo sem cair = vazamento |
| 12 | Pool de conexões | em uso vs máximo; espera | timeseries | {connection}, s | espera > 0 sustentada |
| 13 | Idade da mensagem mais antiga | por fila | timeseries | s | subindo = consumidores não acompanham |

### Faixa 5 — Links

| # | Painel | Conteúdo |
|---|---|---|
| 14 | Links | traces do serviço (filtro de erro), logs do serviço, runbooks, `coverage.md`, dashboard de negócio da jornada |

---

## Painéis específicos técnicos (adicione abaixo)

> Só sinais técnicos do serviço (filas, caches, jobs, chamadas internas). Métricas de negócio (pedidos,
> conversão, receita, recusas, logins) **não** entram aqui: vão para o dashboard de negócio abaixo (`DSH-06`).

| # | Painel | Pergunta | Métrica / agregação | Atributos | Visualização | Unidade | Limites | O que observar | Links |
|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | |

---

# Dashboard de negócio: <jornada> (documento separado; não junte com o de serviço)

> Copie esta parte para `observability/dashboards/business/<jornada>.md`. Uma jornada pode depender de vários
> serviços. Este dashboard mostra se o produto funciona, não onde o serviço quebrou. Referência: `references/dashboards.md` §7.

| | |
|---|---|
| **UID** | `<jornada>-business` |
| **Pergunta** | <"O checkout está vendendo normalmente?"> |
| **Público** | <produto, negócio> |
| **Dono** | <time de produto/domínio> |
| **Pasta / tags** | <domínio> · `business`, `<jornada>` |
| **Variáveis** | `env` (padrão `production`), `region`, com os mesmos nomes do dashboard de serviço |
| **Marcações** | as mesmas do dashboard de serviço: deploys, feature flags, incidentes |
| **Links** (com `keepTime`) | dashboards de serviço da jornada (`<serviço>-overview` de cada um) |

### Faixa 1: volume e tendência

| # | Painel | Métrica / agregação | Visualização | Unidade | O que observar |
|---|---|---|---|---|---|
| 1 | Pedidos criados | taxa de `checkout.orders.created` vs mesma hora há 1 semana (`offset 1w`) | timeseries | {order}/min | queda contra a semana anterior sem queda de tráfego |
| 2 | Conversão | concluídos ÷ iniciados | timeseries | % | queda depois de deploy ou flag (marcação) |
| 3 | Valor dos pedidos | p50/p95 de `checkout.cart.value` | timeseries | moeda | mudança brusca de ticket |

### Faixa 2: resultado por motivo

| # | Painel | Métrica / agregação | Atributos | Visualização | Unidade | O que observar |
|---|---|---|---|---|---|---|
| 4 | Recusas por motivo | taxa de `checkout.payments.declined` ÷ tentativas | `checkout.decline.reason` | timeseries | % | um motivo novo dominando = parceiro/regra mudou |

### Faixa 3: status técnico (opcional, no máximo uma faixa)

| # | Painel | Conteúdo | O que observar |
|---|---|---|---|
| 5 | SLOs da jornada | status verde/vermelho de cada SLO, com link para o `<serviço>-overview` | vermelho: abra o dashboard de serviço. Aqui **não** entram RED, latência, saturação nem CPU |
