# Assíncrono e batch: filas, workers, cron, pipelines, ML

Leia nos modos `plan`, `instrument`, `slo`, `alerts` e `audit` quando a `coverage.md` encontrar pontos assíncronos. Aqui a falha costuma ser silenciosa: "o job simplesmente não rodou" não gera erro nenhum. LLM e agentes: `llm.md`.

## Sumário
1. O que muda
2. Filas e streams
3. Propagação pela mensagem
4. Latência de ponta a ponta
5. Retries, DLQ e idempotência
6. Cron e jobs agendados
7. Batch e pipelines de dados
8. Orquestradores
9. ML
10. Serverless e funções curtas
11. Na matriz de cobertura
12. Anti-patterns

## 1. O que muda

- **Latência = espera na fila + processamento.** O processamento pode estar rápido enquanto as mensagens esperam horas.
- **A falha aparece com atraso** — o usuário descobre quando o e-mail não chega.
- **"Não aconteceu" não gera erro.** Precisa de alerta de ausência.
- Não há resposta síncrona para medir: o sucesso precisa ser registrado explicitamente.

## 2. Filas e streams

Vale para Kafka, RabbitMQ, SQS, Pub/Sub, NATS, Redis Streams e similares.

| Lado | Métricas | Nomes (semconv quando houver) |
|---|---|---|
| Producer | taxa de publicação, erros, duração do envio | `messaging.client.sent.messages`, `messaging.client.operation.duration` |
| Consumer | duração do processamento, erros, vazão | `messaging.process.duration`, `messaging.client.consumed.messages` |
| Consumer | reentregas, rebalanceamentos (Kafka) | atributos/counters próprios |
| Fila | **idade da mensagem mais antiga** (atraso em tempo) | nome do domínio (ex.: `orders.queue.oldest_message.age`, unit `s`) ou métrica do broker |
| Fila | tamanho (mensagens/offset lag) | complemento, não principal |
| DLQ | tamanho e **taxa de entrada** | métrica do broker ou counter |

**Atraso pela idade da mensagem mais antiga, não pelo número de mensagens.** 10 mil mensagens podem ser 2 segundos de atraso num consumer rápido ou 3 horas num lento. A idade está em tempo, que é o que o usuário sente e o que o SLO usa. Muitos brokers expõem isso (SQS `ApproximateAgeOfOldestMessage`; Kafka via lag em tempo com exporters de lag); senão, calcule no consumer pela diferença entre agora e o timestamp da mensagem.

## 3. Propagação pela mensagem

- **Publicação:** injete o contexto (`traceparent`, `tracestate`, `baggage`) nos **headers/atributos da mensagem**.
- **Consumo:** extraia dos headers e crie o span `CONSUMER`/`process`:
  - mensagem individual: filho do contexto extraído **ou** trace próprio com **link** para o producer. A semconv de mensageria favorece link quando produção e consumo são desacoplados no tempo; muitas instrumentações usam filho. Escolha um e seja consistente no projeto.
  - **lote:** um span do lote com **um link por mensagem** (um span não pode ter vários pais).
- **Broker sem headers** (ou mensagem que passa por sistemas que descartam headers): coloque o contexto num envelope no payload — `{"_trace": {"traceparent": "…"}, "data": {…}}`.
- **Bibliotecas que descartam headers** em retry/reenvio, ou wrappers internos que reconstroem a mensagem: teste a propagação ponta a ponta (span exporter em memória ou stack local).

```
# pseudocódigo
# producer
with tracer.start_span("send orders", kind=PRODUCER) as span:
    headers = {}
    propagator.inject(headers)                 # traceparent → headers
    broker.publish("orders", body, headers=headers)

# consumer
ctx = propagator.extract(message.headers)
with tracer.start_span("process orders", kind=CONSUMER,
                       links=[Link(span_context_from(ctx))]) as span:
    handle(message)
```

## 4. Latência de ponta a ponta

Tempo entre **publicação** e **fim do processamento**, medido no consumer a partir do timestamp da mensagem (do broker ou gravado pelo producer), registrado em **histograma**. É o **principal SLI de sistemas assíncronos**, junto com a idade da mensagem mais antiga.

Cuidado com relógios: producer e consumer em máquinas diferentes; diferenças de segundos importam para SLIs de segundos. Prefira o timestamp do broker quando existir.

## 5. Retries, DLQ e idempotência

