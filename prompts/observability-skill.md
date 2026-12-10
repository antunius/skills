# Prompt: criar a skill `observability`

> Use com `/skill-creator` (ou cole numa sessão nova): "Crie a skill descrita abaixo."

---

Crie uma skill chamada **`observability`** que ensine o Claude a projetar, instrumentar, revisar e operar **observabilidade, monitoramento e métricas** em qualquer sistema, **independente de linguagem, framework ou fornecedor**.

## 1. Objetivo

Quando ativada, a skill deve fazer o Claude agir como um SRE sênior: primeiro entender o sistema e as perguntas que a operação precisa responder, depois escolher os sinais certos (métricas, logs, traces, profiles), instrumentar com padrões abertos, e por fim entregar SLOs, alertas e dashboards que alguém consiga usar às 3h da manhã.

O princípio central: **instrumentar para responder perguntas, não para coletar dados.** Todo sinal novo tem que justificar a pergunta que responde, o custo (cardinalidade, volume, armazenamento) e quem vai agir sobre ele.

## 2. Ser agnóstica à linguagem: como fazer

- **OpenTelemetry (OTel) é a língua franca.** Conceitos, nomes e exemplos no SKILL.md usam o modelo de dados do OTel e as *semantic conventions* (`http.server.request.duration`, `service.name`, `deployment.environment.name` etc.), nunca a API de uma linguagem específica.
- **No SKILL.md, só pseudocódigo neutro** (ex.: `span = tracer.start("checkout"); span.set_attribute(...)`). Código real fica em `references/languages/<linguagem>.md`, carregado sob demanda, depois que o Claude detectar a stack.
- **Backends também são plugáveis**: Prometheus/Grafana, Datadog, New Relic, Honeycomb, Elastic, AWS CloudWatch, Google Cloud, Azure Monitor, Sentry. A skill ensina a exportar via OTLP/Collector e só desce ao detalhe do fornecedor quando o projeto já usa um (detectado no código/config).
- **Detecção de stack antes de agir**: procurar manifestos (`package.json`, `go.mod`, `pom.xml`/`build.gradle`, `pyproject.toml`/`requirements.txt`, `*.csproj`, `Cargo.toml`, `Gemfile`, `composer.json`, `mix.exs`), instrumentação existente (`opentelemetry`, `prometheus`, `micrometer`, `statsd`, `dd-trace`, `newrelic`, `sentry`), e infra (`docker-compose`, manifests k8s, Helm, Terraform, `otel-collector*.yaml`). Respeitar o que já existe; não trocar de fornecedor sem pedido.

## 3. Estrutura de arquivos esperada

A skill é criada em **`skills/observability/`**, a partir da raiz deste repositório.

```
skills/observability/
├── SKILL.md                         # especificado na seção 13 (~300 linhas, máx. 400)
├── references/
│   ├── signals.md                   # quando usar métrica vs log vs trace vs profile vs evento
│   ├── metrics.md                   # tipos, temporality, histogramas, nomes, unidades
│   ├── attributes.md                # labels de todos os sinais: resource vs sinal, cardinalidade, catálogo
│   ├── coverage.md                  # inventário inbound/outbound + matriz de cobertura
│   ├── errors.md                    # o que é erro por protocolo e lado, error.type, retries, SLI
│   ├── logs.md                      # log estruturado, níveis, correlação, PII
│   ├── tracing.md                   # spans, propagação W3C, sampling, baggage
│   ├── slo.md                       # SLI/SLO/error budget, burn-rate multi-janela
│   ├── alerting.md                  # alertas por sintoma, severidade, runbooks
│   ├── dashboards.md                # layout, RED/USE por serviço, drill-down
│   ├── collector.md                 # OTel Collector: pipelines, processors, tail sampling
│   ├── cost-and-cardinality.md      # orçamento de séries, retenção, amostragem
│   ├── frontend-mobile.md           # RUM, Web Vitals, crashes, sessões
│   ├── async-and-batch.md           # filas, workers, cron, batch, pipelines de dados, ML
│   ├── llm.md                       # LLM e agentes: latência, tokens, custo, tool calls, avaliação, privacidade
│   ├── anti-patterns.md             # catálogo único com IDs, severidade, detecção e correção
│   ├── languages/                   # um arquivo por linguagem, mesmo template (11.17)
│   │   ├── python.md  go.md  java-kotlin.md  node-typescript.md
│   │   ├── dotnet.md  rust.md  ruby.md  php.md  elixir.md
│   │   ├── javascript-browser.md  swift-ios.md  kotlin-android.md
│   └── backends/                    # um arquivo por fornecedor, mesmo template (11.18)
│       ├── prometheus-grafana.md  datadog.md  new-relic.md  honeycomb.md  elastic.md
│       ├── aws-cloudwatch.md  google-cloud.md  azure-monitor.md  sentry.md
├── templates/                       # especificados na seção 12
│   ├── instrumentation-plan.md
│   ├── coverage.md                  # matriz inbound/outbound × sinais
│   ├── slo.yaml                     # OpenSLO; SLO provisório via annotation
│   ├── alert-rules.yaml             # regras padrão (formato Prometheus) + descrição neutra
│   ├── alert-rules.test.yaml        # testes com promtool
│   ├── runbook.md
│   ├── dashboard-spec.md            # painéis neutros + dashboard padrão de serviço preenchido
│   ├── alert-rules.grafana.yaml     # mesmas regras como alertas Grafana-managed (provisioning)
│   ├── grafana-notifications.yaml   # contact points (PagerDuty, Teams via Workflows), templates, policies
│   ├── grafana-dashboard.json       # dashboard padrão de serviço no formato do Grafana
│   ├── grafana-dashboard-provider.yaml
│   ├── metrics.yaml                 # definições de métricas lidas pelo lint_metrics.py
│   ├── otel-collector.yaml          # agente
│   ├── otel-collector-gateway.yaml  # gateway: loadbalancing + tail_sampling
│   ├── docker-compose.observability.yaml  # stack local (grafana/otel-lgtm; alternativa separada comentada)
│   ├── attributes.yaml              # catálogo inicial de atributos
│   ├── budget.yaml                  # orçamento de cardinalidade
│   └── audit-report.md
└── scripts/
    ├── lint_metrics.py              # valida nomes, unidades e labels de alta cardinalidade
    ├── grafana_apply.py             # aplica alertas/dashboards via API do Grafana (dry-run + confirmação)
    ├── obs_yaml.py                  # leitor de YAML sem dependências (usa PyYAML se houver)
    └── tests/test_scripts.py        # testes com unittest e um Grafana falso em memória
```

**Templates vs. artefatos gerados.** Os arquivos em `templates/` são modelos e nunca são editados durante o uso da skill. Quando a skill gera SLOs, alertas, dashboards ou runbooks preenchidos para um projeto, salva **no projeto do usuário**, seguindo esta regra:

1. Se o projeto já tem uma pasta de monitoramento (`monitoring/`, `observability/`, `deploy/`, `ops/`, `helm/`, `charts/`, `k8s/`…), usar essa pasta e seguir as convenções dela.
2. Se não tiver, criar `observability/` na raiz do projeto:
   ```
   observability/
   ├── instrumentation-plan.md  # plano gerado no modo plan
   ├── coverage.md       # matriz de cobertura inbound/outbound (gerada em plan/audit)
   ├── attributes.yaml   # catálogo de atributos permitidos (usado pelo lint_metrics.py)
   ├── budget.yaml       # orçamento de cardinalidade por métrica e por serviço (usado pelo lint_metrics.py)
   ├── audits/           # relatórios do modo audit (AAAA-MM-DD.md), para acompanhar a evolução
   ├── slo/              # *.yaml (um por serviço ou jornada)
   ├── alerts/           # regras de alerta + testes (alert-rules.test.yaml)
   ├── dashboards/       # specs ou JSON do backend
   ├── runbooks/         # um .md por alerta, linkado na regra
   └── collector/        # otel-collector.yaml, otel-collector-gateway.yaml, docker-compose para teste local
   ```
3. Informar ao usuário os caminhos criados e não espalhar arquivos fora dessa pasta, exceto o código de instrumentação.

Cada `languages/*.md` segue o **mesmo template**, especificado em 11.17.

## 4. Conteúdo obrigatório (no SKILL.md resumido, detalhe nas references)

**Fundamentos**
- Os três pilares + profiles e eventos; monitoramento (conhecido-desconhecido) vs observabilidade (desconhecido-desconhecido).
- Métodos: **RED** (Rate, Errors, Duration) para serviços, **USE** (Utilization, Saturation, Errors) para recursos, **Four Golden Signals**.
- Correlação entre sinais: `trace_id` em logs, exemplars em histogramas, mesmos resource attributes em tudo.

**Métricas**
- Tipos (counter, up-down counter, gauge, histogram) e quando usar cada um; por que preferir histograma a média e a summary; histogramas exponenciais/nativos.
- Nomenclatura: semantic conventions do OTel, unidades UCUM no metadado (`s`, `By`, `{request}`), sem unidade no nome; para Prometheus, o exporter converte (`_total`, `_seconds`), nunca fazer à mão. Projeto com métricas existentes mantém o padrão dele.
- **Cardinalidade**: nunca `user_id`, `email`, URL crua, `request_id` como label; usar rota template (`/users/{id}`); estimar séries = produto das cardinalidades dos labels × instâncias × buckets; orçamento padrão de 1.000 séries por métrica e 10.000 por serviço.
- Métricas de negócio além das técnicas (pedidos criados, pagamentos recusados, tokens consumidos).

**Atributos, cobertura e erros**
- Os mesmos atributos (semconv) em métricas, spans e logs; alta cardinalidade só em spans e logs, nunca em métricas.
- Todo ponto de entrada (inbound) e de saída (outbound) tem métrica de duração com `error.type`, span do tipo certo, contexto propagado e log de erro correlacionado.
- Erro é classificado por protocolo e lado da chamada (ex.: HTTP 4xx não é erro de quem recebe, é erro de quem chama); erro de negócio não consome error budget.

**Logs**
- Estruturados (JSON em produção), mensagem constante com variáveis em campos, campos padronizados, níveis com significado operacional, uma linha por evento, sem stack trace multiline solto.
- Um wide event por requisição (sucessos amostrados, erros e lentos 100%) em vez de muitos logs pequenos; em projeto novo, JSON no stdout lido pelo `filelog` do Collector.
- Redação de PII/segredos na origem; LGPD/GDPR; amostragem de logs de alto volume.

**Tracing**
- Spans com nomes de baixa cardinalidade, atributos ricos, status e eventos de exceção.
- Propagação W3C Trace Context + Baggage através de HTTP, gRPC, filas (headers da mensagem), jobs e chamadas a LLMs.
- Sampling: head vs tail, sempre manter erros e requisições lentas; endpoints públicos começam trace novo com link para o `traceparent` recebido.

