# Métricas

Leia nos modos `plan`, `instrument` e `audit` sempre que for criar, nomear ou revisar métricas. Atributos (labels) estão em `attributes.md`; conta de cardinalidade em `cost-and-cardinality.md`; o que é erro em `errors.md`.

## Sumário
1. Tipos de instrumento
2. Temporality
3. Histogramas e buckets
4. Nomenclatura e unidades
5. Atributos e Views
6. Erros na métrica
7. Métricas mínimas por componente
8. Métricas de negócio
9. Exemplars
10. Push vs pull
11. Projeto com métricas existentes
12. Testar e verificar métricas
13. Anti-patterns

## 1. Tipos de instrumento

| Instrumento OTel | Use para | Exemplo | Prometheus | StatsD | Datadog |
|---|---|---|---|---|---|
| **Counter** | algo que só cresce | pedidos criados, bytes enviados | counter | count | count |
| **UpDownCounter** | algo que sobe e desce, que você incrementa/decrementa | requisições em andamento, itens na fila local | gauge | gauge | gauge |
| **Histogram** | distribuição de valores medidos | latência, tamanho de payload | histogram | timing/histogram | distribution |
| **Gauge** | valor instantâneo que você define | temperatura, versão de config | gauge | gauge | gauge |
| **Observable Counter / UpDownCounter / Gauge** | valor lido por callback no momento da coleta | uso de memória, tamanho de pool, horário do último sucesso | idem | — | idem |

Regras de escolha:
- Se você **mede** algo por evento (duração, tamanho) → Histogram.
- Se você **conta** eventos → Counter. Taxa é calculada na consulta (`rate`), nunca na aplicação.
- Se o valor **já existe em algum lugar** (pool, fila, runtime) → instrumento Observable com callback; não atualize um gauge num loop.
- Um único Histogram de duração com `error.type` já dá taxa, erros e latência (RED). Não crie counter de requisições e counter de erros separados além dele.

```
# pseudocódigo neutro
duration = meter.create_histogram("checkout.payment.duration", unit="s",
                                  description="Tempo para autorizar o pagamento")
orders   = meter.create_counter("checkout.orders.created", unit="{order}")
meter.create_observable_gauge("checkout.pool.connections.used", unit="{connection}",
                              callback=lambda: pool.in_use())
```

## 2. Temporality

- **Cumulativa** — cada exportação traz o total desde o início do processo. É o que Prometheus espera.
- **Delta** — cada exportação traz só o que mudou desde a anterior. Datadog e New Relic preferem.

Configure no exporter (em geral `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=cumulative|delta|lowmemory`). Errar não gera erro nenhum: os gráficos simplesmente mostram valores errados (degraus, zeros, taxas absurdas). Confira em `backends/<fornecedor>.md` o que o backend espera.

## 3. Histogramas e buckets

**Por que histograma:** média esconde a cauda. Um serviço com média de 80 ms pode ter p99 de 4 s — e o p99 é o que 1 em cada 100 usuários sente. Percentis precisam da distribuição.

**Nunca tire média de percentis** entre instâncias ou janelas: o p99 de dois pods não é a média dos p99s. Agregue os buckets e calcule o percentil depois.

**Evite Summary** (percentis calculados na aplicação): não agregam entre instâncias e não permitem escolher outro percentil depois.

**A armadilha dos buckets:** os buckets padrão do SDK OTel são
`[0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000, 2500, 5000, 7500, 10000]` — pensados para **milissegundos**. Com unidade `s` (o padrão da semconv), uma requisição de 300 ms (0,3) cai no primeiro bucket útil e todo percentil vira "≤ 5 s". Para durações em segundos, use os buckets recomendados pela semconv:

```
[0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]
```

Defina via advice do instrumento (quando o SDK suportar) ou via View. Para jobs longos, estenda a cauda (`30, 60, 120, 300, 600…`). Coloque uma fronteira exatamente no limite do SLO de latência (ver `slo.md`).

**Explícitos vs exponenciais:** histogramas exponenciais (OTel) / nativos (Prometheus) ajustam a resolução sozinhos e dispensam escolher buckets, com erro relativo pequeno. Use quando o backend suportar (Prometheus recente, Mimir, Datadog, New Relic, Honeycomb, Grafana Cloud); senão, buckets explícitos bem escolhidos. Cada bucket explícito é uma série — veja o custo em `cost-and-cardinality.md`.

## 4. Nomenclatura e unidades

