# Tracing

Leia nos modos `instrument`, `audit` e `debug`. Objetivo: traces completos e baratos — spans úteis, contexto que não se perde no caminho e amostragem que guarda o que importa.

## Sumário
1. Modelo básico
2. Nomes de span
3. Granularidade
4. Atributos no span
5. Propagação de contexto
6. Fronteira de confiança
7. Amostragem
8. Operações longas ou contínuas
9. LLM e agentes
10. Exceções
11. Checklist de trace quebrado
12. Custo de desempenho
13. Testar
14. Anti-patterns

## 1. Modelo básico

- **Trace** — a operação inteira, identificada por `trace_id`.
- **Span** — uma unidade de trabalho com início, fim, atributos, eventos e status. Spans formam uma árvore pai/filho.
- **Link** — liga um span a outro de **outro** trace (ou a vários): usado em fan-in (um lote processando mensagens de vários traces) e quando você quer começar um trace novo sem perder a origem.
- **Span event** — algo pontual dentro do span (exceção, retry, cache miss) sem criar um span.
- **Tipos (`SpanKind`):** `SERVER` (recebe requisição síncrona), `CLIENT` (faz chamada síncrona), `PRODUCER` (publica mensagem), `CONSUMER` (recebe/processa mensagem), `INTERNAL` (trabalho interno).
- **Status:** `Unset` (padrão), `Error` (falhou, conforme `errors.md`), `Ok` (raramente necessário — evite marcar à mão, porque sobrescreve decisões de instrumentações abaixo).

## 2. Nomes de span

Nome = **o que** foi feito, com baixa cardinalidade; os detalhes vão em atributos. Backends agrupam e calculam métricas por nome.

| Ruim | Bom |
|---|---|
| `GET /users/42` | `GET /users/{id}` |
| `process order 123` | `order.process` (+ atributo `order.id=123`) |
| `SELECT * FROM orders WHERE id = 7` | `SELECT orders` |
| `call https://api.stripe.com/v1/charges/ch_1` | `POST /v1/charges/{id}` ou `POST` |
| `handleRequest` | `checkout.payment.authorize` |
| `send to queue orders-tenant-9` | `send orders-{tenant}` |

## 3. Granularidade

**Merece span:**
- pontos de entrada e saída (a auto-instrumentação cobre a maioria);
- operações de negócio relevantes ("autorizar pagamento", "calcular frete");
- etapas internas caras ou que podem falhar sozinhas (renderizar PDF, chamar o modelo de ML).

**Não merece:**
- cada função ou método;
- cada iteração de um loop — use **span events** para marcos ou **atributos agregados** (`items.count=500`, `items.failed=3`).

Limite prático: algumas dezenas de spans por requisição comum; centenas indicam granularidade fina demais (custo, ruído na visualização). Spans por iteração de loop explodem o trace.

## 4. Atributos no span

Aqui alta cardinalidade é bem-vinda: é o que permite responder "quais clientes foram afetados?".

- Identificadores: `user.id`, `tenant.id`, `order.id`, `session.id`.
- Contexto de negócio: `tenant.tier`, `checkout.payment.method`, `checkout.cart.items_count`.
- Versão e flags: `service.version` (resource), `feature_flag.key` + `feature_flag.result.variant` (ou o formato de feature flags da semconv usado pela versão).
- Os atributos de protocolo de `coverage.md`.

Regras gerais de nomes e cardinalidade: `attributes.md`. Nunca segredos ou PII desnecessária.

## 5. Propagação de contexto

É onde os traces mais quebram. O contexto precisa ser **extraído** em toda entrada e **injetado** em toda saída.

**Formato:** W3C Trace Context (`traceparent`, `tracestate`) + W3C Baggage (`baggage`). Configure `OTEL_PROPAGATORS=tracecontext,baggage`. Com sistemas legados, use propagator composto (`tracecontext,baggage,b3multi` ou `xray`, `datadog`) — extrai qualquer um e injeta todos.

**Onde:**
- **HTTP:** headers. Auto-instrumentação de cliente e servidor faz isso.
- **gRPC:** metadata.
- **Mensageria:** headers/atributos da mensagem. Na publicação, injete no header; no consumo, extraia.
  - Mensagem processada individualmente: o span `CONSUMER`/`process` pode ser **filho** do producer, ou ligado por **link** (a semconv de mensageria recomenda link para "process" e criação de trace próprio quando o consumo é desacoplado no tempo).
  - **Recebimento em lote:** um span do lote com **um link para cada mensagem**.
  - Broker sem headers: coloque o contexto num envelope dentro do payload (`{"_trace": {"traceparent": "…"}, "data": …}`).
  - Detalhes por broker: `async-and-batch.md`.
- **Dentro do processo:** threads, pools, executors, coroutines, callbacks, timers. O contexto costuma ser thread/task-local e **não** atravessa sozinho para uma thread nova. Cada linguagem tem um jeito (wrap do executor, `context.Context`, `contextvars.copy_context`, AsyncLocalStorage) — ver `languages/`.
- **Cron e jobs:** cada execução começa um **trace novo** (não há pai). Se o job foi disparado por algo rastreado, use link.

## 6. Fronteira de confiança