- **Número da tentativa** como atributo do span (`messaging.delivery.attempt` ou equivalente do domínio) e métrica de reentregas.
- **Mensagens envenenadas** (falham sempre): detecte por número de tentativas e mande para DLQ em vez de reprocessar para sempre.
- **DLQ com alerta** (`alerting.md`): taxa de entrada > 0 → ticket; volume alto → page.
- **Reprocessamento da DLQ** (redrive): instrumentado como qualquer consumo, com atributo indicando reprocessamento.
- **Processamento duplicado:** filas "at least once" entregam duplicado; conte deduplicações (chave de idempotência já vista) para detectar problema no producer ou no ack.

## 6. Cron e jobs agendados

Padrão — **gauge com o horário do último sucesso** + alerta de ausência:

```
# pseudocódigo, ao final de uma execução bem-sucedida
last_success.set(now_unix_seconds(), {"job.name": "nightly-report"})
# alerta: agora − last_success > intervalo × N  (ex.: job diário → 26h)
```

- Funciona porque o alerta dispara pela **ausência** de sucesso — cobre job que não rodou, travou, falhou ou foi removido do agendador.
- **Serviço externo de heartbeat** (Healthchecks.io, Cronitor ou similar) só quando o job não alcança o backend de métricas.
- Por execução: **duração** (histograma) e **resultado** (counter com `outcome=success|failure`).
- **Execuções sobrepostas** (nova começa antes da anterior terminar) e **execuções perdidas**: métrica/atributo + log.
- **Trace novo por execução**, com `job.name` e o agendamento como atributos.
- Para jobs curtos, **flush/shutdown** da telemetria antes de sair (seção 7).

## 7. Batch e pipelines de dados

SLIs típicos:

| SLI | Pergunta | Medida |
|---|---|---|
| **Freshness** | o dado está atualizado? | idade do dado mais recente na tabela/destino |
| **Completude** | processou tudo? | registros processados ÷ registros esperados |
| **Correção** | o dado está certo? | taxa de falha nas checagens de qualidade (nulos, duplicados, faixas) |
| **Duração vs janela** | terminou a tempo? | duração vs janela disponível |

- **Span por etapa** (extrair, transformar, carregar) dentro do trace da execução.
- **Counters** de registros processados e com falha, por etapa e motivo (limitado).
- **Armadilha:** processos curtos (CLI, batch, cron, serverless) **precisam enviar a telemetria antes de sair** — chame `forceFlush()`/`shutdown()` dos providers no fim e no handler de sinal/exceção. Sem isso, o processo termina com spans e métricas no buffer e nada chega. Métricas por push OTLP (não scrape — o processo morre antes do próximo scrape).

## 8. Orquestradores

Airflow, Temporal, Step Functions, Argo Workflows, Dagster, Prefect:

- Use as **métricas nativas** do orquestrador (sucesso/falha por tarefa, duração, fila de tarefas).
- **Span por tarefa**, com o ID da execução como atributo.
- Workflows longos (horas/dias): traces divididos por etapa e ligados por **links**, não um trace gigante (`tracing.md`).
- Alerta de ausência para workflows agendados (seção 6).

## 9. ML

- **Treino:** duração, falhas, uso de recursos (GPU/CPU/memória), custo; versão dos dados e do código como atributos do trace/execução.
- **Serving:** trate como um serviço comum (RED, SLO de latência), com **versão do modelo** como atributo limitado.
- **Drift** como métrica: distribuição das predições (histograma), estatísticas das features de entrada (média, nulos, valores fora da faixa) comparadas com o treino.
- **Qualidade com rótulo atrasado:** a métrica de acerto só existe quando o resultado real chega (dias depois) — calcule em job separado e acompanhe por versão do modelo.
- Ferramentas de MLOps (MLflow, W&B, feature stores) estão fora do escopo.

## 10. Serverless e funções curtas

- **Flush ao final** de cada invocação (ou extensão/layer do fornecedor que faz isso).
- **Cold start** como atributo do span (`faas.coldstart`) e métrica.
- **Concorrência e throttling** pelas métricas da plataforma.
- Trace propagado pelo evento de origem (fila, HTTP) como nas seções 3 e 4.

## 11. Na matriz de cobertura

- **Inbound:** consumer de fila, cron/agendador, gatilho de workflow.
- **Outbound:** producer de fila.

Cada um precisa das colunas de `coverage.md`: métrica, span, propagação, log correlacionado, erro classificado, SLO, alerta (incluindo o de ausência).

## 12. Anti-patterns

Detalhe em `anti-patterns.md`: `ASY-01` (só tamanho da fila, sem idade), `ASY-02` (processo curto sem flush), `ASY-03` (DLQ sem alerta), `ASY-04` (consumer sem ligação com o producer), `ALR-06` (job que não rodou sem alerta de ausência), `LOG-05` (batch acompanhado só por logs de sucesso).