- Siga a semconv quando existir uma métrica padrão (`http.server.request.duration`, `db.client.operation.duration`, `messaging.process.duration`…).
- Minúsculas, separadas por ponto, no formato `namespace.substantivo[.qualificador]`.
- **Unidade UCUM no metadado**, não no nome: `s`, `ms`, `By`, `{request}`, `{order}`, `1` (razão).
- Métricas próprias usam o **domínio** como namespace (`checkout.orders.created`), não o nome do serviço — o serviço já está em `service.name`.
- Para Prometheus, o exporter converte: `.` → `_`, acrescenta o sufixo da unidade e `_total` em counters. **Não faça à mão**, senão vira `checkout_orders_created_total_total`.

| Ruim | Bom | Por quê |
|---|---|---|
| `requestLatencyMs` | `http.server.request.duration` (unit `s`) | semconv; unidade no metadado |
| `checkout_service_orders` | `checkout.orders.created` | namespace de domínio; serviço é resource |
| `orders_total` (com SDK OTel) | `checkout.orders.created` | `_total` é acrescentado pelo exporter |
| `payment.duration.seconds` | `checkout.payment.duration` (unit `s`) | unidade fora do nome |
| `errors` | `http.server.request.duration` com `error.type` | erro é atributo da métrica de duração |
| `db_query_time` | `db.client.operation.duration` | semconv |
| `queue.size` (para atraso) | `messaging.oldest_message.age` (unit `s`)* | idade mostra atraso; tamanho não |
| `cache_hit_ratio` (calculado na app) | `cache.requests` com `cache.result=hit\|miss` | razão calcula-se na consulta |
| `memory` | `process.memory.usage` (unit `By`) | semconv de runtime |
| `active_users_by_id` | — (não é métrica) | alta cardinalidade; use span/log |

\* nome próprio quando não houver semconv; mantenha o padrão do domínio.

## 5. Atributos e Views

Quais atributos usar, nomes e cardinalidade: `attributes.md`. Aqui, só a ferramenta **View**: configurada no SDK, permite, sem mexer no código instrumentado,
- remover atributos de uma métrica (ex.: tirar `url.path` que uma biblioteca adicionou);
- trocar buckets de um histograma;
- renomear ou descartar uma métrica inteira.

Use Views para corrigir instrumentação de terceiros. Código por linguagem em `languages/`.

## 6. Erros na métrica

Registre erros como o atributo `error.type` na **própria** métrica de duração (ou de contagem), presente só quando houve erro. Vantagens: taxa de erro = séries com `error.type` ÷ total, na mesma métrica, com os mesmos atributos — sem risco de dois counters divergirem. O que conta como erro e quais valores usar: `errors.md`.

## 7. Métricas mínimas por componente

Use os nomes da semconv. A auto-instrumentação costuma entregar as marcadas com ✓ (confira em `languages/`).

| Componente | Métrica | Auto? |
|---|---|---|
| Servidor HTTP | `http.server.request.duration` | ✓ |
| Cliente HTTP | `http.client.request.duration` | ✓ |
| Servidor/cliente gRPC | `rpc.server.duration` / `rpc.client.duration` | ✓ (nomes em revisão na semconv; confira a versão) |
| Cliente de banco | `db.client.operation.duration`, `db.client.connection.count` | ✓ na maioria dos drivers |
| Mensageria | `messaging.client.operation.duration`, `messaging.process.duration`, `messaging.client.sent.messages`, `messaging.client.consumed.messages` | parcial |
| Runtime | memória, GC, threads/goroutines, event loop lag (nomes por linguagem) | ✓ com instrumentação de runtime |
| Processo/host | CPU, memória, descritores | via Collector (`hostmetrics`) |
| LLM | `gen_ai.client.operation.duration`, `gen_ai.client.token.usage` | parcial (ver `llm.md`) |

O inventário de quais pontos o serviço tem está em `coverage.md`.

## 8. Métricas de negócio

São as que respondem "o produto está funcionando?" mesmo quando a técnica diz que sim. Escolha pelas jornadas críticas e por decisões que alguém toma com elas.

- **E-commerce:** `checkout.orders.created`, `checkout.payments.declined` (com `checkout.decline.reason` limitado), `checkout.cart.value` (histograma, unidade de moeda).
- **SaaS:** `auth.logins` (com `auth.result`), `billing.subscriptions.started`, `app.exports.completed`.
- **LLM:** tokens, custo, latência por modelo (ver `llm.md`).

Erros de negócio (pagamento recusado, validação) vivem aqui, não em `error.type` — não consomem error budget (ver `errors.md`).

## 9. Exemplars