Endpoints expostos à internet pública **começam um trace novo** e criam um **link** para o `traceparent` recebido. Só a rede interna é confiável para continuar o trace.

Por quê: um cliente externo que manda `traceparent` com a flag de amostragem ligada pode forçar 100% de amostragem (custo), injetar IDs que colidem com os seus, ou poluir traces. Muitos SDKs/proxies têm opção para isso; no edge (API gateway, ingress) é o lugar natural.

Na direção contrária: **nunca envie `traceparent`/`baggage` para terceiros** (APIs externas, CDNs). Configure a instrumentação do cliente HTTP para propagar só para domínios internos, ou remova os headers no egress.

## 7. Amostragem

| Tipo | Onde decide | Prós | Contras |
|---|---|---|---|
| **Head** (`parentbased_traceidratio`) | no início do trace, no SDK | barato, simples | decide antes de saber se vai dar erro |
| **Tail** (`tail_sampling` no Collector) | depois do trace completo, num gateway | guarda todos os erros e lentos | precisa de gateway com estado e `loadbalancing` (`collector.md`) |

- **Parent-based** mantém a decisão consistente: cada serviço segue a decisão de quem chamou, então o trace não fica pela metade.
- **Armadilha:** métricas derivadas de spans (`spanmetrics`) precisam ser calculadas **antes** da amostragem — senão a taxa de requisições sai 10× menor.
- Logs amostrados de forma coerente com os traces (mesma decisão), para que um trace guardado tenha seus logs.

**Padrão para projeto novo:**
- dev e staging: 100%;
- produção **com Collector**: 100% na origem + tail sampling no gateway — **todos os erros**, **todas as requisições acima de um limite de latência** (ex.: o limite do SLO), **10% do resto**;
- produção **sem Collector**: `parentbased_traceidratio` com 10% na origem, avisando o usuário que alguns erros vão se perder.

```
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_TRACES_SAMPLER_ARG=0.1
```

## 8. Operações longas ou contínuas

- **Jobs de horas:** um span de horas é difícil de visualizar e pode se perder se o processo morrer antes de terminar. Divida em spans menores por etapa/lote, cada um com link para o span "job" ou para a execução.
- **Streaming e WebSocket:** um span **por mensagem/comando**, não um span por conexão que dura horas. A conexão vira atributo (`connection.id`) ou um span curto de abertura/fechamento.
- **Batch:** span do lote com links para as origens; contadores de itens como atributos.

## 9. LLM e agentes

- Span por chamada de modelo (`CLIENT`, atributos `gen_ai.*`), por tool call e por etapa do agente.
- Tokens e custo como atributos do span da chamada.
- Prompt e resposta só com opt-in e redação.
- Detalhe em `llm.md`.

## 10. Exceções

`record_exception` + status `Error` com descrição curta, conforme `errors.md`. Não marque `Error` em 4xx de servidor.

## 11. Checklist de trace quebrado

Quando o trace aparece cortado, com spans órfãos ou serviços faltando:

1. **Propagators diferentes** entre serviços (um usa B3, outro W3C) → padronize ou use propagator composto.
2. **Proxy, gateway ou service mesh removendo headers** → libere `traceparent`, `tracestate`, `baggage`.
3. **Contexto perdido em código assíncrono** (thread nova, callback, executor sem wrap) → `languages/<x>.md`.
4. **Fila sem propagação** (headers não injetados/extraídos) → `async-and-batch.md`.
5. **Decisão de amostragem diferente** entre serviços (sampler não parent-based em algum) → parent-based em todos.
6. **Serviço sem instrumentação ou com `service.name` errado** → spans existem mas aparecem como outro serviço.
7. **Exporter falhando** silenciosamente → métricas do SDK/Collector de spans descartados.
8. **Relógios fora de sincronia** → spans filhos aparecem antes do pai; verifique NTP.
9. **Spans não finalizados** (sem `end()` em caminho de erro) → nunca exportados.

## 12. Custo de desempenho

- **`BatchSpanProcessor` em produção**, nunca o processor síncrono (exporta na thread da requisição).
- Limites por span (atributos, eventos, links, tamanho de valor): mantenha os padrões do SDK ou ajuste por `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT`, `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT`.
- Tamanho da fila de exportação (`OTEL_BSP_MAX_QUEUE_SIZE`): se encher, spans são descartados — monitore.
- Atributos caros de calcular: só se o span estiver sendo gravado (`span.is_recording()`).

## 13. Testar

- Exporter de spans **em memória** nos testes: execute a operação e verifique nome, tipo, atributos, status e relação pai/filho (incluindo através de filas e threads).
- Verificação local: Tempo/Jaeger via `templates/docker-compose.observability.yaml`; abra o trace e confira que atravessa todos os serviços.

## 14. Anti-patterns

Detalhe em `anti-patterns.md`: `TRC-01` (nome de span com alta cardinalidade), `TRC-02` (propagação quebrada), `TRC-03` (processor síncrono em produção), `TRC-04` (100% sem amostragem), `TRC-05` (`spanmetrics` depois da amostragem), `TRC-06` (confiar no `traceparent` da internet), `TRC-07` (mandar `traceparent` para terceiros), `ASY-04` (consumer sem ligação com o producer).
