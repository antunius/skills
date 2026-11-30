# OpenTelemetry Collector

Leia nos modos `instrument`, `plan` e `audit`, e ao gerar `otel-collector.yaml`/`otel-collector-gateway.yaml`. O Collector é o ponto central entre aplicações e backends: enriquece, protege, filtra, amostra e roteia.

## Sumário
1. Por que usar (e quando não)
2. Topologias
3. Distribuição e versão
4. Anatomia da configuração
5. Processors obrigatórios e ordem
6. Receivers comuns
7. Proteção de dados
8. Controle de custo
9. Exporters e durabilidade
10. Monitorar o próprio Collector
11. Segurança
12. Escala e recursos
13. Validar e testar
14. Anti-patterns

## 1. Por que usar (e quando não)

- **Separa aplicação de backend:** trocar ou somar fornecedor muda o Collector, não o código.
- **Concentra** retries, filas, redação, enriquecimento (k8s, cloud) e controle de custo num lugar só.
- **Envia para vários backends** ao mesmo tempo (migração, times diferentes).
- Permite **tail sampling** e **métricas derivadas de spans**.

**Quando não usar:** projeto pequeno com um backend que aceita OTLP direto; serverless em que o fornecedor oferece extensão/layer (ex.: Lambda layer). Mesmo nesses casos, mantenha o SDK falando OTLP para poder introduzir o Collector depois.

## 2. Topologias

| Topologia | Como | Bom para |
|---|---|---|
| **Agente** | um Collector por host/pod (DaemonSet ou sidecar) | coletar logs de arquivo, métricas do host, enriquecer com k8s, absorver picos perto da app |
| **Gateway** | Collectors centrais atrás de um balanceador | tail sampling, credenciais do backend num só lugar, roteamento, redação central |
| **Agente + gateway** | agentes enviam ao gateway | ambientes maiores |

**Tail sampling exige gateway** com duas camadas: a primeira usa o exporter `loadbalancing` com `routing_key: traceID` para mandar todos os spans de um trace para a **mesma** instância da segunda camada, que roda o `tail_sampling`.

**Padrão em projeto novo:**
- **Kubernetes:** agente em DaemonSet; acrescente gateway quando houver tail sampling.
- **Docker/VM:** um Collector por host.
- **Serverless:** sem Collector, ou a extensão/layer do fornecedor.

## 3. Distribuição e versão

- **core:** componentes básicos; **contrib:** quase tudo (receivers de terceiros, processors como `tail_sampling`, `k8sattributes`); **build próprio com OCB** (OpenTelemetry Collector Builder): só os componentes escolhidos — imagem menor, superfície de ataque menor.
- Comece com **contrib com versão fixada** (nunca `latest`); recomende OCB quando segurança ou tamanho da imagem importarem.
- Cada componente tem nível de estabilidade (development/alpha/beta/stable). Evite alpha em produção; confira no README do componente para a versão usada.

## 4. Anatomia da configuração

```yaml
receivers:    # como os dados entram (otlp, filelog, prometheus, hostmetrics…)
processors:   # o que acontece no meio (memory_limiter, batch, filter, transform…)
connectors:   # ligam pipelines (spanmetrics: traces → métricas)
exporters:    # para onde vão (otlp, otlphttp, prometheusremotewrite, debug…)
extensions:   # serviços auxiliares (health_check, file_storage, autenticação)

service:
  extensions: [health_check, file_storage]
  pipelines:
    traces:  { receivers: [otlp], processors: [...], exporters: [...] }
    metrics: { receivers: [otlp, hostmetrics], processors: [...], exporters: [...] }
    logs:    { receivers: [otlp, filelog], processors: [...], exporters: [...] }
```

Um pipeline por sinal. Componente declarado mas fora de `service.pipelines` não roda. Templates comentados linha a linha: `templates/otel-collector.yaml` (agente) e `templates/otel-collector-gateway.yaml`.

## 5. Processors obrigatórios e ordem

A ordem na lista é a ordem de execução, e importa:

1. **`memory_limiter` primeiro** — recusa dados quando a memória chega no limite, antes de qualquer trabalho. Sem ele, um pico derruba o Collector por OOM e **tudo** se perde.
2. **Enriquecimento** — `resourcedetection` (cloud, host), `k8sattributes` (pod, namespace, deployment). Antes do filtro, para poder filtrar por esses atributos.
3. **Filtro, redação, transformação** — `filter`, `redaction`, `transform`, `attributes`. Antes do batch, para não gastar recursos com o que vai ser descartado.
4. **`batch` por último** antes de exportar — agrupa para eficiência de rede.

```yaml
processors:
  memory_limiter:
    check_interval: 1s
    limit_percentage: 80
    spike_limit_percentage: 20
  resourcedetection:
    detectors: [env, system]          # + eks, gcp, azure… conforme o ambiente
  batch: {}
```

## 6. Receivers comuns

| Receiver | Uso |
|---|---|
| `otlp` | gRPC 4317, HTTP 4318 — dados das aplicações com SDK OTel |
| `filelog` | logs do stdout dos containers (padrão de `logs.md`); com `json_parser` e mapeamento de severidade/timestamp |
| `prometheus` | scrape de endpoints `/metrics` existentes |
| `hostmetrics` | CPU, memória, disco, rede do host |
| `kubeletstats`, `k8s_cluster` | métricas de pods, containers, reinícios, estado do cluster |

## 7. Proteção de dados

Segunda barreira — a primeira é a redação na origem (`logs.md`, `coverage.md`).

