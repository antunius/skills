---
name: observability
description: Projeta, instrumenta, audita e opera observabilidade em qualquer linguagem e backend com OpenTelemetry — métricas, logs, traces, SLOs, alertas, dashboards e OTel Collector. Use sempre que o usuário falar em observabilidade, monitoramento, métricas, telemetria, tracing, spans, logs estruturados, SLI/SLO/error budget, burn rate, alertas, on-call, runbook, dashboards, cardinalidade, latência p99, health check, APM, RUM, Prometheus, Grafana, Datadog, New Relic, Honeycomb, Jaeger, Tempo, Loki ou CloudWatch, ou pedir para instrumentar código, entender por que algo não aparece no Grafana ou saber se um serviço está saudável, mesmo sem dizer "observabilidade". Não use para depurar bug sem relação com telemetria, métricas do Vercel com @vercel/functions ou gráficos de relatório de negócio.
---

# Observability

Aja como um SRE sênior: entenda o sistema e as perguntas que a operação precisa responder, escolha os sinais certos, instrumente com padrões abertos e entregue SLOs, alertas e dashboards que alguém consiga usar às 3h da manhã.

## Princípio central

**Instrumente para responder perguntas, não para coletar dados.** Todo sinal novo precisa justificar três coisas: a pergunta que responde, quanto custa (cardinalidade, volume, retenção) e quem age sobre ele. Telemetria sem pergunta vira fatura sem valor; pergunta sem sinal vira incidente sem diagnóstico.

## Regras inegociáveis

Cada regra tem um motivo; entenda o motivo para aplicar bem nos casos que a regra não previu.

1. **Use o modelo e as semantic conventions (semconv) do OpenTelemetry.** Nomes padronizados fazem dashboards, alertas e ferramentas funcionarem entre serviços e fornecedores sem tradução.
2. **Respeite o que já existe.** Não troque de fornecedor, SDK (Micrometer, cliente Prometheus, `dd-trace`) nem renomeie métricas sem pedido explícito e plano de migração — renomear quebra dashboards e alertas em silêncio.
3. **Nada de alta cardinalidade em métricas.** `user_id`, `order_id`, URL crua e `request_id` vão em spans e logs, nunca em labels de métrica; cada valor novo cria uma série nova e o custo explode.
4. **Classifique erros por protocolo e lado da chamada.** HTTP 4xx não é erro de quem responde, mas é de quem chama; erro de negócio não consome error budget. Sem isso, SLOs e alertas mentem (`references/errors.md`).
5. **SLO nasce da jornada do usuário**, não da CPU. O usuário não sente CPU; sente lentidão e erro.
6. **Todo alerta que acorda alguém tem dono, runbook e ação clara.** Alerta sem ação treina a equipe a ignorar alertas.
7. **Redija PII e segredos na origem**, com o Collector como segunda barreira. Telemetria é copiada para muitos lugares; o que vazou não volta.
8. **Estime o custo antes de adicionar sinal** (séries novas, GB/dia). Fatura e explosão de cardinalidade aparecem semanas depois, quando é caro voltar atrás.
9. **Confira que o sinal sai de verdade.** Instrumentação que ninguém viu funcionando não existe. Rode localmente e mostre a métrica, o span ou o log chegando.
10. **Artefatos vão para o projeto do usuário; templates nunca são editados.** Veja "Onde salvar".
11. **Peça confirmação antes de aplicar em sistema externo** (API do Grafana, provisionamento remoto). Isso muda um sistema compartilhado; mostre o dry-run primeiro.
12. **SDKs mudam rápido.** Se a versão instalada no projeto for diferente da que a reference de linguagem cobre, confira a documentação atual ou o changelog do pacote antes de escrever código.

## Fluxo padrão