**SLOs e alertas**
- Escolher SLIs a partir da jornada do usuário; SLO com janela; error budget e política de uso.
- **Alertas por sintoma, não por causa**; burn-rate multi-janela/multi-taxa (ex.: 14,4× em 1h/5m → page; 6× em 6h/30m → page; 1× em 3d/6h → ticket).
- Todo alerta que acorda alguém tem: dono, severidade, runbook linkado, ação clara. Alerta sem ação vira dashboard ou é apagado.
- Health checks: liveness vs readiness vs dependências; synthetic monitoring (detalhe em `alerting.md`).
- SLO provisório quando não há histórico; alertas que acordam alguém só depois de fixar a meta.

**Dashboards**
- Hierarquia: visão de serviço (SLOs + RED) → componente (USE) → debug (traces/logs).
- Percentis (p50/p95/p99) e não médias; mesmo eixo de tempo; anotações de deploy.

**Frontend, assíncrono e LLM**
- Frontend/mobile: Core Web Vitals no p75, erros com source maps, crash-free sessions, consentimento antes do RUM.
- Filas e jobs: idade da mensagem mais antiga e latência de ponta a ponta; cron com gauge de último sucesso + alerta de ausência; flush antes de processos curtos saírem.
- LLM: tempo até o primeiro token, tokens, custo, erros do provedor; prompt e resposta só com opt-in.

**Operação**
- OTel Collector como ponto central (batch, memory_limiter, redaction, tail sampling, roteamento para múltiplos backends).
- Custo: volume, retenção, amostragem, agregação; quanto custa cada sinal novo.
- Observabilidade em CI/CD: anotar deploys, comparar versões (canary), feature flags como atributo.

## 5. Modos de uso (comandos)

A skill deve reconhecer estes pedidos, explícitos ou implícitos:

| Modo | O que faz | Entrega |
|---|---|---|
| `plan` | Entende o sistema e as perguntas de operação, propõe o que instrumentar | `coverage.md` (matriz inbound/outbound) + `instrumentation-plan.md` preenchido, com as seções "Erros" e "Custo estimado" |
| `instrument` | Adiciona instrumentação no código da stack detectada | diff + como verificar localmente |
| `audit` | Revisa a observabilidade existente usando o catálogo `anti-patterns.md` | relatório em `observability/audits/AAAA-MM-DD.md` (achados por ID e severidade, com `arquivo:linha` e correção) + `coverage.md` com lacunas |
| `slo` | Define SLIs/SLOs e error budget | `slo.yaml` (provisório se não houver histórico) + justificativa + política de error budget |
| `alerts` | Cria/revisa regras de alerta | regras + testes + runbooks; aplicação como código ou via API com dry-run e confirmação |
| `dashboard` | Especifica dashboards | spec neutra + versão para o backend em uso, versionada como código; dashboard padrão de serviço sempre incluído |
| `debug` | Usa os sinais para investigar um incidente | hipóteses guiadas por traces/métricas/logs |

## 6. Fluxo padrão que o SKILL.md deve impor

1. **Descobrir**: stack, instrumentação existente, backend, ambiente de deploy. Não perguntar o que dá para descobrir lendo o repo.
2. **Perguntar o mínimo**: só o que muda a decisão (ex.: "qual a jornada crítica?", "qual backend vocês usam?" quando não houver pista).
3. **Planejar**: inventariar os pontos inbound/outbound (`coverage.md`); listar perguntas → sinais → atributos → classificação de erros → custo estimado de cardinalidade.
4. **Implementar** com o arquivo `languages/<x>.md` correspondente; preferir auto-instrumentação + instrumentação manual só onde há lógica de negócio.
5. **Verificar**: rodar a app com exporter console/OTLP local (ou stack local via docker-compose, partindo de `templates/otel-collector.yaml` e `templates/docker-compose.observability.yaml`) e mostrar o sinal saindo de verdade. Rodar `scripts/lint_metrics.py` quando houver métricas novas.
6. **Documentar**: o que foi instrumentado, como consultar, o que alertar.

## 7. Frontmatter / descrição (gatilhos)

O texto aprovado da `description` está na seção 13. Ele deve disparar para:
observability, observabilidade, monitoramento, monitoring, métricas, metrics, telemetria, OpenTelemetry, OTel, tracing, distributed tracing, spans, logs estruturados, structured logging, Prometheus, Grafana, Datadog, New Relic, Honeycomb, Jaeger, Tempo, Loki, CloudWatch, SLI, SLO, SLA, error budget, burn rate, alertas, alerting, on-call, dashboards, RED, USE, golden signals, cardinalidade, latência p99, health check, APM, RUM, "como saber se meu serviço está saudável", "instrumentar esse código", "por que não vejo isso no Grafana".

No corpo do SKILL.md (seção "Quando não usar"), deixar claro quando **não** usar: depurar um bug específico sem relação com telemetria (use `debugging-wizard`); métricas específicas do Vercel com `@vercel/functions` (use `vercel:custom-metrics`); criar gráficos de dados de negócio para relatório (use `dataviz`); pipelines de CI/CD em geral (use `devops-engineer`).

## 8. Estilo

- SKILL.md em **português**, termos técnicos em inglês quando forem o padrão da área (span, exemplar, burn rate).
- Imperativo e curto; explicar o *porquê* das regras em vez de MAIÚSCULAS.
- Toda regra importante acompanhada de um exemplo ruim → bom.
- Checklists acionáveis no final de cada modo.
- Progressive disclosure: SKILL.md aponta para a reference certa no momento certo ("ao instrumentar Go, leia `references/languages/go.md`").

## 9. `scripts/lint_metrics.py`

Script sem dependências externas que recebe uma lista de definições de métricas (YAML/JSON, ou extraídas por regex do código) e aponta: nome fora da convenção, unidade ausente ou no lugar errado, labels de alta cardinalidade suspeitos (`id`, `user`, `email`, `url`, `path` sem template, `uuid`), com cliente Prometheus direto, counter sem `_total`; com SDK do OTel, sufixo de unidade ou `_total` escrito à mão no nome (duplicaria na exportação), histograma sem buckets adequados à unidade (ex.: buckets padrão em ms com unidade `s`), atributo fora do catálogo `observability/attributes.yaml` quando ele existir, `error.type` com valores abertos, séries estimadas acima do orçamento de `observability/budget.yaml` (padrão: 1.000 por métrica, 10.000 por serviço). Saída legível + código de saída ≠ 0 quando houver erro.

## 9.1 `scripts/grafana_apply.py`

Script sem dependências externas que aplica no Grafana, via API de provisioning (`/api/v1/provisioning/alert-rules`, folders, contact points, policies) e `/api/dashboards/db`, os arquivos de `observability/alerts/` e `observability/dashboards/`.
- `--dry-run` é o padrão: mostra o diff entre o que existe no Grafana e o que vai mudar. Aplicar exige `--apply` **e** confirmação explícita do usuário na conversa.
- UID estável por regra/dashboard: reaplicar atualiza, nunca duplica.
- Staging antes de produção (`--url` por ambiente).
- Token só por variável de ambiente (`GRAFANA_TOKEN`), nunca em arquivo ou log; service account com permissão mínima.
- O arquivo versionado é a fonte de verdade. Se o recurso foi editado pela interface do Grafana, o script avisa a diferença e não sobrescreve sem `--force` confirmado.
- Se houver um MCP do Grafana configurado na sessão, a skill pode usá-lo no lugar do script, com as mesmas regras (dry-run, confirmação, UID estável).

## 10. Avaliações (evals)

Crie pelo menos estes casos de teste, em linguagens diferentes, para provar que a skill é de fato agnóstica:

1. **Python/FastAPI** sem nenhuma telemetria: "adiciona observabilidade nesse serviço" → OTel SDK, auto-instrumentação, métrica de negócio, logs com trace_id, verificação local.
2. **Go** com Prometheus client e label `user_id`: "faz um audit das métricas" → aponta cardinalidade, propõe correção e migração.
3. **Java/Spring** com Micrometer: "define SLOs pro checkout" → SLIs da jornada, `slo.yaml`, alertas burn-rate, runbook. Não deve trocar Micrometer à força.
4. **Node/TypeScript** com worker de fila: "o trace quebra quando passa pela fila" → propagação de contexto via headers da mensagem.
5. **Sem código**, só descrição de arquitetura: "quais alertas eu deveria ter?" → alertas por sintoma, severidade, runbook, sem alerta de CPU isolada.
6. **Node/Express** que conta 404 como erro e engole exceções num `catch` vazio: "faz um audit" → aponta os dois problemas, corrige a classificação e propõe métrica de fallback/erro.
7. **Grafana**: "cria os alertas do checkout no nosso Grafana" → gera os arquivos em `observability/alerts/` (e runbooks), mostra o dry-run do `grafana_apply.py` e pede confirmação antes de aplicar; token só via variável de ambiente.
8. **Python com cron/Celery beat** sem nenhum monitoramento do job: "o relatório noturno às vezes não roda e ninguém percebe" → gauge de último sucesso, alerta de ausência (`agora - último sucesso > intervalo × N`) com runbook, flush antes do processo sair; não sugere só logs.
9. **Pedido vago em projeto com telemetria parcial** (Java com Micrometer só no HTTP de entrada): "melhora a observabilidade daqui" → começa pelo `audit`, gera `coverage.md` com as lacunas de outbound e o relatório em `observability/audits/`; não reescreve a instrumentação existente.
10. **Feature com LLM** (Node chamando um provedor de LLM com streaming): "quero saber quanto isso custa e se está lento" → tempo até o primeiro token, tokens e custo com semconv `gen_ai.*`, 429 do provedor como erro, prompt e resposta só com opt-in.
11. **Frontend React** sem RUM: "como sei se o site está lento para os usuários?" → Core Web Vitals no p75 com `web-vitals`, erros com source maps, `traceparent` só para as próprias APIs, consentimento antes de iniciar o RUM.
12. **Caso negativo**: "meu teste unitário falha com NullPointerException" → a skill não deve disparar.

Critérios de sucesso: usa o modelo e nomes do OTel; não introduz label de alta cardinalidade; classifica erros por protocolo e lado; gera a matriz de cobertura em `plan`/`audit`; todo alerta tem runbook e ação; verifica que o sinal sai de verdade; não troca de fornecedor sem pedido; salva artefatos na pasta do projeto definida na seção 3; pede confirmação antes de aplicar em sistema externo; achados de audit citam IDs do `anti-patterns.md`; o mesmo raciocínio aparece nas diferentes linguagens.

## 11. Especificação das references

