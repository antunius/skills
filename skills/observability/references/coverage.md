# Cobertura: pontos de entrada e saída

Primeiro artefato dos modos `plan` e `audit`. Garante que todo ponto por onde o trabalho entra (inbound) ou sai (outbound) do serviço está coberto, e mostra as lacunas numa matriz salva em `observability/coverage.md` (template `templates/coverage.md`).

## Sumário
1. Inventário inbound
2. Inventário outbound
3. Mínimo obrigatório por ponto
4. Atributos por protocolo e por sinal
5. Matriz de cobertura
6. Como achar os pontos no código
7. Auto-instrumentação vs manual
8. Dependências críticas vs não críticas

## 1. Inventário inbound

Tudo que **inicia** trabalho no serviço:

- servidor HTTP (REST, GraphQL, webhooks recebidos);
- servidor gRPC;
- WebSocket / SSE (conexão e mensagens);
- consumer de fila ou stream (Kafka, RabbitMQ, SQS, Pub/Sub, NATS, Redis Streams);
- cron, scheduler, jobs agendados;
- CLI e jobs batch disparados manualmente ou por orquestrador.

## 2. Inventário outbound

Tudo que o serviço **chama**:

- cliente HTTP/gRPC para serviços internos;
- banco de dados (SQL, NoSQL) e cache (Redis, Memcached);
- producer de fila ou stream;
- storage de objetos (S3, GCS, Blob);
- APIs de terceiros (pagamento, e-mail, SMS, mapas, antifraude);
- provedores de LLM;
- serviços de autenticação/identidade, DNS, feature flags.

## 3. Mínimo obrigatório por ponto

Para cada linha do inventário:

1. **Métrica de duração (histograma) com `error.type`** — sozinha dá taxa, erros e duração (RED).
2. **Span do tipo correto** — `SERVER` ou `CONSUMER` na entrada; `CLIENT` ou `PRODUCER` na saída.
3. **Contexto propagado** — extraído na entrada, injetado na saída (HTTP headers, metadata gRPC, headers da mensagem).
4. **Log de erro correlacionado** — com `trace_id`, uma vez, na borda (`errors.md`).
5. **Classificação de erro definida** — o que é erro neste ponto, por protocolo e lado (`errors.md`).

## 4. Atributos por protocolo e por sinal

Nomes da semconv do OpenTelemetry. ✅ = sim, ❌ = nunca, "redigido" = só depois de remover segredos.

### HTTP — inbound (servidor)

Métrica: `http.server.request.duration` (unit `s`). Nome do span: `{método} {rota}` — ex.: `GET /users/{id}` — nunca a URL.

| Atributo | Métrica | Span | Log (wide event) | Observação |
|---|:-:|:-:|:-:|---|
| `http.request.method` | ✅ | ✅ | ✅ | método fora do padrão vira `_OTHER` |
| `http.route` | ✅ | ✅ | ✅ | template (`/users/{id}`), nunca o path cru |
| `http.response.status_code` | ✅ | ✅ | ✅ | código cru (`404`), sem converter para classe |
| `error.type` | ✅ | ✅ | ✅ | só quando é erro (`errors.md`) |
| `url.scheme`, `network.protocol.version` | ✅ | ✅ | — | |
| `url.path` | ❌ | ✅ | ✅ | alta cardinalidade |
| `url.query` | ❌ | ✅ redigido | ✅ redigido | parâmetros sensíveis viram `REDACTED` |
| `client.address`, `user_agent.original` | ❌ | ✅ | ✅ | IP pode ser dado pessoal |
| `http.request.body.size`, `http.response.body.size` | opcional | ✅ | ✅ | |
| headers | ❌ | opt-in, allowlist | opt-in, allowlist | nunca `Authorization` ou `Cookie` |

### HTTP — outbound (cliente)

Métrica: `http.client.request.duration` (unit `s`). Nome do span: `{método}` ou `{método} {url.template}` quando houver template — ex.: `POST /v1/charges/{id}`.