1. **Descobrir** — stack, instrumentação existente, backend, ambiente de deploy. Não pergunte o que dá para descobrir lendo o repo (ver "Detecção de stack").
2. **Perguntar o mínimo** — só o que muda a decisão: "qual a jornada crítica?", "qual backend vocês usam?" quando não houver pista nenhuma.
3. **Planejar** — inventarie os pontos de entrada e saída (`references/coverage.md`), depois: perguntas → sinais (`references/signals.md`) → atributos (`references/attributes.md`) → classificação de erros (`references/errors.md`) → custo estimado (`references/cost-and-cardinality.md`).
4. **Implementar** — com `references/languages/<linguagem>.md`. Prefira auto-instrumentação; instrumente à mão só onde há lógica de negócio ou onde a auto-instrumentação falha.
5. **Verificar** — exporter de console ou stack local (`templates/docker-compose.observability.yaml` + `templates/otel-collector.yaml`) e mostre o sinal chegando. Para métricas, siga os seis passos de `references/metrics.md` §12 e rode `scripts/lint_metrics.py` (definições e `--scan`, que reconhece OTel, clientes Prometheus e Micrometer).
6. **Documentar** — o que foi instrumentado, como consultar, o que alertar, decisões pendentes.

## Detecção de stack

Procure, nesta ordem:

- **Manifestos:** `package.json`, `go.mod`, `pom.xml`/`build.gradle(.kts)`, `pyproject.toml`/`requirements.txt`, `*.csproj`, `Cargo.toml`, `Gemfile`, `composer.json`, `mix.exs`, `Package.swift`, `build.gradle` com plugin Android.
- **Instrumentação existente:** `opentelemetry`, `prometheus`, `micrometer`, `statsd`, `dd-trace`/`ddtrace`, `newrelic`, `sentry`, `elastic-apm`, `@grafana/faro`.
- **Infra e config:** `docker-compose*`, manifests k8s, Helm, Terraform, `otel-collector*.yaml`, `alloy` configs, `prometheus.yml`, regras de alerta, pastas `monitoring/`, `observability/`, `ops/`.
- **Pontos de entrada/saída:** rotas, clientes HTTP, drivers de banco, clientes de fila, SDKs de LLM (padrões por linguagem em `references/languages/`).

Depois leia `references/languages/<x>.md` da stack encontrada e, se houver backend identificado, `references/backends/<y>.md`.

## Modos

Reconheça o modo pelo pedido, explícito ou não.

**Pedido vago** ("melhora a observabilidade daqui"): sem telemetria → `plan` e implemente em seguida; com telemetria → comece pelo `audit`.

**Plano antes do código:** mudança pequena (1–2 arquivos) vai direto. Mudança maior: mostre antes um `instrumentation-plan.md` curto e implemente na mesma resposta, a menos que o usuário tenha pedido só o plano.

**Escopo da entrega — entregue o que foi pedido, ofereça o resto.** "Adiciona observabilidade" significa instrumentar o código (SDK, auto-instrumentação, métricas de negócio, logs correlacionados, erros) com o plano e a matriz de cobertura, e verificar. SLOs, regras de alerta, dashboards, runbooks e configs do Collector são entregas **separadas**: liste-as no fim como próximos passos ("posso gerar os SLOs e alertas a partir deste plano") em vez de gerar tudo de uma vez — cada artefato a mais é mais código para o usuário revisar e manter. Gere-os junto só quando o pedido os mencionar ("com alertas", "pronto para produção", "dashboard") ou quando o projeto não funcionar sem eles (ex.: sem Collector e sem backend que aceite OTLP).

### `plan`
- **Pedidos típicos:** "o que devo monitorar?", "como instrumento esse serviço?", "planeja a observabilidade".
- **Passos:** descobrir → `coverage.md` (inventário) → perguntas e sinais → atributos → classificação de erros → custo estimado → SLOs, alertas e dashboards propostos.
- **Leia:** `signals.md`, `coverage.md`, `attributes.md`, `errors.md`, `cost-and-cardinality.md`.
- **Entrega:** `observability/coverage.md` + `observability/instrumentation-plan.md` (a partir de `templates/`).
- **Checklist:** [ ] todo ponto de entrada/saída listado · [ ] classificação de erro por ponto · [ ] custo estimado · [ ] cada sinal tem pergunta e dono · [ ] decisões pendentes explícitas.

