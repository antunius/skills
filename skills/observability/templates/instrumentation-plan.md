# Plano de instrumentação — <serviço>

> Gerado pela skill `observability` (modo `plan`). Preencha cada seção; apague as instruções entre `<>`.
> Data: <AAAA-MM-DD> · Autor: <nome> · Status: rascunho | aprovado | implementado

## 1. Contexto

| Item | Valor |
|---|---|
| Serviço(s) | <`service.name` de cada um> |
| Stack | <linguagem, framework, versões> |
| Instrumentação existente | <OTel? Micrometer? dd-trace? nenhuma?> |
| Backend | <Prometheus/Grafana, Datadog, …> |
| Ambiente de deploy | <k8s, VM, serverless> |
| Collector | <agente/gateway/nenhum> |

## 2. Perguntas de operação

<O que a operação precisa responder. Cada sinal abaixo deve apontar para uma destas perguntas.>

1. <O checkout está funcionando para os usuários agora?>
2. <Qual dependência deixa o checkout lento?>
3. <O job noturno rodou?>

## 3. Jornadas críticas

| Jornada | Pontos envolvidos | Dono |
|---|---|---|
| <checkout> | <`POST /checkout` → Stripe → PostgreSQL → fila `orders`> | <time> |

## 4. Cobertura

Matriz completa em [`coverage.md`](coverage.md). Resumo das lacunas:

- <lacuna 1 — correção>

## 5. Sinais por ponto

| Ponto | Sinal | Nome / tipo | Atributos | Pergunta |
|---|---|---|---|---|
| `POST /checkout` | métrica | `http.server.request.duration` (auto) | método, rota, status, `error.type` | 1 |
| `POST /checkout` | span | auto + `checkout.payment.authorize` (manual) | `order.id`, `checkout.payment.method` | 2 |
| relatório noturno | métrica | `reports.nightly.last_success` (gauge, `s`) | `job.name` | 3 |

## 6. Atributos novos

<Atributos que não existem no catálogo `attributes.yaml`; inclua no catálogo.>

| Atributo | Valores | Onde pode ir | Motivo |
|---|---|---|---|
| `checkout.payment.method` | `card`, `pix`, `boleto`, `wallet` | métrica, span, log | recortar erros por meio de pagamento |

## 7. Erros

Classificação por ponto (ver `references/errors.md`):

| Ponto | Lado | É erro | Não é erro | `error.type` | Entra no SLI? |
|---|---|---|---|---|---|
| `POST /checkout` | inbound HTTP | 5xx, timeout | 4xx, 429 próprio, 499 | status, classe, `timeout` | 5xx/timeout sim |
| Stripe | outbound HTTP | 4xx, 5xx, timeout | — | status, `timeout` | sim (dependência crítica) |
| Pagamento recusado | negócio | — | sim (métrica de negócio) | — | não |

## 8. Custo estimado

| Sinal novo | Estimativa | Conta |
|---|---|---|
| <`checkout.payment.duration`> | <~1.600 séries> | <3 métodos × 2 resultados × 16 buckets × 17 pods> |
| <wide events> | <~2 GB/dia> | <200 req/s × 10% × 1 KB × 86.400> |

Orçamento: <dentro / acima — justificar exceção em `budget.yaml`>.

## 9. SLOs propostos

| SLO | SLI | Meta | Janela | Provisório? |
|---|---|---|---|---|
| <checkout-availability> | <sem erro do servidor ÷ válidas> | <99,5%> | 28d | <sim, medir até AAAA-MM-DD> |

## 10. Alertas propostos

| Alerta | Tipo | Severidade | Runbook |
|---|---|---|---|
| <CheckoutErrorBudgetBurnFast> | burn rate 14,4× (1h/5m) | page | `runbooks/checkout-availability.md` |
| <NightlyReportMissing> | ausência | ticket | `runbooks/nightly-report.md` |

## 11. Dashboards

- Dashboard padrão de serviço: <`checkout-overview`>
- Específicos: <…>

## 12. Passos de implementação

1. <Setup do SDK por variáveis de ambiente>
2. <Auto-instrumentação de HTTP/DB>
3. <Spans manuais e métricas de negócio>
4. <Logs com trace_id>
5. <SLO, alertas, dashboards>

## 13. Como verificar

- <comando para rodar localmente com a stack de `docker-compose.observability.yaml`>
- <o que deve aparecer: métrica X no Prometheus, trace atravessando A → B, log com trace_id>
- <`python scripts/lint_metrics.py observability/metrics.yaml`>

## 14. Decisões pendentes

- [ ] <decisão — quem decide>