| Atributo | Métrica | Span | Log | Observação |
|---|:-:|:-:|:-:|---|
| `http.request.method` | ✅ | ✅ | ✅ | |
| `server.address`, `server.port` | ✅ | ✅ | ✅ | identifica a dependência |
| `http.response.status_code` | ✅ | ✅ | ✅ | aqui **4xx também é erro** |
| `error.type` | ✅ | ✅ | ✅ | inclui `timeout` e erros de conexão sem status |
| `url.template` | ✅ se conhecido | ✅ | ✅ | ex.: `/v1/charges/{id}` |
| `url.full` | ❌ | ✅ redigido | ✅ redigido | remova `user:senha@` e tokens da query |
| `http.request.resend_count` | ❌ | ✅ | ✅ | retries (`errors.md`) |

### gRPC

Métricas: `rpc.server.duration` / `rpc.client.duration` (a semconv de RPC está em revisão — confira a versão do SDK). Span: `{rpc.service}/{rpc.method}`.

| Atributo | Métrica | Span | Log |
|---|:-:|:-:|:-:|
| `rpc.system` (`grpc`) | ✅ | ✅ | ✅ |
| `rpc.service`, `rpc.method` | ✅ | ✅ | ✅ |
| `rpc.grpc.status_code` | ✅ | ✅ | ✅ |
| `error.type` | ✅ | ✅ | ✅ |
| `server.address` (cliente) | ✅ | ✅ | ✅ |
| mensagens/payload | ❌ | opt-in | ❌ |

### Banco de dados (cliente)

Métrica: `db.client.operation.duration`. Span: `{db.operation.name} {db.collection.name}` — ex.: `SELECT orders`.

| Atributo | Métrica | Span | Log | Observação |
|---|:-:|:-:|:-:|---|
| `db.system.name` | ✅ | ✅ | ✅ | `postgresql`, `redis`… |
| `db.namespace` | ✅ | ✅ | ✅ | nome do banco |
| `db.operation.name` | ✅ | ✅ | ✅ | `SELECT`, `GET` |
| `db.collection.name` | ✅ | ✅ | ✅ | tabela/coleção |
| `server.address` | ✅ | ✅ | ✅ | |
| `error.type` | ✅ | ✅ | ✅ | |
| `db.query.text` | ❌ | ✅ **parametrizada, sem valores** | ❌ | nunca com literais (PII) |
| `db.response.returned_rows` | ❌ | ✅ | ✅ | |

### Mensageria

Métricas: `messaging.client.operation.duration`, `messaging.process.duration`, `messaging.client.sent.messages`, `messaging.client.consumed.messages`. Span: `{operação} {destino}` — ex.: `send orders`, `process orders`.

| Atributo | Métrica | Span | Log | Observação |
|---|:-:|:-:|:-:|---|
| `messaging.system` | ✅ | ✅ | ✅ | `kafka`, `rabbitmq`, `aws_sqs` |
| `messaging.destination.name` | ✅ | ✅ | ✅ | template se tiver parte dinâmica |
| `messaging.operation.type` | ✅ | ✅ | ✅ | `send`, `receive`, `process`, `settle` |
| `messaging.consumer.group.name` | ✅ | ✅ | ✅ | inbound |
| `error.type` | ✅ | ✅ | ✅ | |
| `messaging.message.id` | ❌ | ✅ | ✅ | |
| `messaging.batch.message_count` | ❌ | ✅ | ✅ | |

### LLM

Métricas: `gen_ai.client.operation.duration`, `gen_ai.client.token.usage`. Detalhe em `llm.md`.

| Atributo | Métrica | Span | Log | Observação |
|---|:-:|:-:|:-:|---|
| `gen_ai.provider.name` | ✅ | ✅ | ✅ | |
| `gen_ai.request.model` / `gen_ai.response.model` | ✅ | ✅ | ✅ | |
| `gen_ai.operation.name` | ✅ | ✅ | ✅ | `chat`, `embeddings` |
| `gen_ai.token.type` | ✅ (na métrica de tokens) | — | — | `input`/`output` |
| `gen_ai.usage.input_tokens`/`output_tokens` | — | ✅ | ✅ | |
| `error.type` | ✅ | ✅ | ✅ | inclui 429 |
| prompt e resposta | ❌ | opt-in, redigido | opt-in, redigido | PII e custo |