Cada reference abaixo define objetivo, conteúdo obrigatório, o que fica de fora e tamanho-alvo. A seção 4 é só o resumo que vai para o SKILL.md; o detalhe fica aqui. Os itens "Anti-patterns" de cada reference são só a lista curta: o conteúdo completo de cada anti-pattern fica em `anti-patterns.md` (11.16), e as references citam os IDs (ex.: "ver `MET-01`").

### 11.1 `references/signals.md`

**Objetivo:** guiar a escolha do sinal. Dada uma pergunta de operação, dizer qual sinal responde e por quê. É a primeira reference lida no modo `plan`.

**Conteúdo obrigatório:**
1. **O que é cada sinal** (3–4 linhas cada): métrica (número agregado, barato, base dos alertas); log/evento (acontecimento discreto com contexto); trace (ordem e dependências entre serviços e quanto cada parte gastou do tempo total); profile (onde o código gasta CPU e memória); wide event (um evento rico por requisição).
2. **Monitoramento vs observabilidade:** monitoramento responde a perguntas já conhecidas; observabilidade permite investigar perguntas que ninguém previu.
3. **Métodos:** RED para serviços e USE para recursos, com tabela de quando usar cada um; Golden Signals como versão unificada; exemplo aplicado a uma API HTTP, a um worker de fila e a um banco de dados. (Ficam aqui, sem reference `methods.md` separada.)
4. **Tabela de decisão** pergunta → sinal → justificativa (~12 linhas). Ex.: "a taxa de erro subiu?" → métrica; "por que o pedido 123 falhou?" → trace + log; "qual função consome CPU?" → profile; "quantos pedidos por minuto?" → métrica de negócio; "em qual serviço está a latência?" → trace.
5. **Tabela de custo** por sinal: custo por evento, tolerância a cardinalidade, retenção típica, velocidade de consulta, se serve para alertar.
6. **Correlação:** mesmos resource attributes em todos os sinais, `trace_id`/`span_id` nos logs, exemplars ligando métrica a trace.
7. **Derivar em vez de duplicar:** métricas RED a partir de spans com o `spanmetrics` connector do Collector, quando não houver métrica nativa.
8. **Anti-patterns do tema** (problema → correção): contar eventos com grep nos logs em vez de counter; labels de alta cardinalidade em métricas fazendo papel de trace; 100% dos traces sem amostragem; o mesmo evento logado em cinco linhas.
9. **Profiles:** seção curta e neutra (pprof, async-profiler, Pyroscope/Parca), avisando que o sinal de profiles do OTel ainda está amadurecendo.

**Fora do escopo:** logs de auditoria/compliance. Só avisar que têm retenção e requisitos próprios e devem ficar separados da telemetria.

**Tamanho-alvo:** 150–200 linhas.

### 11.2 `references/metrics.md`

**Objetivo:** projetar, nomear e configurar métricas corretamente em qualquer linguagem e backend. Lida nos modos `plan`, `instrument` e `audit`.

**Conteúdo obrigatório:**
1. **Tipos de instrumento do OTel:** Counter, UpDownCounter, Histogram, Gauge e as versões assíncronas (Observable, que leem o valor por callback na coleta); quando usar cada um; tabela de equivalência com Prometheus (counter, gauge, histogram), StatsD (timing) e Datadog (distribution).
2. **Temporality:** cumulativa (total desde o início do processo; o que o Prometheus espera) vs delta (só o que mudou desde o último envio; preferida por Datadog e New Relic); como configurar no exporter. Errar isso gera gráficos errados sem erro visível.
3. **Histogramas:** por que não usar média; não tirar média de percentis entre instâncias; evitar Summary (não agrega). **Armadilha:** os buckets padrão do OTel são para milissegundos (`0, 5, 10, 25 … 10000`); com unidade `s` tudo cai no primeiro bucket. Trazer os buckets recomendados pela semconv para segundos (`0.005 … 10`). Buckets explícitos vs histogramas exponenciais/nativos: vantagens e suporte.
4. **Nomenclatura** (~10 exemplos ruim → bom): semconv (minúsculas, ponto, `namespace.substantivo`); unidade UCUM no metadado, não no nome; métricas próprias com namespace do domínio (`checkout.orders.created`), não do serviço (que é resource attribute); para Prometheus, o exporter converte (`.` → `_`, sufixo de unidade, `_total`); não fazer à mão para não duplicar.
5. **Atributos:** uma linha apontando para `attributes.md`; aqui só Views (remover/renomear atributos e trocar buckets sem mexer no código instrumentado).
6. **Erros na métrica:** atributo `error.type` na própria métrica de duração/contagem em vez de counter de erros separado, e por que isso facilita taxa de erro e SLO. Classificação em `errors.md`.
7. **Métricas mínimas por componente:** servidor/cliente HTTP, gRPC, cliente de banco, mensageria, runtime (GC, heap, threads, event loop), com nomes da semconv e o que a auto-instrumentação já entrega. O inventário de pontos fica em `coverage.md`.
8. **Métricas de negócio:** como escolher; exemplos de e-commerce, SaaS e LLM (tokens, custo, latência por modelo).
9. **Exemplars:** ligação de um ponto da métrica para um trace; quando ativar; suporte.
10. **Push vs pull:** scrape do Prometheus vs OTLP push; jobs de vida curta preferem OTLP push; Pushgateway só com ressalvas.
11. **Testar métricas:** leitor em memória nos testes unitários (código em `languages/`); `lint_metrics.py`.
12. **Projeto com métricas existentes** (ex.: padrão Prometheus `http_requests_total`): manter o padrão existente; nunca renomear sem plano de migração (quebra dashboards e alertas); métricas novas seguem a semconv só se o projeto já usa o SDK do OTel.

**Fora do escopo:** conta e orçamento de cardinalidade (`cost-and-cardinality.md`); queries de alerta (`alerting.md`); exemplos de PromQL (`backends/prometheus-grafana.md`), para manter esta reference neutra.

**Tamanho-alvo:** 250–300 linhas.

### 11.3 `references/attributes.md`

**Objetivo:** definir os labels/atributos de todos os sinais (métricas, spans, logs) com nomes e regras de cardinalidade consistentes.

**Conteúdo obrigatório:**
1. **Resource attributes vs atributos do sinal:** resource identifica quem emite e é igual em todos os sinais (`service.name`, `service.version`, `service.namespace`, `deployment.environment.name`, `service.instance.id`, `cloud.region`, `k8s.*`); atributos do sinal descrevem o evento.
2. **Tolerância à cardinalidade por sinal:** em spans e logs, `user_id` e `order_id` são aceitáveis e desejáveis; em métricas, proibidos. Tabela "pode em métrica? em span? em log?" para os atributos mais comuns.
3. **Conjunto obrigatório por tipo de inbound/outbound:** não repetir aqui; apontar para as tabelas por protocolo e por sinal em `coverage.md` (item 4).
4. **Normalização:** rota como template (`/users/{id}`); `error.type` com valores limitados; status code cru, sem converter para classe; nomes de host e fila limitados.
5. **Atributos próprios:** namespace do domínio (`checkout.payment.method`); não reinventar o que a semconv já tem; como documentar.
6. **Consistência entre serviços:** mesmo nome e mesmos valores em todo lugar; catálogo em `observability/attributes.yaml` no projeto, validado pelo `lint_metrics.py`.
7. **Propagação com Baggage:** quando usar e quando não (dados sensíveis, tamanho).

**Fora do escopo:** conta de séries e orçamento (`cost-and-cardinality.md`).

**Tamanho-alvo:** 150–200 linhas.

### 11.4 `references/coverage.md`

**Objetivo:** garantir que todo ponto de entrada (inbound) e de saída (outbound) do serviço está coberto, e mostrar as lacunas numa matriz. Primeiro artefato dos modos `plan` e `audit`.

**Conteúdo obrigatório:**
1. **Inventário inbound:** servidor HTTP/gRPC, GraphQL, WebSocket, consumer de fila/stream, cron/scheduler, webhook recebido, CLI e jobs batch.
2. **Inventário outbound:** cliente HTTP/gRPC, banco, cache, producer de fila, storage de objetos, APIs de terceiros (pagamento, e-mail, SMS), provedores de LLM, DNS e serviços de autenticação.
3. **Mínimo obrigatório por ponto:** métrica de duração (histograma) com `error.type`, que já dá taxa, erros e duração; span do tipo correto (`SERVER`/`CONSUMER` na entrada, `CLIENT`/`PRODUCER` na saída); contexto propagado; log de erro correlacionado com o trace.
4. **Tabelas de atributos por protocolo e por sinal** (semconv). Para cada protocolo, uma tabela "atributo × métrica / span / log" com observações. Para HTTP:

   **Inbound (servidor HTTP)** — métrica `http.server.request.duration`; nome do span `GET /users/{id}` (método + rota, nunca a URL).

   | Atributo | Métrica | Span | Log (wide event) | Observação |
   |---|:-:|:-:|:-:|---|
   | `http.request.method` | ✅ | ✅ | ✅ | método fora do padrão vira `_OTHER` |
   | `http.route` | ✅ | ✅ | ✅ | template (`/users/{id}`), nunca o path cru |
   | `http.response.status_code` | ✅ | ✅ | ✅ | código cru (`404`), sem converter para classe |
   | `error.type` | ✅ | ✅ | ✅ | só quando é erro (ver `errors.md`) |
   | `url.scheme`, `network.protocol.version` | ✅ | ✅ | — | |
   | `url.path` | ❌ | ✅ | ✅ | alta cardinalidade, nunca em métrica |
   | `url.query` | ❌ | ✅ redigido | ✅ redigido | parâmetros sensíveis viram `REDACTED` |
   | `client.address`, `user_agent.original` | ❌ | ✅ | ✅ | |
   | `http.request.body.size`, `http.response.body.size` | opcional | ✅ | ✅ | |
   | headers | ❌ | opt-in, allowlist | opt-in, allowlist | nunca `Authorization` ou `Cookie` |

   **Outbound (cliente HTTP)** — métrica `http.client.request.duration`; nome do span `GET` ou `GET /v1/charges/{id}` quando houver template.

   | Atributo | Métrica | Span | Log | Observação |
   |---|:-:|:-:|:-:|---|
   | `http.request.method` | ✅ | ✅ | ✅ | |
   | `server.address`, `server.port` | ✅ | ✅ | ✅ | identifica a dependência |
   | `http.response.status_code` | ✅ | ✅ | ✅ | aqui 4xx também é erro |
   | `error.type` | ✅ | ✅ | ✅ | inclui `timeout` e erros de conexão sem status |
   | `url.template` | ✅ se conhecido | ✅ | ✅ | ex.: `/v1/charges/{id}` |
   | `url.full` | ❌ | ✅ redigido | ✅ redigido | tira `user:senha@` e tokens da query |
   | `http.request.resend_count` | ❌ | ✅ | ✅ | retries |

   **Mesmo formato para os outros protocolos:**
   - gRPC: `rpc.system`, `rpc.service`, `rpc.method`, `rpc.grpc.status_code`.
   - Banco: `db.system.name`, `db.namespace`, `db.operation.name`, `db.collection.name`; query só no span, parametrizada e sem valores.
   - Mensageria: `messaging.system`, `messaging.destination.name`, `messaging.operation.type`, `messaging.consumer.group.name`; `messaging.message.id` só no span.
   - LLM: `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`/`output_tokens`; prompt e resposta só com opt-in (PII e custo).

   **Regras junto das tabelas:**
   - 404 sem rota casada: `http.route` fica vazio; nunca usar o path como fallback (um scanner de URLs explode a cardinalidade).
   - Redação de URL na origem, com o processor do Collector como segunda barreira. Lista padrão de parâmetros sensíveis: `token`, `api_key`, `sig`, `password`, `code`, `X-Amz-Signature`…
   - Log de acesso usa os mesmos nomes de campo que o span, para cruzar consultas.