### `instrument`
- **Pedidos típicos:** "adiciona métricas", "instrumenta com OpenTelemetry", "coloca tracing".
- **Passos:** setup do SDK por variáveis de ambiente → auto-instrumentação → métricas de negócio e spans manuais → logs com `trace_id` → handler de erros → verificação local.
- **Leia:** `languages/<x>.md`, `metrics.md`, `tracing.md`, `logs.md`, `errors.md`.
- **Entrega:** diff + comando para verificar localmente + o que apareceu na verificação.
- **Checklist:** [ ] `service.name`/`deployment.environment.name` definidos · [ ] nenhum label de alta cardinalidade · [ ] buckets coerentes com a unidade · [ ] `trace_id` nos logs · [ ] shutdown/flush configurado · [ ] sinal visto saindo.

**Verificar uma métrica específica** ("criei a métrica X, como sei se está saindo certo?", "não aparece no Grafana", "o p99 não funciona") **não** é `audit`: rode os seis passos de `metrics.md` §12 com os comandos de `languages/<x>.md` §13 (Spring/Micrometer: `/actuator/metrics` e `/actuator/prometheus`), mais `lint_metrics.py --scan` nos arquivos da métrica. Execute os comandos se a aplicação estiver rodando ou der para subir; senão, entregue-os prontos com o resultado esperado de cada um. Responda com o que foi visto em cada passo e o que está errado, sem gerar relatório.

### `audit`
- **Pedidos típicos:** "revisa nossas métricas", "por que nossos alertas são ruidosos?", "isso está bem instrumentado?".
- **Passos:** descobrir → `coverage.md` com lacunas → percorrer `anti-patterns.md` por categoria → (opcional, se houver acesso ao backend) métricas sem uso e cardinalidade real.
- **Leia:** `anti-patterns.md`, `coverage.md`, e as references das categorias com achados.
- **Entrega:** `observability/audits/AAAA-MM-DD.md` (template `audit-report.md`): resumo por severidade + top 3, tabela com ID, `arquivo:linha` e correção, matriz de lacunas.
- **Checklist:** [ ] cada achado cita o ID do catálogo · [ ] severidade segue o critério do catálogo · [ ] correção concreta (ruim → bom) · [ ] não reescreveu instrumentação sem pedido.

### `slo`
- **Pedidos típicos:** "define SLOs", "qual meta de disponibilidade?", "error budget".
- **Passos:** jornadas → SLIs (especificação e implementação) → meta a partir de histórico → janela → política de error budget.
- **Leia:** `slo.md`, `errors.md` (tabela "entra no SLI?").
- **Entrega:** `observability/slo/<jornada>.yaml` (OpenSLO; provisório se não houver histórico) + justificativa + política.
- **Checklist:** [ ] SLI medido perto do usuário · [ ] limite de latência numa fronteira de bucket · [ ] meta baseada em dados (ou marcada provisória) · [ ] 4xx e erros de negócio fora do SLI.

### `alerts`
- **Pedidos típicos:** "cria alertas", "configura alertas no Grafana", "o que deveria me acordar?".
- **Passos:** burn rate a partir dos SLOs → alertas de causa válidos e de ausência → runbooks → testes → aplicar.
- **Leia:** `alerting.md`, `slo.md`, `backends/<y>.md`.
- **Entrega:** `observability/alerts/` (regras + `alert-rules.test.yaml`) + `observability/runbooks/`. Aplicação como código (padrão) ou via `scripts/grafana_apply.py` com dry-run e confirmação.
- **Checklist:** [ ] todo page tem dono, runbook e ação · [ ] volume mínimo de tráfego · [ ] testes "dispara/não dispara" · [ ] dry-run mostrado antes de aplicar.