### Regras junto das tabelas

- **404 sem rota casada:** `http.route` fica vazio. Um scanner de URLs batendo em `/wp-admin`, `/.env`… não pode virar série nova.
- **Redação de URL** na origem, com o processor do Collector como segunda barreira. Lista padrão de parâmetros sensíveis: `token`, `access_token`, `api_key`, `key`, `sig`, `signature`, `password`, `secret`, `code`, `X-Amz-Signature`, `X-Goog-Signature`.
- **Log de acesso usa os mesmos nomes** de campo que o span, para cruzar consultas entre logs e traces.

## 5. Matriz de cobertura

Linhas = pontos; colunas = requisitos. Legenda: ✅ coberto · ⚠️ parcial (explique) · ❌ ausente · — não se aplica.

| Ponto | Tipo | Métrica | Span | Propagação | Log correlacionado | Erro classificado | SLO | Alerta |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `POST /checkout` | inbound HTTP | ✅ | ✅ | ✅ | ⚠️ sem `trace_id` | ❌ 4xx conta como erro | ✅ | ✅ |
| `orders` (consumer) | inbound fila | ❌ | ✅ | ❌ headers não extraídos | ✅ | ❌ | — | ❌ |
| Stripe API | outbound HTTP | ✅ | ✅ | — terceiro | ✅ | ✅ | crítico → no SLI | ⚠️ sem runbook |
| PostgreSQL | outbound banco | ✅ | ✅ | — | ✅ | ✅ | — | — |
| relatório noturno | inbound cron | ❌ | ❌ | — | ⚠️ só sucesso | ❌ | — | ❌ sem alerta de ausência |

Abaixo da matriz, liste as lacunas em ordem de impacto, cada uma com a correção e o ID do anti-pattern quando houver.

## 6. Como achar os pontos no código

Procure, de forma neutra (padrões exatos por linguagem em `languages/<x>.md`):

- **Rotas:** registro de rotas/handlers do framework, decorators/annotations de rota, arquivos de rotas, especificação OpenAPI/`.proto`.
- **Clientes HTTP/gRPC:** instanciação de clientes, wrappers internos ("ApiClient", "HttpService"), stubs gerados.
- **Banco e cache:** strings de conexão, pools, ORMs, clientes Redis.
- **Filas:** criação de producers/consumers, decorators de listener, configuração de tópicos.
- **Agendamentos:** crontab, `schedule`, Celery beat, `@Scheduled`, CronJobs do k8s, workflows.
- **Terceiros:** SDKs de pagamento, e-mail, LLM; variáveis de ambiente com `API_KEY`/`_URL`.
- **Infra:** `docker-compose`, manifests e variáveis de ambiente revelam dependências que o código esconde atrás de abstrações.

## 7. Auto-instrumentação vs manual

A auto-instrumentação cobre bem servidores HTTP/gRPC dos frameworks populares, clientes HTTP padrão e drivers de banco. Costuma falhar em:

- **clientes HTTP próprios** ou bibliotecas menos comuns;
- **SDKs de terceiros** que usam seu próprio transporte;
- **filas** — muitas integrações criam spans mas não propagam contexto pelos headers, ou não ligam consumer ao producer;
- **cron e jobs** — não há "requisição" para instrumentar;
- **operações de negócio** — a auto-instrumentação não sabe o que é "autorizar pagamento".

Para cada linha ⚠️/❌ na matriz, decida: habilitar a instrumentação da biblioteca, envolver o cliente com um wrapper, ou instrumentar à mão.

## 8. Dependências críticas vs não críticas

- **Crítica:** se falha, a jornada do usuário falha (gateway de pagamento no checkout, banco principal). Entra no SLI da jornada e tem alerta.
- **Não crítica:** tem fallback ou é assíncrona (recomendação de produtos, envio de e-mail). Fica no dashboard; alerta só se o fallback também falhar ou se a fila acumular.

Marque a criticidade na matriz (coluna SLO) — ela decide o que vai para `slo.md` e `alerting.md`.