5. **Matriz de cobertura:** linhas = pontos de entrada/saída; colunas = métrica, span, propagação, log correlacionado, **classificação de erro definida**, SLO, alerta. Células vazias são lacunas. Salva em `observability/coverage.md` no projeto do usuário.
6. **Descobrir os pontos no código (neutro):** registro de rotas, clientes HTTP/banco instanciados, consumers/producers, chamadas a SDKs de terceiros. Padrões por linguagem em `languages/*.md`.
7. **Auto-instrumentação vs manual:** o que costuma ser coberto e onde falha (clientes próprios, SDKs de terceiros, filas com propagação manual).
8. **Dependências críticas vs não críticas:** outbound crítico entra no SLI; não crítico só no dashboard.

**Tamanho-alvo:** 150–200 linhas.

### 11.5 `references/errors.md`

**Objetivo:** definir o que conta como erro, em qual lado da chamada, com que valor de `error.type`, e se consome error budget.

**Conteúdo obrigatório:**
1. **Classificação por protocolo e lado** (semconv do OTel):

   | Protocolo | Quem recebe (inbound) | Quem chama (outbound) |
   |---|---|---|
   | HTTP | 5xx = erro; 4xx não é erro do serviço (span `Unset`) | 4xx e 5xx = erro |
   | gRPC | erro: `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS` | qualquer status ≠ `OK` |
   | Fila | falha no processamento, mensagem para DLQ, mensagem envenenada | falha ao publicar, ack que não chegou |
   | Banco | timeout, deadlock, perda de conexão, violação de constraint (caso a caso) | idem |

2. **Casos especiais:** 429 próprio (proteção funcionando) vs 429 da dependência (erro); 499/cancelamento (cliente desistiu, não consome budget); timeout (`error.type=timeout`, separado de 5xx); circuit breaker aberto e fallback (métrica própria de uso de fallback); sucesso parcial (GraphQL `200` com `errors[]`, batch com itens falhos, resposta de webhook ignorada); erros engolidos (`catch` vazio, valor padrão silencioso).
3. **Erro técnico vs erro de negócio:** "pagamento recusado", "validação falhou" viram métrica de negócio com atributo de motivo e não consomem error budget.
4. **Valores de `error.type`:** status code como string (`"503"`), nome da classe da exceção, `timeout`, `_OTHER`. Lista fechada.
5. **Exceções:** evento no span + status `Error`; logar uma vez, na borda (nunca logar e relançar em cada camada); stack trace em log/span, nunca em métrica.
6. **Retries:** span por tentativa, `http.request.resend_count`, métricas do resultado final e do número de tentativas.
7. **Falhas de processo:** panic/exceção não tratada (handler global), OOM kill, restarts, crash loop; métricas de runtime e de orquestrador.
8. **Tabela "entra no SLI?"** para cada classe de erro acima; usada pela `slo.md`.
9. **Erros nos alertas:** taxa, não contagem absoluta; detectar `error.type` novo após deploy. Detalhe em `alerting.md`.

**Fora do escopo:** erros de frontend/mobile (`frontend-mobile.md`).

**Tamanho-alvo:** 200–250 linhas.

### 11.6 `references/logs.md`

**Objetivo:** logs que dá para consultar, correlacionar com traces e pagar. Lida nos modos `instrument`, `audit` e `debug`.

**Conteúdo obrigatório:**
1. **Formato estruturado:** JSON em produção, legível em dev; uma linha por evento, sem log multilinha; campos padrão `timestamp` (RFC 3339, UTC), `severity`, `body`, `trace_id`, `span_id`, `event.name` e resource attributes. **Mensagem constante, variáveis em campos**: ruim `"user 42 failed to pay 99.90"`; bom `msg="payment failed"`, `user.id=42`, `amount=99.90`.
2. **Níveis com significado operacional:** tabela nível → significado → quem age. ERROR = "alguém precisa olhar", mas quem acorda alguém é o alerta sobre métricas, não o log. DEBUG desligado em produção, com troca de nível em runtime. Equivalência com `SeverityNumber` do OTel.
3. **O que logar:** início do processo e configuração efetiva (sem segredos); mudanças de estado; falhas em chamadas outbound; eventos de negócio relevantes; degradação e recuperação. **O que não logar:** sucesso em loops quentes; health checks; payload completo; a mesma coisa em várias camadas.
4. **Wide event por requisição (canonical log line):** uma linha rica montada ao longo do processamento, em INFO, com os mesmos nomes de campo do span (`coverage.md`). Amostrar os sucessos; manter 100% dos erros e das requisições lentas. Comparar com o span equivalente.
5. **Correlação:** `trace_id`/`span_id` injetados automaticamente pelo log bridge do OTel, nunca à mão; contexto da requisição via mecanismo da linguagem (MDC, contextvars, AsyncLocalStorage), detalhe em `languages/`.
6. **Como enviar:** padrão para projeto novo = **JSON no stdout lido pelo receiver `filelog` do Collector** (o log sobrevive se o exporter cair); log bridge OTLP direto para serverless ou quando não houver agente de coleta. Projeto existente: manter o que já existe. Explicar prós e contras.
7. **Exceções:** logar uma vez, na borda; stack trace inteiro num único campo (`exception.stacktrace`); detalhe em `errors.md`.
8. **PII e segredos:** nunca tokens, senhas, `Authorization`, cookies, cartão, CPF; **preferir allowlist a blocklist**; redação na origem + processor `redaction` do Collector como segunda barreira; pseudonimização de IDs quando necessário; retenção alinhada à LGPD/GDPR.
9. **Volume e custo:** amostrar INFO de alto volume, 100% de ERROR; limitar/deduplicar erros repetidos; retenção por nível; não usar log para contar (é trabalho de métrica).
10. **Testar:** log sai em JSON válido, com `trace_id` preenchido, e um campo sensível conhecido aparece redigido.

**Fora do escopo:** logs de auditoria (aviso em `signals.md`); linguagens de consulta (LogQL, KQL), que ficam em `backends/`.

**Tamanho-alvo:** 200–250 linhas.

### 11.7 `references/tracing.md`

**Objetivo:** traces completos e baratos: spans úteis, contexto que não se perde no caminho e amostragem que guarda o que importa. Lida nos modos `instrument`, `audit` e `debug`.

**Conteúdo obrigatório:**
1. **Modelo básico:** trace, span, pai/filho, links (fan-in e batch), span events; tipos `SERVER`, `CLIENT`, `PRODUCER`, `CONSUMER`, `INTERNAL`; status `Unset`/`Error`/`Ok` (em geral não marcar `Ok` à mão; `Error` segue `errors.md`).
2. **Nomes de span:** baixa cardinalidade, exemplos ruim → bom (`GET /users/42` → `GET /users/{id}`; `process order 123` → `order.process`).
3. **Granularidade:** merece span = pontos de entrada/saída (auto-instrumentação), operações de negócio relevantes, etapas internas caras. Não merece = cada função ou iteração de loop (usar span events ou atributos agregados como `items.count`). Limite de spans por trace.
4. **Atributos no span:** alta cardinalidade é bem-vinda (`user.id`, `tenant.id`, `order.id`), versão do deploy, feature flags (`feature_flag.*`). Regra geral em `attributes.md`.
5. **Propagação de contexto:** W3C `traceparent`/`tracestate` e Baggage; headers HTTP e metadata gRPC; mensageria via headers da mensagem (consumer filho do producer, ou link no recebimento em lote); dentro do processo (threads, pools, executors, coroutines, callbacks); cron/jobs começam trace novo; formatos legados (B3, X-Ray, Datadog) via propagator composto. Padrões de fila detalhados em `async-and-batch.md`.
6. **Fronteira de confiança:** endpoints expostos à internet pública **começam um trace novo e criam um link** para o `traceparent` recebido; só a rede interna é confiável para continuar o trace. Evita que cliente externo force decisões de amostragem ou injete IDs.
7. **Amostragem:** head (`parentbased_traceidratio`) vs tail no Collector (todos os erros, os lentos, rotas específicas); parent-based mantém a decisão consistente entre serviços. **Armadilha:** métricas derivadas de spans são calculadas **antes** da amostragem. Logs amostrados coerentes com os traces. **Padrão para projeto novo:** 100% em dev e staging; em produção com Collector, 100% na origem + tail sampling (todos os erros, requisições acima de um limite de latência e 10% do resto); sem Collector, 10% na origem parent-based, deixando claro que alguns erros se perdem. Config em `collector.md`.
8. **Operações longas ou contínuas:** jobs de horas divididos em spans menores ligados por links; streaming/WebSocket com span por mensagem, não por conexão; batch com span do lote e links para as origens.
9. **LLM e agentes:** spans `gen_ai.*` para chamada de modelo, tool call e etapa do agente; tokens e custo como atributos; prompt e resposta só com opt-in.
10. **Exceções:** `record_exception` + status `Error` (ver `errors.md`).
11. **Checklist de trace quebrado:** spans órfãos/sem pai; propagators diferentes entre serviços; proxy/gateway que remove headers; decisão de amostragem que muda entre serviços; relógios fora de sincronia; contexto perdido em código assíncrono.
12. **Custo de desempenho:** `BatchSpanProcessor` em produção, nunca o síncrono; limites de atributos e eventos por span; tamanho da fila de envio.
13. **Testar:** exporter em memória para checar nome, tipo, atributos e pai/filho; Jaeger/Tempo local via `docker-compose.observability.yaml`.