```yaml
processors:
  transform/redact_urls:
    error_mode: ignore
    trace_statements:
      - context: span
        statements:
          - replace_pattern(attributes["url.full"], "(?i)(token|access_token|api_key|key|sig|signature|password|secret|code)=[^&]*", "$$1=REDACTED")
          - delete_key(attributes, "http.request.header.authorization")
  redaction:
    allow_all_keys: true
    blocked_values:                      # regex de valores a mascarar
      - "\\b(?:\\d[ -]*?){13,16}\\b"     # cartão
      - "\\b\\d{3}\\.?\\d{3}\\.?\\d{3}-?\\d{2}\\b"   # CPF
```

`$` precisa ser escrito `$$` na config do Collector. OTTL (a linguagem de `transform`/`filter`) permite apagar, renomear, fazer hash (`SHA256`) e truncar campos.

## 8. Controle de custo

```yaml
processors:
  filter/healthchecks:
    error_mode: ignore
    traces:
      span:
        - 'attributes["http.route"] == "/healthz" or attributes["http.route"] == "/readyz"'
  transform/drop_high_cardinality:
    metric_statements:
      - context: datapoint
        statements:
          - delete_key(attributes, "url.path")
          - delete_key(attributes, "user.id")

connectors:
  spanmetrics:                     # RED a partir de spans — ANTES da amostragem
    histogram:
      explicit:
        buckets: [5ms, 10ms, 25ms, 50ms, 75ms, 100ms, 250ms, 500ms, 750ms, 1s, 2.5s, 5s, 7.5s, 10s]
    dimensions:
      - name: http.route
      - name: http.request.method
      - name: error.type
```

**Tail sampling** (no gateway), com os padrões de `tracing.md`:

```yaml
processors:
  tail_sampling:
    decision_wait: 10s
    policies:
      - name: errors
        type: status_code
        status_code: { status_codes: [ERROR] }
      - name: slow
        type: latency
        latency: { threshold_ms: 800 }     # alinhe ao limite do SLO
      - name: rest
        type: probabilistic
        probabilistic: { sampling_percentage: 10 }
```

`spanmetrics` precisa receber os spans **antes** do `tail_sampling` (pipeline de traces exportando para o connector antes do pipeline amostrado), senão as taxas saem erradas.

## 9. Exporters e durabilidade

| Exporter | Uso |
|---|---|
| `otlp` / `otlphttp` | backends e gateways que aceitam OTLP |
| `prometheusremotewrite` | Prometheus/Mimir/Cortex/Thanos |
| `loadbalancing` | primeira camada do tail sampling |
| `debug` | desenvolvimento: imprime no log do Collector |

Durabilidade:

```yaml
extensions:
  file_storage:
    directory: /var/lib/otelcol/queue

exporters:
  otlp/backend:
    endpoint: ${env:OTLP_BACKEND_ENDPOINT}
    sending_queue:
      enabled: true
      storage: file_storage          # fila persistente: sobrevive a restart
    retry_on_failure:
      enabled: true
```

Sem fila persistente, um restart do Collector durante uma falha do backend perde o que estava em memória.

## 10. Monitorar o próprio Collector

O Collector expõe métricas próprias (por padrão em `:8888`, formato Prometheus; nomes com prefixo `otelcol_`, que variam entre versões):

- dados aceitos e **recusados** por receiver (recusa = `memory_limiter` atuando);
- **falhas de envio** por exporter;
- **tamanho e capacidade da fila** de envio;
- dados descartados por processors.

Extensão `health_check` para liveness/readiness. **Alerte quando o Collector estiver descartando dados** ou com a fila perto da capacidade (ticket; page se for o caminho único dos dados de SLO).

## 11. Segurança

- **TLS** entre agente e gateway e até o backend.
- **Autenticação** nos receivers expostos (`bearertokenauth`, mTLS, `oidc`).
- **Nunca exponha 4317/4318 à internet.** Para RUM, use endpoint próprio com CORS, limite de taxa e chave só de escrita (`frontend-mobile.md`).
- Em dev, escute em `localhost`/`127.0.0.1`, não `0.0.0.0` — versões recentes já usam `localhost` por padrão; confira.
- Credenciais do backend por variável de ambiente (`${env:VAR}`), nunca no YAML versionado.

## 12. Escala e recursos

- Dimensione a memória do container e ajuste `memory_limiter` em percentual dela (ex.: limite 80%, spike 20%); com Go, defina também `GOMEMLIMIT` um pouco abaixo do limite.
- Agentes escalam com os hosts; **gateway escala na horizontal** atrás de balanceador. Com tail sampling, use o `loadbalancing` com resolver de DNS/k8s para que o roteamento por `traceID` acompanhe o escalonamento.
- Observe CPU e fila do gateway; fila crescendo = backend lento ou gateway subdimensionado.

## 13. Validar e testar

- `otelcol-contrib validate --config=…` antes de aplicar.
- Exporter `debug` (com `verbosity: detailed`) para ver o que está passando.
- Stack local com `templates/docker-compose.observability.yaml`.
- Config versionada em `observability/collector/`.

## 14. Anti-patterns

Detalhe em `anti-patterns.md`: `COL-01` (sem `memory_limiter` ou fora da ordem), `COL-02` (portas 4317/4318 expostas), `COL-03` (sem fila persistente), `COL-04` (componente alpha em produção), `COL-05` (tail sampling sem `loadbalancing`), `TRC-05` (`spanmetrics` depois da amostragem).

Agentes de fornecedor (Datadog Agent etc.) e **Grafana Alloy** (alternativa compatível com OTel quando o projeto usa a stack Grafana): `backends/`. OpenTelemetry Operator (k8s): gerencia Collectors e injeta auto-instrumentação via CRDs — útil em clusters grandes; consulte a documentação oficial.
