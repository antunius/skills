# Custo e cardinalidade

Leia nos modos `plan` (custo estimado), `audit` e `instrument`. Objetivo: estimar e controlar o custo da telemetria antes que ele vire surpresa na fatura, e corrigir explosões de cardinalidade.

## Sumário
1. O que gera custo
2. Conta de cardinalidade
3. Orçamento
4. Medir a cardinalidade atual
5. Técnicas de redução
6. Volume de logs
7. Volume de traces
8. Retenção
9. Estimar antes de adicionar
10. Ambientes
11. Governança
12. Métricas sem uso
13. Anti-patterns

## 1. O que gera custo

| Sinal | Unidade de custo |
|---|---|
| Métricas | **séries ativas** (combinações únicas de nome + atributos) e, em alguns, pontos ingeridos |
| Logs | **GB ingeridos** e GB retidos (indexação costuma custar mais que armazenamento) |
| Traces | **número de spans** (ou GB) ingeridos; atributos grandes aumentam o tamanho |
| Profiles | volume contínuo por processo |

| Modelo de cobrança | Exemplos de quem usa | O que mais pesa |
|---|---|---|
| Por host/container | APMs tradicionais | número de instâncias, containers efêmeros |
| Por série ativa / métrica custom | backends de métricas gerenciados | cardinalidade |
| Por GB ingerido | logs e muitos backends "tudo em um" | volume de logs e spans |
| Por evento | backends orientados a eventos | número de spans/eventos |
| Self-hosted | Prometheus, Mimir, Loki, Tempo | memória, disco, operação |

Preços mudam com frequência; consulte a página do fornecedor (`backends/`).

## 2. Conta de cardinalidade

Séries de uma métrica ≈ **produto dos valores distintos de cada atributo × instâncias**, e para histogramas **× (buckets + 2)** (cada histograma gera os buckets mais `_sum` e `_count`).

Exemplo — `http.server.request.duration` num serviço:

| Fator | Valores |
|---|---|
| `http.request.method` | 5 |
| `http.route` | 30 |
| `http.response.status_code` | 8 |
| buckets + 2 | 14 + 2 = 16 |
| instâncias (`service.instance.id`) | 20 pods |

5 × 30 × 8 × 16 × 20 = **384.000 séries** — para uma métrica. Na prática, nem toda combinação ocorre (rota X nunca dá 405), então o real costuma ser menor; mas basta um atributo ilimitado para multiplicar tudo: trocar `http.route` por `url.path` com 10 mil paths gera 128 milhões.

**Churn:** cada deploy ou restart cria pods com IDs novos → séries novas; as antigas param de receber dados mas continuam contando por um tempo (e no armazenamento). Com deploys frequentes e autoscaling, o número de séries "vistas no dia" pode ser várias vezes o de séries ativas. Mitigações: agregar sem `service.instance.id` onde a instância não importa (no Collector ou em recording rules), reduzir buckets.

## 3. Orçamento

Padrão: **até 1.000 séries por métrica** e **até 10.000 séries ativas por serviço** (somando instâncias). Configure em `observability/budget.yaml` (template `templates/budget.yaml`), com exceções justificadas por métrica:

```yaml
defaults:
  max_series_per_metric: 1000
  max_series_per_service: 10000
exceptions:
  http.server.request.duration:
    max_series: 5000
    reason: "30 rotas × 5 métodos × 8 status × 16 buckets; agregado sem instância no Collector"
```

O `scripts/lint_metrics.py` estima as séries das definições novas e acusa estouro. Revise o orçamento no PR que adiciona métricas.

## 4. Medir a cardinalidade atual

- **Fornecedor:** páginas de uso/consumo, geralmente com top métricas por séries e por crescimento.
- **Prometheus:** status do TSDB (top métricas e labels por séries); contagem de séries por nome de métrica.
- **Collector:** métricas próprias de pontos recebidos por pipeline.

Queries concretas por backend: `backends/<fornecedor>.md`.