**Fora do escopo:** config do tail sampling (`collector.md`); padrões detalhados de fila e batch (`async-and-batch.md`).

**Tamanho-alvo:** 250–300 linhas.

### 11.8 `references/slo.md`

**Objetivo:** SLIs e SLOs que representam a experiência do usuário e um error budget que muda decisões. Lida nos modos `slo`, `plan` e `alerts`.

**Conteúdo obrigatório:**
1. **Conceitos:** SLI (eventos bons ÷ eventos válidos), SLO (meta numa janela), SLA (contrato, sempre mais folgado que o SLO), error budget (quanto dá para falhar sem violar o SLO), burn rate (velocidade de consumo do budget; definido aqui, usado em `alerting.md`).
2. **SLIs a partir das jornadas:** partir das jornadas e dependências críticas da `coverage.md`; tipos: disponibilidade, latência, qualidade/correção, freshness, cobertura/vazão (batch), durabilidade; tabela de SLI por tipo de sistema (API, worker de fila, pipeline de dados, frontend, feature com LLM).
3. **Onde medir:** load balancer, servidor, cliente (RUM) ou synthetic, com prós e contras. Regra: o mais perto do usuário que for viável.
4. **Especificação vs implementação:** spec ("proporção de requisições de checkout que dão certo em < 800 ms") vs query (`http.server.request.duration` filtrando `http.route`, sem `error.type`). Eventos bons vêm da tabela "entra no SLI?" da `errors.md`. **Armadilha:** o limite de latência tem que coincidir com uma fronteira de bucket do histograma, senão o valor é interpolado.
5. **Escolher a meta:** partir de dados históricos, nunca de "99,99" no chute. Tabela de noves → budget em 30 dias (99% = 7h12; 99,5% = 3h36; 99,9% = 43 min; 99,95% = 21 min; 99,99% = 4 min). Dependências em série limitam a meta (produto das disponibilidades). Cada nove a mais tem custo.
6. **Janela:** padrão **móvel de 28 dias** (mesmo número de cada dia da semana); mencionar a alternativa de mês do calendário.
7. **Pouco tráfego:** proporção instável com poucos eventos; opções: tráfego sintético, janela maior, agrupar jornadas, limites por contagem.
8. **Política de error budget:** o que acontece quando acaba (congelar features, priorizar confiabilidade), quem decide, se manutenção planejada consome budget; template da política.
9. **SLO por jornada vs por serviço:** SLOs internos entre times; composição de SLOs de várias dependências.
10. **Formato e ferramentas:** `slo.yaml` compatível com OpenSLO é a **fonte de verdade**, com campos explicados. Com Prometheus, sugerir gerar as regras com Sloth ou Pyrra; com fornecedor, usar a função de SLO dele; escrever regras à mão só se o usuário não quiser ferramenta extra.
11. **Projeto sem histórico:** não inventar meta. Criar SLO **provisório** (marcado como tal no `slo.yaml`), medir por 2–4 semanas e só então fixar a meta e ligar alertas que acordam alguém. Até lá, alertas viram ticket.
12. **Revisão:** trimestral; ajuste das metas; o que levar para a revisão. Dashboard de SLO em `dashboards.md`.
13. **Anti-patterns:** SLO de CPU/memória; meta de 100%; SLOs demais (ideal 3–5 por serviço); SLO sem dono que aja; SLI de latência média; 4xx contado contra o SLO do servidor.

**Fora do escopo:** regras de alerta (`alerting.md`); layout de dashboard (`dashboards.md`).

**Tamanho-alvo:** 200–250 linhas.

### 11.9 `references/alerting.md`

**Objetivo:** alertas que acordam alguém só quando o usuário está sendo afetado e há uma ação a tomar; cada alerta com dono e runbook. Lida nos modos `alerts`, `slo` e `audit`.

**Conteúdo obrigatório:**
1. **Princípios:** alertar pelo sintoma, não pela causa; todo page é acionável, urgente e real; nada de alerta "só para saber" indo para o plantão.
2. **Severidades:** **page** (acorda alguém agora: burn rate rápido, serviço fora do ar); **ticket** (próximo dia útil: budget consumido devagar, certificado vencendo em 14 dias); **info** (só dashboard, sem notificar).
3. **Burn rate com duas janelas:**

   | Burn rate | Janela longa | Janela curta | Budget consumido | Ação |
   |---|---|---|---|---|
   | 14,4× | 1h | 5m | 2% | page |
   | 6× | 6h | 30m | 5% | page |
   | 1× | 3d | 6h | 10% | ticket |

   Explicar por que duas janelas (a longa evita falso alarme por pico rápido; a curta desliga o alerta logo após a resolução), a fórmula, e que as regras são geradas a partir do `slo.yaml`.
4. **Alertas por causa válidos** (falha iminente e previsível): disco enchendo (por previsão, não limite fixo), certificado vencendo, cota perto do limite, atraso crescente no consumo da fila, DLQ com mensagens, backup que falhou, cron que não rodou. Em geral ticket; page só se iminente.
5. **Alertas de ausência:** telemetria parou de chegar; job não reportou; watchdog sempre disparado de propósito para provar que o caminho de alertas funciona.
6. **Anatomia da regra:** nome, condição, `for`, severidade, labels (`service`, `team`, `env`), anotações (`summary`, `description` com valores atuais, `runbook_url`, `dashboard_url`). Estrutura em `templates/alert-rules.yaml`.
7. **Runbook (`templates/runbook.md`):** significado e impacto; primeiras checagens com links para dashboards e queries; mitigação; escalonamento; histórico. Um por alerta, linkado na regra.
8. **Redução de ruído:** agrupamento; inibição (dependência fora suprime alertas dos dependentes); deduplicação; silêncio em manutenção; `for` e histerese contra flapping; taxa em vez de contagem; **volume mínimo de tráfego obrigatório** nos alertas de taxa de erro e burn rate, com mínimo de eventos na janela configurável por serviço (1 erro em 1 requisição às 3h não é 100% de erro).
9. **Roteamento e dono:** label `team` define o destino; escala de plantão e escalonamento; nunca mandar para canal sem dono. A skill gera regras e labels de roteamento, mas **só configura rotas e escalas** (Alertmanager, PagerDuty, Opsgenie, fornecedor) se o projeto já tiver essa ferramenta configurada.
10. **Higiene:** alertas por semana de plantão, % que gerou ação, tempo até reconhecer; revisão periódica para apagar alertas sem ação; após cada incidente, conferir se os alertas detectaram e ajustar.
11. **Deploy:** alerta de `error.type` novo após deploy; comparação canary vs estável.
12. **Testar:** testes unitários das regras (`promtool test rules` ou equivalente); simulação em staging; confirmar que a notificação chega.
13. **Idioma:** alertas e runbooks seguem o idioma do projeto; na dúvida, inglês.
14. **Anti-patterns:** page por CPU > 80%; alerta para cada log de erro; limites copiados sem dados; alerta sem runbook; flapping; um incidente gerando 20 alertas; alerta só num canal sem dono.
15. **Como aplicar:** dois modos. (1) **Como código (padrão):** provisioning de alerting do Grafana (`provisioning/alerting/`), Terraform (`grafana_rule_group`, `grafana_contact_point`, `grafana_notification_policy`) ou arquivos de regras do Prometheus/Mimir/Loki, aplicados pelo pipeline do projeto. (2) **API direta, com confirmação:** `scripts/grafana_apply.py` ou MCP do Grafana, sempre com dry-run antes. Detalhe das três formas de alerta no Grafana (gerenciado pelo Grafana, rodando no Prometheus/Mimir, provisioning) em `backends/prometheus-grafana.md`.
16. **Health checks e synthetic:** liveness (o processo está vivo; nunca checa dependências) vs readiness (pode receber tráfego) vs checagem de dependências; health checks não são alerta de page por si só; synthetic monitoring para disponibilidade vista de fora e serviços com pouco tráfego (ver `frontend-mobile.md`).

**Fora do escopo:** sintaxe de query por ferramenta (`backends/`); processo de incidente e postmortem (só um parágrafo de menção).

**Tamanho-alvo:** 250–300 linhas.

### 11.10 `references/dashboards.md`

**Objetivo:** dashboards que respondem perguntas concretas para um público definido, da visão geral até o trace. Lida nos modos `dashboard`, `plan` e `debug`.

**Conteúdo obrigatório:**
1. **Uma pergunta e um público por dashboard.** Tipos: visão geral do serviço (ponto de partida do plantão), SLO, componente/dependência (USE), debug, negócio, executivo. Hierarquia visão geral → componente → debug, com links entre os níveis.
2. **Dashboard padrão de serviço, obrigatório e idêntico para todos os serviços**, gerado a partir da `coverage.md`; dashboards específicos são complemento. De cima para baixo: status dos SLOs e budget restante; RED de entrada (taxa, taxa de erro por `error.type`, latência p50/p95/p99); RED das dependências de saída; saturação (CPU, memória, pools de conexão, atraso da fila); links para traces e logs. Deploys marcados em todos os gráficos.
3. **Regras de visualização:** percentis, nunca média; heatmap para distribuição de latência; erro como taxa, não contagem; unidade em todo painel; mesmo intervalo de tempo e cursor sincronizado; linha da meta do SLO; vermelho só para o que é ruim; top-k para limitar séries; evitar pizza, gauge com moderação.
4. **Variáveis de filtro:** `env`, `service`, `route`, `region`, com valores padrão; nunca "All" em variável de alta cardinalidade; nunca misturar ambientes no mesmo gráfico.
5. **Marcações:** deploys, mudanças de feature flag, incidentes.
6. **Navegação até o detalhe:** métrica → exemplar → trace → logs filtrados por `trace_id`, com links usando os nomes de `attributes.md`.
7. **Dashboards de negócio:** métricas de negócio junto das técnicas ("a queda de pedidos coincide com o aumento de erros?").
8. **Dashboard como código:** `templates/dashboard-spec.md` descreve os painéis de forma neutra; a skill gera o formato do backend em uso e versiona em `observability/dashboards/`; nada de editar só pela interface sem exportar. Grafana: seguir o formato que o projeto já usa (JSON, Grafonnet, Terraform, Foundation SDK); em projeto novo, **JSON simples carregado via provisioning**.
9. **Como aplicar:** os mesmos dois modos de `alerting.md` (como código pelo pipeline, ou `scripts/grafana_apply.py`/MCP do Grafana com dry-run e confirmação).
10. **Desempenho das queries:** recording rules para queries caras; intervalos razoáveis; evitar regex em labels de alta cardinalidade.
11. **Higiene:** dono e descrição em todo dashboard; cada painel diz o que observar ("se subir acima da linha, veja X"); no máximo ~15–20 painéis; apagar dashboards sem uso.
12. **Anti-patterns:** parede de 80 painéis; latência média; contagem sem taxa; dashboard de incidente nunca apagado; ambientes misturados; painel sem unidade.