Um exemplar é um ponto da métrica que carrega o `trace_id` de uma medição real. No dashboard, clicar num pico de latência leva ao trace daquela requisição. Ative quando o backend suportar (Prometheus/Grafana/Mimir/Tempo, Datadog, Honeycomb…). No SDK OTel, exemplars são coletados por padrão quando há span ativo e o sampler o amostrou (`OTEL_METRICS_EXEMPLAR_FILTER=trace_based`). Para Prometheus, o scrape precisa usar o formato OpenMetrics.

## 10. Push vs pull

- **Pull (scrape Prometheus)** — a aplicação expõe `/metrics`; o servidor coleta. Simples, descobre alvos via k8s.
- **Push (OTLP)** — a aplicação envia ao Collector/backend. Padrão com SDK OTel.
- **Jobs de vida curta** (cron, batch, serverless) morrem antes do próximo scrape: use OTLP push com `forceFlush`/`shutdown` ao final. Pushgateway só com ressalvas: guarda o último valor para sempre (dados velhos parecem atuais) e vira ponto único de falha.

## 11. Projeto com métricas existentes

- Mantenha o padrão existente (ex.: `http_requests_total` do cliente Prometheus). Consistência dentro do projeto vale mais que a semconv.
- Nunca renomeie sem **plano de migração**: emita as duas por um período, migre dashboards e alertas, remova a antiga.
- Métricas novas seguem a semconv só se o projeto já usa o SDK OTel; senão, siga a convenção do cliente em uso.

## 12. Testar e verificar métricas

"Criei a métrica — como sei que está saindo certo?" Siga os seis passos em ordem; cada um pega um tipo de falha que o anterior não vê. Os comandos de cada stack estão em `languages/<linguagem>.md`, seção "Verificar localmente".

| # | Pergunta | Como verificar | Falha típica |
|---|---|---|---|
| 1 | **Existe?** | exporter de console, endpoint `/metrics` (ou `/actuator/prometheus`), ou a stack local | instrumento criado mas SDK/registry não configurado; métrica criada só dentro do handler (aparece só depois da 1ª chamada) |
| 2 | **Nome, tipo e unidade certos?** | linha `# TYPE` e o nome final exportado (`checkout_orders_created_total`, `..._seconds_bucket`) | `_total_total` (`MET-05`); counter virou gauge; unidade em ms (`MET-09`) |
| 3 | **Distribuição completa?** | histograma com séries `_bucket{le=…}` e uma fronteira no limite do SLO | só `_count`/`_sum`/`_max` (`MET-10`); buckets em ms com unidade `s` (`MET-02`) |
| 4 | **Tags e valores esperados?** | rótulos de cada série; valores dentro da lista do catálogo (`attributes.yaml`) | ID, path ou e-mail em label (`MET-01`, `ATR-01`); chaves diferentes no mesmo nome (`MET-11`) |
| 5 | **O valor anda ao exercitar?** | chame o endpoint/job e veja o valor mudar (counter sobe 1, histograma ganha 1 em `_count`) | incremento no caminho errado (só no sucesso, nunca no erro); `error.type` ausente quando falha |
| 6 | **Chega no backend, dentro do orçamento?** | `up{job=…}` e `rate(<métrica>[5m])` no Prometheus/Grafana; contagem de séries | alvo fora do scrape; temporality errada (`MET-07`); séries acima do orçamento (`cost-and-cardinality.md`) |

Automatize o que der:
- **Teste unitário** com leitor/registry em memória: execute a operação, colete e verifique nome, unidade, atributos e valor — inclusive no caminho de erro (código em `languages/`).
- **`scripts/lint_metrics.py`** sobre as definições (`observability/metrics.yaml`) e `--scan src/` sobre o código: pega nome fora da convenção, unidade, buckets incoerentes, Timer sem histograma, labels de alta cardinalidade, tags inconsistentes e estouro de orçamento.
- Na resposta, mostre a saída real dos passos que rodou (a linha da métrica no `/metrics`, a query) e diga quais **não** rodou.

## 13. Anti-patterns

Detalhe em `anti-patterns.md`: `MET-01` (alta cardinalidade), `MET-02` (buckets em ms com unidade `s`), `MET-03` (latência média), `MET-04` (Summary), `MET-05` (`_total`/unidade à mão com SDK OTel), `MET-06` (renomear sem migração), `MET-07` (temporality errada), `MET-08` (counter Prometheus sem `_total`), `MET-09` (unidade fora da base com cliente Prometheus), `MET-10` (Timer do Micrometer sem histograma), `MET-11` (mesma métrica com tags diferentes), `CST-02` (histograma com buckets demais).