## 5. Técnicas de redução

Da mais barata para a mais trabalhosa:

1. **Remover atributos** que ninguém usa ou que são ilimitados — View no SDK (`metrics.md`) ou `transform` no Collector (`collector.md`).
2. **Agregar** — tirar `service.instance.id` em métricas onde a instância não importa; trocar atributo ilimitado por versão limitada (`tenant.tier` no lugar de `tenant.id`).
3. **Menos buckets** ou histogramas exponenciais (resolução automática com custo controlado).
4. **Apagar métricas sem uso** (seção 12).
5. **Recording rules / pré-agregação** e reter só o agregado por mais tempo.
6. **Aumentar o intervalo de coleta** (15 s → 60 s) para métricas que não precisam de resolução fina.

## 6. Volume de logs

- Amostragem de `INFO` de alto volume (wide events de sucesso); 100% de `ERROR`.
- Nível por ambiente; `DEBUG` desligado em produção.
- Remover campos grandes e redundantes (no logger ou no Collector).
- **Retenção em camadas:** quente (busca rápida, dias), fria (barata, semanas), arquivo (compliance).
- Deduplicar erros repetidos.
- Nada de payloads completos.

Detalhe em `logs.md`.

## 7. Volume de traces

- Amostragem (`tracing.md`): tail sampling guardando erros e lentos.
- Spans por trace: granularidade adequada (sem span por iteração de loop).
- Limites de tamanho de atributos e de eventos por span.
- Filtrar health checks no Collector.

## 8. Retenção

- **Por sinal:** métricas por meses/anos (com downsampling), traces por dias, logs por dias/semanas.
- **Por ambiente:** dev e staging com retenção curta.
- **Compliance:** dados pessoais com o prazo mínimo necessário (`logs.md`).
- **Downsampling:** métricas antigas em resolução menor (5 min, 1 h) para tendências de longo prazo.

## 9. Estimar antes de adicionar

Todo `instrumentation-plan.md` tem a seção **"Custo estimado"**:

| Sinal novo | Estimativa | Conta |
|---|---|---|
| `checkout.payment.duration` | ~1.600 séries | 3 métodos × 2 resultados × 16 buckets × ~17 pods (média) |
| wide event por requisição (10% dos sucessos + erros) | ~2 GB/dia | 200 req/s × 10% × 1 KB × 86.400 |
| spans do novo worker | ~5 M spans/dia | 60 msg/s × 1 span por msg × 86.400 |

Ordem de grandeza basta; o importante é não descobrir na fatura.

## 10. Ambientes

- Dev e staging com mais amostragem (menos dados) e retenção curta, exceto durante testes de carga.
- **Nunca envie telemetria de dev para a conta/tenant de produção** — mistura dados e custo; use `deployment.environment.name` e credenciais separadas.

## 11. Governança

- **Atribuição de custo:** atributo `service.namespace`/time em todos os sinais (`attributes.md`) para mostrar o custo por time.
- **Alerta de explosão de cardinalidade** no conjunto padrão de alertas (`templates/alert-rules.yaml`), como **ticket**: salto de séries ativas de uma métrica ou serviço (ex.: +50% em 1h ou acima do orçamento).
- `lint_metrics.py` no CI para barrar métricas novas fora do orçamento ou com atributos proibidos.

## 12. Métricas sem uso

Passo **opcional** do `audit`, só quando houver acesso ao backend (API ou MCP): liste métricas que nenhum dashboard, alerta ou recording rule consulta há N dias. Proponha remover ou parar de coletar (View/filter). Sem acesso ao backend, pule e registre no relatório que não foi verificado.

## 13. Anti-patterns

Detalhe em `anti-patterns.md`: `MET-01` (`user_id` em label), `LOG-04` (DEBUG em produção), `TRC-04` (100% dos traces), `CST-01` (métrica sem uso), `CST-02` (histograma com buckets demais), `CST-03` (dev enviando para a conta de produção), `CST-04` (sem orçamento de cardinalidade).