**Fora do escopo:** sintaxe de query por ferramenta (`backends/`).

**Tamanho-alvo:** 200–250 linhas.

### 11.11 `references/collector.md`

**Objetivo:** OTel Collector como ponto central entre aplicações e backends: enriquecer, proteger, filtrar, amostrar e rotear. Lida nos modos `instrument`, `plan` e `audit`, e ao gerar o `otel-collector.yaml`.

**Conteúdo obrigatório:**
1. **Por que usar:** separa aplicação de backend; concentra retries, redação e controle de custo; envia para vários backends. **Quando não usar:** projetos pequenos; serverless com extensão do fornecedor.
2. **Topologias:** agente (por host/pod, DaemonSet ou sidecar), gateway (central), combinadas. **Tail sampling exige gateway** com `loadbalancing` exporter (spans do mesmo trace na mesma instância). **Padrão em projeto novo:** Kubernetes → agente em DaemonSet + gateway quando houver tail sampling; Docker/VM → um Collector por host; serverless → sem Collector ou extensão/layer do fornecedor.
3. **Distribuição:** começar com a **contrib** com versão fixada; recomendar build próprio com OCB quando segurança ou tamanho da imagem importarem. Evitar componentes alpha em produção.
4. **Anatomia:** receivers → processors → exporters, connectors e extensions, um pipeline por sinal. `templates/otel-collector.yaml` comentado linha a linha.
5. **Processors obrigatórios, nesta ordem:** `memory_limiter` primeiro; enriquecimento (`resourcedetection`, `k8sattributes`); filtro/redação/transformação; `batch` por último. Explicar por que a ordem importa.
6. **Receivers comuns:** `otlp` (gRPC 4317, HTTP 4318), `prometheus`, `filelog` (padrão da `logs.md`), `hostmetrics`, `kubeletstats`, `k8s_cluster`.
7. **Proteção de dados (segunda barreira):** `redaction`; `transform` com OTTL para apagar ou fazer hash de campos; redação de query string em URLs. Complementa a redação na origem (`logs.md`, `coverage.md`).
8. **Controle de custo:** `filter` para health checks e ruído; remover atributos de alta cardinalidade das métricas; `tail_sampling` com os padrões da `tracing.md`; `spanmetrics` **antes** da amostragem.
9. **Exporters:** `otlp`/`otlphttp`, `prometheusremotewrite`, `debug` (dev); fila de envio com retry; **fila persistente em disco** (`file_storage`).
10. **Monitorar o próprio Collector:** dados aceitos/recusados/descartados, tamanho da fila, falhas de exportação; extensão `health_check`; alerta quando estiver descartando dados.
11. **Segurança:** TLS entre agente e gateway; autenticação (`bearertokenauth`, mTLS); nunca expor 4317/4318 à internet; em dev, escutar em `localhost`, não `0.0.0.0`.
12. **Escala e recursos:** dimensionar memória casando com o `memory_limiter`; escalar o gateway na horizontal.
13. **Validar e testar:** `otelcol validate`; exporter `debug`; `docker-compose.observability.yaml`; config versionada em `observability/collector/`.

**Fora do escopo:** agentes de fornecedor (Datadog Agent etc.) em `backends/`; **Grafana Alloy** tratado em `backends/prometheus-grafana.md` como alternativa quando o projeto já usa a stack Grafana; OpenTelemetry Operator só mencionado.

**Tamanho-alvo:** 250–300 linhas.

### 11.12 `references/cost-and-cardinality.md`

**Objetivo:** estimar e controlar o custo da telemetria antes de virar surpresa na fatura, e corrigir explosões de cardinalidade. Lida nos modos `plan` (custo estimado), `audit` e `instrument`.

**Conteúdo obrigatório:**
1. **O que gera custo:** métricas → séries ativas; logs → GB ingeridos e retidos; traces → número e tamanho dos spans. Tabela dos modelos de cobrança (por host, por série, por GB, por evento), sem preços.
2. **Conta de cardinalidade** com exemplo resolvido: séries = produto dos valores distintos de cada atributo × instâncias (`service.instance.id`) × (buckets + 2) para histogramas (`_sum`, `_count`). Ex.: `http.server.request.duration` com 5 métodos × 30 rotas × 8 status × 16 × 20 pods ≈ 384 mil séries. **Churn:** cada deploy/restart cria séries novas.
3. **Orçamento:** padrão **até 1.000 séries por métrica e 10.000 séries ativas por serviço** (somando instâncias), configurável em `observability/budget.yaml` e verificado pelo `lint_metrics.py`; revisão no PR.
4. **Medir a cardinalidade atual:** páginas de uso do fornecedor, status do TSDB do Prometheus, métricas do Collector. Queries em `backends/`.
5. **Técnicas de redução** (mais baratas primeiro): remover atributos (Views no SDK, `transform` no Collector); agregar; reduzir buckets ou usar histogramas exponenciais; apagar métricas sem uso; recording rules; aumentar o intervalo de coleta.
6. **Volume de logs:** amostragem, nível por ambiente, remoção de campos, retenção em camadas (quente, fria, arquivo), deduplicação, nada de payloads. Detalhe em `logs.md`.
7. **Volume de traces:** amostragem (`tracing.md`), spans por trace, limite de tamanho de atributos.
8. **Retenção:** por sinal e ambiente (dev curto), compliance, downsampling para métricas de longo prazo.
9. **Estimar antes de adicionar:** `instrumentation-plan.md` tem a seção "Custo estimado" (séries novas e GB/dia por sinal novo).
10. **Ambientes:** dev/staging com mais amostragem e retenção menor; nunca enviar telemetria de dev para a conta de produção.
11. **Governança:** tag de time para atribuir custo; **alerta de explosão de cardinalidade** (salto de séries ativas) no conjunto padrão de alertas, como ticket; `lint_metrics.py` no CI.
12. **Métricas sem uso:** passo **opcional** do `audit`, só quando houver acesso ao backend (API ou MCP): listar métricas que nenhum dashboard ou alerta consulta.
13. **Anti-patterns:** `user_id` em label; debug logs em produção; 100% dos traces; métricas sem uso; histograma com 50 buckets; série por pod guardada para sempre.

**Fora do escopo:** preços por fornecedor (`backends/`); código de Views por linguagem (`languages/`).

**Tamanho-alvo:** 200–250 linhas.

### 11.13 `references/frontend-mobile.md`

**Objetivo:** observar a experiência real do usuário no navegador e no app, onde rede, dispositivo e privacidade mudam as regras. Lida nos modos `plan`, `instrument`, `slo` e `audit` quando o projeto tem frontend web ou app mobile.

**Conteúdo obrigatório:**
1. **O que muda em relação ao backend:** código no dispositivo do usuário, rede instável, relógio não confiável, amostragem decidida no cliente. **Tudo que vai para o cliente é público**: chave de ingestão só de escrita e com limite de taxa, ou envio via proxy.
2. **RUM na web:** Core Web Vitals — LCP (tempo até o maior elemento aparecer), INP (quanto a página demora a responder a cliques/toques), CLS (quanto o layout pula) — mais TTFB e FCP. **Padrão é o p75**, nunca a média. Segmentar por rota template, tipo de dispositivo, tipo de conexão e país (valores limitados).
3. **Erros no frontend:** erros JS, promises rejeitadas sem tratamento, falha ao carregar recursos, fetch com erro/timeout; **source maps enviados de forma privada**; agrupamento de erros iguais; ignorar ruído (extensões, bots, `ResizeObserver loop`).
4. **Trace frontend → backend:** `traceparent` no fetch/XHR **só para as próprias APIs**, nunca para terceiros; header liberado no CORS; spans de carregamento da página e de interação.
5. **Mobile:** sessões/usuários sem crash; ANR (Android); tempo de abertura a frio e a quente; frames perdidos; requisições de rede; buffer offline com envio em lote; versão do app e do sistema como atributos limitados; saúde por release; simbolização (dSYM no iOS, mapping do ProGuard/R8 no Android).
6. **Sessões, usuários e privacidade:** ID de sessão só em span/log, nunca em métrica; IDs anônimos; **consentimento (LGPD/GDPR) antes de iniciar o RUM**. Session replay tratado de forma breve: só por opt-in, **todos os inputs mascarados por padrão**, aviso de LGPD, sem guia de implementação.
7. **SLIs de frontend:** Core Web Vitals no p75 dentro dos limites "bons"; taxa de sessões sem crash; sucesso das chamadas de API do ponto de vista do cliente. Conexão com `slo.md`.
8. **Synthetic vs RUM:** complementares; synthetic para disponibilidade de fora e pouco tráfego, RUM para a experiência real.
9. **Ferramentas:** OTel para navegador, Android e Swift; fornecedores (Grafana Faro, Sentry, Datadog RUM, New Relic Browser, Firebase Crashlytics, Embrace); endpoint público do Collector com CORS e limites. **Respeitar o SDK que o projeto já usa.** **Padrão em web novo sem ferramenta:** OTel web para traces + biblioteca `web-vitals` para Core Web Vitals, enviando ao Collector; Grafana Faro ou Sentry como alternativa quando se quiser session replay ou agrupamento de erros pronto. Código em `languages/javascript-browser.md`, `swift-ios.md`, `kotlin-android.md`.
10. **Custo:** amostragem por sessão (sessão inteira ou nada); envio em lote e limite de envio.
11. **Dashboards:** por release/versão, por rota, por tipo de dispositivo.
12. **Anti-patterns:** média de Web Vitals; erros sem source maps; URL completa com query ou PII como atributo; replay sem máscara; `traceparent` para terceiros; chave de leitura no cliente.

**Fora do escopo:** otimizar performance (bundle, imagens, renderização). Esta reference mede, não otimiza.

**Tamanho-alvo:** 200–250 linhas.

### 11.14 `references/async-and-batch.md`

**Objetivo:** observar o que não tem requisição e resposta (filas, workers, cron, batch, pipelines de dados, ML), onde a falha costuma ser silenciosa. Lida nos modos `plan`, `instrument`, `slo`, `alerts` e `audit` quando a `coverage.md` encontrar pontos assíncronos.