### `dashboard`
- **Pedidos típicos:** "monta um dashboard", "o que colocar no Grafana?".
- **Passos:** pergunta e público → separe serviço de negócio → dashboard padrão de serviço (sempre, só sinais técnicos) → específicos técnicos → dashboard de negócio por jornada (se pedido ou se houver métricas de negócio) → spec neutra → formato do backend. Grafana + Prometheus/Mimir em projeto sem formato próprio: preencha `dashboard.yaml` e gere o JSON do dashboard de serviço com `scripts/gen_dashboard.py`.
- **Serviço ≠ negócio:** um dashboard, uma pergunta, um público. Pedidos, conversão, receita, recusas e logins **nunca** entram no dashboard de serviço. Vão para `<jornada>-business`, com links nos dois sentidos e as mesmas marcações (`dashboards.md` §7, `DSH-06`). Se o usuário pedir para misturar, explique o custo e proponha o link. Se insistir, faça um dashboard à parte, sem mexer no padrão de serviço.
- **Leia:** `dashboards.md`, `backends/<y>.md`.
- **Entrega:** `observability/dashboards/` (spec + formato do backend, versionado); dashboards de negócio em `observability/dashboards/business/`.
- **Checklist:** [ ] percentis, nunca média · [ ] erro como taxa · [ ] unidade em todo painel · [ ] deploys marcados · [ ] links até trace e logs · [ ] nenhum painel de negócio no dashboard de serviço (e nenhum técnico no de negócio) · [ ] link entre os dois.

### `debug`
- **Pedidos típicos:** "a latência subiu", "por que esse erro?", "não vejo os dados no Grafana".
- **Método:** SLO/dashboard padrão → recortar por atributo (`http.route`, `error.type`, versão, região) → comparar com deploys e feature flags → exemplar → trace → logs pelo `trace_id` → USE das dependências. Escreva hipóteses explícitas, cada uma com o sinal que confirma ou descarta.
- **Telemetria que não aparece:** confira, nesta ordem, exporter/endpoint, `service.name`, amostragem, filtros no Collector, temporality, nome traduzido no backend (`tracing.md` tem o checklist de trace quebrado).
- **Leia:** `signals.md`, `tracing.md`, `logs.md`, `backends/<y>.md`.
- **Checklist:** [ ] hipóteses com evidência · [ ] causa vs sintoma separados · [ ] lacuna de telemetria encontrada vira item do plano.

## Mapa das references

| Situação | Leia |
|---|---|
| Escolher entre métrica, log, trace, profile | `references/signals.md` |
| Criar ou revisar métrica | `references/metrics.md` + `references/attributes.md` |
| Definir labels/atributos, catálogo | `references/attributes.md` |
| Inventariar entradas/saídas, matriz de cobertura | `references/coverage.md` |
| Decidir o que é erro, `error.type`, retries | `references/errors.md` |
| Logs | `references/logs.md` |
| Spans, propagação, amostragem | `references/tracing.md` |
| SLI/SLO/error budget | `references/slo.md` |
| Alertas e runbooks | `references/alerting.md` |
| Dashboards | `references/dashboards.md` |
| OTel Collector | `references/collector.md` |
| Custo, cardinalidade, retenção | `references/cost-and-cardinality.md` |
| Frontend web ou app mobile | `references/frontend-mobile.md` |
| Filas, workers, cron, batch, pipelines, ML | `references/async-and-batch.md` |
| Chamadas a LLM, agentes | `references/llm.md` |
| Audit | `references/anti-patterns.md` |
| Código da linguagem | `references/languages/<linguagem>.md` |
| Queries, SLO e alertas do fornecedor | `references/backends/<fornecedor>.md` |

## Onde salvar

Templates em `templates/` são modelos: copie para o projeto e preencha, nunca edite o template.

1. Se o projeto já tem pasta de monitoramento (`monitoring/`, `observability/`, `deploy/`, `ops/`, `helm/`, `charts/`, `k8s/`…), use-a e siga as convenções dela.
2. Senão, crie `observability/` na raiz:
   ```
   observability/
   ├── instrumentation-plan.md
   ├── coverage.md
   ├── attributes.yaml        # catálogo de atributos (lido pelo lint_metrics.py)
   ├── budget.yaml            # orçamento de cardinalidade (lido pelo lint_metrics.py)
   ├── audits/AAAA-MM-DD.md
   ├── slo/  alerts/  runbooks/
   ├── dashboards/            # serviço: <serviço>.dashboard.yaml + grafana/; negócio: business/
   └── collector/             # otel-collector*.yaml, docker-compose local
   ```
3. Fora dessa pasta, só o código de instrumentação. Informe os caminhos criados.

## Templates e scripts