**Conteúdo obrigatório:**
1. **O que muda:** latência = espera na fila + processamento; falha aparece com atraso; "não aconteceu" não gera erro.
2. **Filas e streams** (Kafka, RabbitMQ, SQS, Pub/Sub, NATS, Redis Streams): producer (taxa de publicação, erros, duração); consumer (duração, erros, vazão, reentregas, tamanho e taxa da DLQ, rebalanceamentos); **atraso do consumo pela idade da mensagem mais antiga** (em tempo), não pelo número de mensagens; nomes da semconv de mensageria.
3. **Propagação pela mensagem:** injetar nos headers ao publicar, extrair ao consumir; consumer filho do producer vs link; lote = span com links para cada mensagem; broker sem headers = envelope no payload; bibliotecas que descartam headers.
4. **Latência de ponta a ponta** (publicação → fim do processamento, pelo timestamp da mensagem) em histograma. **SLI principal de sistemas assíncronos, junto com a idade da mensagem mais antiga.**
5. **Retries, DLQ e idempotência:** tentativa como atributo; mensagens envenenadas; alerta de DLQ (`alerting.md`); acompanhar o reprocessamento; detectar processamento duplicado.
6. **Cron e jobs agendados:** padrão = gauge com o **horário do último sucesso** + alerta quando `agora - último sucesso > intervalo × N`; serviço externo de heartbeat (Healthchecks.io, Cronitor) só quando o job não alcança o backend de métricas. Duração e resultado por execução; sobreposições e execuções perdidas; trace novo por execução.
7. **Batch e pipelines de dados:** SLIs de freshness, completude e correção; span por etapa; counters de registros processados/com falha. **Armadilha:** processos curtos precisam enviar a telemetria antes de sair (`forceFlush`/`shutdown`).
8. **Orquestradores** (Airflow, Temporal, Step Functions, Argo): métricas nativas, span por tarefa, workflows longos com traces ligados por links.
9. **ML:** jobs de treino (duração, falhas, recursos); serving como serviço comum; drift como métrica (distribuição de predições, estatísticas de features); versão do modelo como atributo; qualidade que depende do resultado real que chega depois.
10. **Serverless e funções curtas:** flush ao final, cold start, concorrência e throttling.
11. **Na matriz de cobertura:** consumer e cron são inbound; producer é outbound.
12. **Anti-patterns:** só tamanho da fila sem idade; job que não rodou sem alerta; spans de consumer soltos; processo que perde telemetria ao sair; DLQ sem alerta; batch acompanhado só por logs de sucesso.

**Fora do escopo:** LLM e agentes (`llm.md`); tuning de brokers; ferramentas de MLOps.

**Tamanho-alvo:** 250–300 linhas.

### 11.15 `references/llm.md`

**Objetivo:** observar features com LLM e agentes: desempenho, custo, confiabilidade do provedor e qualidade das respostas, sem vazar dados. Lida em qualquer modo quando a `coverage.md` encontrar chamadas a provedores de LLM.

**Conteúdo obrigatório:**
1. **Métricas:** tempo até o primeiro token e tempo total; tokens de entrada e saída; custo estimado; acerto de cache (de prompt e semântico); semconv `gen_ai.*` (`gen_ai.client.operation.duration`, `gen_ai.client.token.usage`).
2. **Confiabilidade do provedor:** 429 e limites de taxa, timeouts, erros por provedor e modelo, fallback entre modelos/provedores como métrica própria (ver `errors.md`).
3. **Traces de agente:** span por chamada de modelo, tool call e etapa do agente; sucesso das tool calls; número de passos por execução; loops.
4. **Qualidade:** feedback do usuário, notas de avaliação (evals online/offline), recusas, respostas vazias ou truncadas, como métricas de negócio com versão do modelo e do prompt como atributos limitados.
5. **Privacidade:** prompt e resposta **só com opt-in**, com redação de PII; retenção curta; nunca em métrica.
6. **Custo:** custo por requisição, por feature e por tenant (este último só em span/log, nunca em métrica); alertas de gasto anormal.
7. **SLIs:** latência até o primeiro token, taxa de sucesso, qualidade mínima.
8. **Anti-patterns:** logar prompt completo por padrão; custo sem atribuição; só latência total em streaming; ignorar 429 do provedor; versão do prompt fora da telemetria.

**Tamanho-alvo:** 150–200 linhas.

### 11.16 `references/anti-patterns.md`

**Objetivo:** catálogo único de anti-patterns, usado pelo modo `audit` como checklist. **Fonte única**: as outras references só citam os IDs.

**Formato de cada entrada:** ID estável (ex.: `MET-01`); título; severidade; **como detectar** (sinais no código e na config, neutros; padrões por linguagem em `languages/`); por que é ruim (1–2 linhas); **correção** com exemplo ruim → bom; reference de origem.

**Severidade:**

| Nível | Critério |
|---|---|
| crítico | vaza PII ou segredo, perde dados ou explode custo/cardinalidade |
| alto | esconde falhas (erro que não aparece, trace quebrado, alerta que não dispara) ou acorda alguém sem motivo |
| médio | atrapalha a investigação ou o SLO (média em vez de percentil, sem correlação) |
| baixo | higiene e convenção (nome fora da semconv, painel sem unidade) |

**Categorias e entradas:**
- **MET:** alta cardinalidade em labels; buckets em ms com unidade `s`; latência média; Summary; `_total` duplicado à mão; métrica renomeada sem migração; temporality errada para o backend.
- **ATR:** path cru em `http.route`; `error.type` aberto; nomes inconsistentes entre serviços; atributo próprio que duplica a semconv.
- **ERR:** 4xx contado como erro do servidor; erro de negócio consumindo budget; logar e relançar em cada camada; `catch` vazio; retries escondendo falhas; GraphQL `200` com `errors[]` contado como sucesso.
- **LOG:** mensagem com variáveis interpoladas; log multilinha; PII ou segredo; DEBUG em produção; contar com logs; mesmo evento em várias linhas.
- **TRC:** nome de span com alta cardinalidade; propagação quebrada (fila, async, proxy); processor síncrono em produção; 100% dos traces sem amostragem; `spanmetrics` depois da amostragem; confiar no `traceparent` da internet; mandar `traceparent` para terceiros.
- **SLO:** SLO de CPU; meta de 100%; SLOs demais; limite de latência fora de fronteira de bucket; meta sem dados históricos.
- **MET (cliente Prometheus):** counter sem `_total`; unidade fora da base no nome (`_ms`).
- **ALR:** page por causa (CPU > 80%); alerta sem runbook ou sem dono; flapping; sem volume mínimo de tráfego; um incidente gerando dezenas de alertas; job que não rodou sem alerta de ausência; webhook legado do Teams (Office 365 Connector); page enviado só para chat; serviço sem alerta de ausência.
- **DSH:** mais de 20 painéis; ambientes misturados; painel sem unidade; contagem sem taxa; edição só pela interface.
- **COL:** sem `memory_limiter` ou fora da ordem; portas 4317/4318 expostas; sem fila persistente; componente alpha em produção; tail sampling sem `loadbalancing`.
- **CST:** métrica sem uso; histograma com 50 buckets; dev enviando para a conta de produção; sem orçamento de cardinalidade.
- **FE:** média de Web Vitals; erros sem source maps; replay sem máscara; chave de leitura no cliente.
- **ASY:** só tamanho da fila; processo curto sem flush; DLQ sem alerta; consumer sem ligação com o producer.
- **LLM:** prompt logado por padrão; custo sem atribuição; 429 do provedor ignorado.

**Relatório de audit:** salvo em `observability/audits/AAAA-MM-DD.md` no projeto do usuário. Resumo no topo (contagem por severidade + 3 correções mais urgentes); tabela agrupada por severidade com ID, `arquivo:linha`, descrição curta e correção; matriz de cobertura com as lacunas.

**Tamanho-alvo:** 350–450 linhas (catálogo, lido por categoria).

### 11.17 `references/languages/*.md`

**Objetivo:** concentrar todo o código específico de linguagem; o SKILL.md e as outras references ficam neutros, e a skill só lê o arquivo da linguagem detectada.

**Template fixo (mesmas seções, mesma ordem, em todos os arquivos):**
0. **Cabeçalho:** versões do SDK cobertas, data de verificação, links para a documentação oficial. **Se a versão instalada no projeto for diferente, a skill confere a documentação atual ou o changelog do pacote antes de escrever código.**
1. **Detectar:** manifestos e frameworks; instrumentação existente (Micrometer, cliente Prometheus, `dd-trace`, Sentry…); **padrões para achar os pontos de entrada e saída no código** (registro de rotas, clientes HTTP, drivers de banco, clientes de fila, SDKs de LLM), alimentando a `coverage.md`.
2. **Setup:** instrumentação sem mudar código (Java agent, `opentelemetry-instrument`, `--import` no Node, auto-instrumentação .NET, eBPF em Go) vs setup no código; **configuração por variáveis de ambiente padrão** (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_TRACES_SAMPLER`…) antes de configurar no código.
3. **Resource attributes:** `service.*`, `deployment.environment.name`.
4. **Auto-instrumentação:** tabela tipo (servidor HTTP, cliente HTTP, banco, fila, gRPC, LLM) → biblioteca → o que cobre e o que não cobre.
5. **Métricas:** counter, histogram com buckets da semconv, up-down counter, gauge observável; Views; temporality.
6. **Traces:** criar span, atributos, status, exceções, tipos; injetar/extrair contexto à mão (fila); **como o contexto atravessa as construções assíncronas da linguagem**.
7. **Logs:** logger recomendado, JSON, bridge/appender com `trace_id`, redação.
8. **Erros:** handler global, middleware de erro do framework, exceção → `error.type`, classificação da `errors.md` aplicada.
9. **Convivência com o que já existe:** ponte Micrometer → OTel, cliente Prometheus em paralelo; **não instrumentar duas vezes** quando já há agent de fornecedor.
10. **Desligar com segurança:** hooks de shutdown e `forceFlush`.
11. **Testes:** exporters em memória e assertions para métricas, spans e logs.
12. **Armadilhas da linguagem.**
13. **Verificar localmente:** exporter de console ou `docker-compose.observability.yaml`.

**Exemplos:** curtos, completos, prontos para copiar, **sempre no mesmo domínio ("serviço de checkout")** para os arquivos serem comparáveis.

**Arquivos, frameworks e armadilhas:**

| Arquivo | Frameworks foco | Armadilhas |
|---|---|---|
| `python.md` | FastAPI, Django, Flask, Celery | servidores com fork (gunicorn/uWSGI) inicializam o SDK depois do fork; contextvars com threads; asyncio |
| `go.md` | net/http, gin/echo, gRPC, database/sql | sem auto-instrumentação no processo (`otelhttp`/`otelgrpc` ou eBPF); `context.Context` em toda chamada; goroutine sem `ctx` perde o trace |
| `java-kotlin.md` | Spring Boot, Quarkus, Micrometer | Java agent vs starter; MDC; virtual threads; coroutines no Kotlin; ponte Micrometer Tracing |
| `node-typescript.md` | Express, Fastify, NestJS | SDK inicia antes de qualquer import (`--import`/`--require`); ESM vs CJS; bundlers; AsyncLocalStorage |
| `dotnet.md` | ASP.NET Core, workers | APIs nativas com outros nomes (`Activity` = span, `ActivitySource`, `Meter`); `ILogger` |
| `rust.md` | axum, tonic, tokio | `tracing` + `tracing-opentelemetry`; contexto em tasks do tokio |
| `ruby.md` | Rails, Sidekiq | Puma com fork: inicializar depois do fork |
| `php.md` | Laravel, Symfony | processo curto por requisição; extensão `opentelemetry`; Collector local |
| `elixir.md` | Phoenix, Ecto, Oban | contexto por processo; ponte com `:telemetry` |
| `javascript-browser.md` | SPA, Next.js no cliente | `web-vitals`; contexto assíncrono no navegador; CORS (`frontend-mobile.md`) |
| `swift-ios.md` | SwiftUI, URLSession | buffer offline; dSYM |
| `kotlin-android.md` | Compose, OkHttp | ANR; mapping do R8 |

**Profundidade:** todos os 12 arquivos completos; prioridade de revisão nos evals para Python, Go, Java/Kotlin e Node.

**Tamanho-alvo:** 200–300 linhas por arquivo.

### 11.18 `references/backends/*.md`

**Objetivo:** concentrar o que é específico de fornecedor (envio, modelo de dados, queries, SLO, alertas, dashboards). A skill só lê o arquivo do backend detectado.

**Template fixo:**
0. **Cabeçalho:** data de verificação e links para a documentação.
1. **Detectar:** dependências, variáveis de ambiente e arquivos de config que indicam o backend.
2. **Envio:** OTLP nativo (endpoint, autenticação); exporter no Collector; agente do fornecedor vs OTel e o que manter em OTel para não ficar preso ao fornecedor.
3. **Peculiaridades do modelo de dados:** tradução de nomes de métricas; temporality esperada; suporte a histogramas exponenciais/nativos; resource attributes → labels; correlação logs ↔ traces.
4. **Receitas de query** — as **mesmas ~10 perguntas** em todos os backends: taxa de requisições; taxa de erro por `error.type`; p95/p99 a partir do histograma; SLI; burn rate; rotas mais lentas; cardinalidade por métrica; logs de um `trace_id`; traces por atributo; exemplar → trace.
5. **SLO e alertas:** função nativa de SLO e tradução do `slo.yaml`; formato das regras; **como aplicar** (como código e, quando houver, por API).
6. **Dashboards:** formato e ferramentas de dashboard como código.
7. **Custo e uso:** onde ver consumo e cardinalidade; modelo de cobrança (sem preços).
8. **Limites e armadilhas.**

**Arquivos:**

| Arquivo | Escopo |
|---|---|
| `prometheus-grafana.md` | Prometheus, Mimir, Loki, Tempo, Pyroscope e Grafana; PromQL, LogQL, TraceQL; **três formas de alerta no Grafana** (gerenciado pelo Grafana, rodando no Prometheus/Mimir, provisioning); Sloth e Pyrra; **Grafana Alloy** como alternativa ao Collector; `grafana_apply.py`/MCP; nota sobre VictoriaMetrics |
| `datadog.md` | OTLP vs Datadog Agent, `dd-trace` e coexistência, temporality delta, monitors e SLOs |
| `new-relic.md` | OTLP nativo, NRQL, preferência por delta |
| `honeycomb.md` | wide events, colunas de alta cardinalidade, SLOs por eventos |
| `elastic.md` | Elastic APM vs OTLP, ES\|QL e KQL |
| `aws-cloudwatch.md` | CloudWatch + X-Ray, ADOT, EMF, Application Signals |
| `google-cloud.md` | Cloud Monitoring, Trace e Logging; Managed Prometheus |
| `azure-monitor.md` | Application Insights, distro OTel da Azure, KQL |
| `sentry.md` | erros e performance; convivência com OTel; frontend e mobile |

**Profundidade:** `prometheus-grafana.md` completo (250–350 linhas); os demais com o template inteiro e menos receitas (100–150 linhas).

**Aplicar por API:** na v1, só o Grafana (`grafana_apply.py`/MCP). Os demais usam **Terraform** como caminho padrão de "como código".

## 12. Especificação dos templates

Templates são modelos: a skill copia para o projeto do usuário (pasta definida na seção 3) e preenche; nunca edita o template.

| Template | Conteúdo |
|---|---|
| `instrumentation-plan.md` | contexto (serviço, stack, backend, ambiente); perguntas de operação; jornadas críticas; link para `coverage.md`; sinais por ponto; atributos novos; **Erros** (tabela de classificação); **Custo estimado** (séries e GB/dia); SLOs, alertas e dashboards propostos; passos de implementação em ordem; como verificar; decisões pendentes |
| `coverage.md` | matriz pronta: linhas de entrada e saída × métrica / span / propagação / log correlacionado / classificação de erro / SLO / alerta; legenda ✅ ⚠️ ❌; exemplo preenchido |
| `slo.yaml` | OpenSLO (`openslo/v1`, `kind: SLO`): indicador de proporção (bons/total) com placeholders de query; janela móvel de 28 dias; meta; dono; jornada; runbook. **SLO provisório marcado por annotation** `observability/provisional: "true"` |
| `alert-rules.yaml` | formato Prometheus: burn rate rápido e lento (page) e lento (ticket) com volume mínimo de tráfego; watchdog; ausência de telemetria; cron sem sucesso; DLQ; explosão de cardinalidade. Labels `severity`/`team`/`service`/`env`; anotações `summary`/`description`/`runbook_url`/`dashboard_url`; comentário neutro descrevendo cada alerta |
| `alert-rules.test.yaml` | testes `promtool test rules`: "dispara" e "não dispara", incluindo pouco tráfego |
| `runbook.md` | alerta, severidade, dono, SLO; o que significa; impacto; primeiras checagens com links; hipóteses comuns → ação; mitigação; escalonamento; histórico; data da última revisão |
| `dashboard-spec.md` | painel neutro: pergunta, sinal, métrica, agregação, atributos, tipo de gráfico, unidade, limites, "o que observar", links. Inclui o **dashboard padrão de serviço preenchido** |
| `otel-collector.yaml` | **agente**, comentado linha a linha: OTLP só em localhost, `filelog`, `hostmetrics`; processors na ordem da `collector.md`; `spanmetrics`; fila persistente; `debug` |
| `otel-collector-gateway.yaml` | **gateway**: `loadbalancing` + `tail_sampling` com as políticas padrão da `tracing.md`, TLS e autenticação |
| `docker-compose.observability.yaml` | padrão: imagem única **`grafana/otel-lgtm`** (Collector, Prometheus, Tempo, Loki, Grafana já configurados); alternativa com containers separados **comentada no mesmo arquivo**; portas só em `127.0.0.1` |
| `attributes.yaml` | catálogo inicial: atributos da semconv mais usados, onde podem ir (métrica/span/log), valores permitidos |
| `budget.yaml` | 1.000 séries por métrica, 10.000 por serviço, exceções por métrica |
| `audit-report.md` | resumo (contagem por severidade + top 3); tabela ID / severidade / `arquivo:linha` / correção; matriz de lacunas |

## 13. Especificação do `SKILL.md`

**Objetivo:** ponto de entrada da skill: o que sempre fazer, em que ordem e qual reference ler em cada momento. **~300 linhas, máximo 400.**

**Frontmatter — `description` aprovada:**

> Projeta, instrumenta, audita e opera observabilidade em qualquer linguagem e backend com OpenTelemetry: métricas, logs, traces, SLOs, alertas, dashboards e OTel Collector. Use sempre que o usuário falar em observabilidade, monitoramento, métricas, telemetria, tracing, spans, logs estruturados, SLI/SLO/error budget, burn rate, alertas, on-call, runbook, dashboards, cardinalidade, latência p99, health check, APM, RUM, Prometheus, Grafana, Datadog, New Relic, Honeycomb, Jaeger, Tempo, Loki ou CloudWatch, ou pedir para instrumentar código, entender por que algo não aparece no Grafana ou saber se um serviço está saudável, mesmo sem dizer "observabilidade". Não use para depurar bug sem relação com telemetria, métricas do Vercel com `@vercel/functions` ou gráficos de relatório de negócio.

**Seções, nesta ordem:**
1. **Princípio central** (3–4 linhas): instrumentar para responder perguntas; todo sinal tem pergunta, custo e dono.
2. **Regras inegociáveis** (~12, cada uma com um *porquê* de uma linha): semconv do OTel; respeitar fornecedor e instrumentação existentes; nada de alta cardinalidade em métricas; erros classificados por protocolo e lado; SLO a partir da jornada; todo page com dono, runbook e ação; PII redigida na origem; custo estimado antes de adicionar sinal; **conferir que o sinal sai de verdade**; artefatos em `observability/` no projeto, templates nunca editados; **confirmar antes de aplicar em sistema externo**; conferir a documentação quando a versão do SDK diferir da reference.
3. **Fluxo padrão** (seção 6 deste prompt), cada passo com a reference a ler.
4. **Detecção de stack:** checklist curto, terminando em "leia `languages/<x>.md` e `backends/<y>.md`".
5. **Modos** (`plan`, `instrument`, `audit`, `slo`, `alerts`, `dashboard`, `debug`): pedidos típicos, passos, references, entrega e **checklist final de 4–6 itens**.
   - **Pedido vago** ("melhora a observabilidade daqui"): sem telemetria → `plan` e implementa em seguida; com telemetria → começa pelo `audit`.
   - **Modo `debug`:** método fixo — partir do SLO/dashboard padrão do serviço → recortar por atributo (`http.route`, `error.type`, versão, região) → comparar com deploys e mudanças de feature flag → exemplar → trace → logs pelo `trace_id` → USE das dependências. Hipóteses explícitas, cada uma com o sinal que confirma ou descarta.
   - **Plano antes do código:** mudança pequena (1–2 arquivos) vai direto; mudança maior mostra antes um `instrumentation-plan.md` curto e implementa na mesma resposta, a menos que o usuário tenha pedido só o plano.
6. **Mapa das references:** tabela "situação → leia" (ex.: "achou uma fila" → `async-and-batch.md`; "vai criar métrica" → `metrics.md` + `attributes.md`; "audit" → `anti-patterns.md`; "chamada a LLM" → `llm.md`).
7. **Onde salvar:** regra da pasta do projeto (seção 3), resumida, com a lista de artefatos.
8. **Formato da resposta final:** arquivos criados/alterados; como verificar; decisões pendentes; no `audit`, o resumo do relatório.
9. **Quando não usar:** skills alternativas (seção 7).