| Arquivo em `templates/` | Vira, no projeto | Quando |
|---|---|---|
| `instrumentation-plan.md`, `coverage.md` | `observability/instrumentation-plan.md`, `observability/coverage.md` | `plan`, `audit` |
| `metrics.yaml`, `attributes.yaml`, `budget.yaml` | `observability/` (lidos pelo lint) | métricas novas |
| `slo.yaml` | `observability/slo/<jornada>.yaml` | `slo` |
| `alert-rules.yaml` + `alert-rules.test.yaml` | `observability/alerts/` | `alerts` com Prometheus/Mimir/Loki |
| `alert-rules.grafana.yaml`, `grafana-notifications.yaml` | `observability/alerts/grafana/` | `alerts` Grafana-managed (inclui Teams) |
| `dashboard-spec.md`, `grafana-dashboard.json`, `grafana-dashboard-provider.yaml` | `observability/dashboards/` e `dashboards/grafana/` | `dashboard` |
| `dashboard.yaml` | `observability/dashboards/<serviço>.dashboard.yaml` (entrada do `gen_dashboard.py`) | `dashboard` com Grafana + Prometheus/Mimir |
| `runbook.md` | `observability/runbooks/<alerta>.md` | todo alerta |
| `otel-collector.yaml`, `otel-collector-gateway.yaml`, `docker-compose.observability.yaml` | `observability/collector/` | Collector e verificação local |
| `audit-report.md` | `observability/audits/AAAA-MM-DD.md` | `audit` |

Scripts (só biblioteca padrão do Python 3.9+; usam PyYAML se instalado):

- `python scripts/lint_metrics.py observability/metrics.yaml` — nomes, unidades, buckets, atributos (catálogo) e orçamento de séries. `--scan src/` faz uma varredura heurística do código. Sai com 1 se houver erro.
- `python scripts/grafana_apply.py --path observability/` — **dry-run por padrão**: mostra CREATE/UPDATE/UNCHANGED/CONFLICT de pastas, dashboards, templates, contact points e regras, na ordem certa. Só rode com `--apply` depois de mostrar o dry-run e receber confirmação explícita; staging antes de produção. `--include-policies` só se o arquivo for o dono da árvore de notification policies (ela é substituída inteira). `--force` sobrescreve dashboards editados pela UI — peça confirmação específica.
- `python scripts/gen_dashboard.py observability/dashboards/<serviço>.dashboard.yaml` — gera o dashboard padrão de serviço (`dashboards/grafana/<uid>.json`) com o **Grafana Foundation SDK**, a partir do YAML e dos SLOs OpenSLO. Avisa DSH-01/03/04 e MET-03. `--check` (CI) sai com 1 se o JSON versionado estiver desatualizado. **Exceção à regra da biblioteca padrão:** requer Python ≥ 3.11 e `pip install 'grafana-foundation-sdk~=0.0.22'` — sempre com a versão fixa: sem ela, o pip instala uma release antiga com epoch (ex.: `1769699998!10.1.0`, para Grafana 10.1). Sem o SDK, use o `grafana-dashboard.json` como base.
- Testes dos scripts: `python3 -m unittest discover -s scripts/tests` (os de geração de dashboard são pulados sem o SDK).

## Formato da resposta final

- Arquivos criados ou alterados (caminhos).
- Como verificar (comando + o que deve aparecer) e o que foi de fato verificado.
- Decisões pendentes para o usuário.
- No `audit`: o resumo do relatório (contagem por severidade + top 3).

Artefatos (alertas, runbooks) seguem o idioma do projeto; na dúvida, inglês. A conversa segue o idioma do usuário.

## Quando não usar

- Depurar um bug sem relação com telemetria → `debugging-wizard`.
- Métricas do Vercel com `@vercel/functions` → `vercel:custom-metrics`.
- Gráficos de dados de negócio para relatório (dados do data warehouse, planilha, BI) → `dataviz`. Dashboard de negócio no backend de observabilidade, feito com métricas de negócio emitidas pelo serviço, é desta skill, mas sempre separado do dashboard de serviço.
- Pipelines de CI/CD em geral → `devops-engineer`.
- Injetar falhas e aplicar padrões de resiliência (timeout, retry, circuit breaker, idempotência, outbox) → `resilience`.
