# Prometheus, Grafana e a stack LGTM

Prometheus/Mimir (métricas), Loki (logs), Tempo (traces), Pyroscope (profiles) e Grafana (visualização e alertas), self-hosted ou Grafana Cloud. Nota sobre VictoriaMetrics no fim.

## Sumário
0. Cabeçalho
1. Detectar
2. Envio
3. Peculiaridades do modelo de dados
4. Receitas de query
5. SLO e alertas
5.1 Criar alertas no Grafana — passo a passo
6. Dashboards
6.1 Criar e atualizar dashboards no Grafana — passo a passo
6.2 Aplicar dashboards e alertas juntos
7. Custo e uso
8. Limites e armadilhas
9. Grafana Alloy
10. VictoriaMetrics

## 0. Cabeçalho

- **Verificado em:** 2026-11. Prometheus 3.x (receiver OTLP nativo, nomes UTF-8, histogramas nativos), Grafana 11/12 (alerting unificado).
- **Docs:** https://prometheus.io/docs/ · https://grafana.com/docs/grafana/latest/alerting/ · https://grafana.com/docs/loki/latest/ · https://grafana.com/docs/tempo/latest/ · https://grafana.com/docs/alloy/latest/

## 1. Detectar

`prometheus.yml`, `rules/*.yml`, `alertmanager.yml`, ServiceMonitor/PodMonitor (Prometheus Operator), Helm `kube-prometheus-stack`, `loki`/`tempo`/`mimir` configs, `grafana/provisioning/`, Terraform `grafana_*`, `config.alloy`, variáveis `GRAFANA_*`, endpoints `*.grafana.net`.

## 2. Envio

| Sinal | Caminho recomendado | Alternativas |
|---|---|---|
| Métricas | OTLP → Collector → `prometheusremotewrite` (Prometheus/Mimir) **ou** OTLP direto no Prometheus 3 (`--web.enable-otlp-receiver`, endpoint `/api/v1/otlp/v1/metrics`) / Mimir (`/otlp/v1/metrics`) | scrape de `/metrics` (cliente Prometheus ou exporter Prometheus do SDK) |
| Logs | Collector (`filelog`) → `otlphttp` para Loki 3 (`/otlp`) | Alloy, Promtail (legado) |
| Traces | OTLP → Tempo (4317/4318) | via Collector/gateway com tail sampling |
| Profiles | Pyroscope SDK/Alloy | |

Grafana Cloud: um endpoint OTLP único (gateway) com autenticação básica (instance ID + token) — use o exporter `otlphttp` com `basicauth`.

**Para não ficar preso:** SDKs falando OTLP com semconv; o Collector decide o destino.

## 3. Peculiaridades do modelo de dados

- **Tradução de nomes** (OTel → Prometheus): `.` vira `_` (ou se mantém com UTF-8, conforme `otlp.translation_strategy`), unidade vira sufixo (`_seconds`, `_bytes`), counters ganham `_total`. `http.server.request.duration` (s) → `http_server_request_duration_seconds` (+ `_bucket`, `_sum`, `_count`). Confira a estratégia configurada antes de escrever queries.
- **Temporality:** Prometheus espera **cumulativa**. Delta precisa do processor `deltatocumulative` no Collector.
- **Histogramas:** explícitos viram `_bucket{le=…}`; **exponenciais OTel → histogramas nativos** do Prometheus (habilite native histograms; queries sem `_bucket`).
- **Resource attributes:** `service.name` (+ `service.namespace`) vira o label `job`; `service.instance.id` vira `instance`; os demais vão para a métrica `target_info`, a menos que sejam promovidos (`otlp.promote_resource_attributes` no Prometheus, `resource_to_telemetry_conversion` no exporter). Promova só o necessário (`deployment.environment.name`, `service.version`) — cada label promovido entra em todas as séries.
- **Sem acesso para promover** (Prometheus/Collector de outro time): junte com `target_info` na query. `job`+`instance` identificam o processo nos dois lados:
  ```promql
  sum by (deployment_environment_name, http_route) (
    rate(http_server_request_duration_seconds_count{job="checkout"}[5m])
    * on (job, instance) group_left (deployment_environment_name)
      target_info
  )
  ```
  Para filtrar por ambiente, filtre em `target_info{deployment_environment_name="production"}`. Em dashboards, crie a variável com `label_values(target_info{job="$job"}, deployment_environment_name)`. Se `target_info` não existir, o resource não está chegando — corrija no SDK primeiro (`attributes.md`, "Quando você não controla a infra"). Em regras de recording/alerta o join funciona igual, mas grave o resultado numa recording rule se for usado em muitos painéis.
- **Atributo ausente vs vazio:** `error_type!=""` seleciona séries com erro; séries sem erro não têm o label.
- **Correlação:** Loki com `trace_id` em structured metadata; Tempo ↔ Loki ↔ Prometheus via data sources com "trace to logs", "trace to metrics", exemplars e derived fields.

## 4. Receitas de query

Métrica de exemplo: `http_server_request_duration_seconds` (histograma clássico). Para histograma nativo, troque `…_bucket` por a métrica base e remova `le`.

```promql
# 1. Taxa de requisições por rota
sum by (http_route) (rate(http_server_request_duration_seconds_count{job="checkout"}[5m]))

# 2. Taxa de erro por error.type
sum by (error_type) (rate(http_server_request_duration_seconds_count{job="checkout", error_type!=""}[5m]))
  / ignoring(error_type) group_left
sum(rate(http_server_request_duration_seconds_count{job="checkout"}[5m]))

# 3. p95 / p99 a partir do histograma
histogram_quantile(0.99, sum by (le) (rate(http_server_request_duration_seconds_bucket{job="checkout"}[5m])))
# nativo:
histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds{job="checkout"}[5m])))

# 4. SLI de disponibilidade (janela do SLO)
1 - (
  sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout", error_type!=""}[28d]))
  / sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout"}[28d]))
)
# SLI de latência (limite numa fronteira de bucket: 1s)
sum(rate(http_server_request_duration_seconds_bucket{job="checkout", http_route="/checkout", le="1"}[28d]))
  / sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout"}[28d]))

# 5. Burn rate (SLO 99,5%) na janela de 1h
(
  sum(rate(http_server_request_duration_seconds_count{job="checkout", error_type!=""}[1h]))
  / sum(rate(http_server_request_duration_seconds_count{job="checkout"}[1h]))
) / (1 - 0.995)

# 6. Rotas mais lentas (p95)
topk(10, histogram_quantile(0.95,
  sum by (le, http_route) (rate(http_server_request_duration_seconds_bucket{job="checkout"}[5m]))))

# 7. Cardinalidade: métricas com mais séries
topk(20, count by (__name__) ({__name__=~".+"}))
#    séries de um serviço
count({job="checkout"})
```

Também: página **Status → TSDB Status** do Prometheus (top métricas e labels); no Mimir/Grafana Cloud, o dashboard de cardinalidade e a página de uso.

```logql
# 8. Logs de um trace (Loki 3 com OTLP: trace_id em structured metadata)
{service_name="checkout"} | trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
# logs JSON via filelog/promtail:
{service_name="checkout"} | json | trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
```

```traceql
# 9. Traces por atributo (Tempo)
{ resource.service.name = "checkout" && span.http.route = "/checkout" && status = error }
{ resource.service.name = "checkout" && duration > 2s }
```

10. **Exemplar → trace:** habilite exemplars no painel (Prometheus com `--enable-feature=exemplar-storage`; Mimir suporta) e configure no data source Prometheus o link "Exemplars → Tempo" pelo label `trace_id`.

Ausência e jobs:

```promql
absent_over_time(up{job="checkout"}[10m])                               # parou de reportar (scrape)
absent_over_time(target_info{job="checkout"}[10m])                      # parou de enviar (OTLP)
time() - max(nightly_report_last_success_timestamp_seconds) > 26 * 3600 # cron não rodou
```

## 5. SLO e alertas

### Gerar regras a partir do SLO

- **Sloth:** traduz um spec (próximo do `slo.yaml`) em recording rules e alertas multi-janela:

```yaml
version: "prometheus/v1"
service: "checkout"
slos:
  - name: "checkout-availability"
    objective: 99.5
    sli:
      events:
        error_query: sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout",error_type!=""}[{{.window}}]))
        total_query: sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[{{.window}}]))
    alerting:
      name: CheckoutAvailability
      labels: { team: payments }
      annotations: { runbook_url: "https://…/runbooks/checkout-availability.md" }
      page_alert: { labels: { severity: page } }
      ticket_alert: { labels: { severity: ticket } }
```

- **Pyrra:** CRD/arquivo `ServiceLevelObjective` com UI própria de SLO; gera as mesmas regras.
- Grafana Cloud tem **Grafana SLO** nativo (gera regras e dashboards).

Volume mínimo de tráfego: acrescente `and sum(rate(…_count[1h])) > N` às regras geradas (Sloth permite customizar) ou use recording rule de tráfego.

### As três formas de alerta no Grafana

| Forma | Onde a regra vive | Quando usar |
|---|---|---|
| **Grafana-managed** | no Grafana; pode consultar qualquer data source e combinar | padrão em Grafana self-hosted/Cloud; alertas sobre Loki/Tempo/SQL; um só lugar |
| **Data source-managed** | no ruler do Mimir/Loki (ou Prometheus), formato de regras Prometheus | regras geradas por Sloth/Pyrra; volume alto; avaliação perto dos dados |
| **Prometheus + Alertmanager puro** | `rules/*.yml` + `alertmanager.yml` | stack sem Grafana alerting |

Contact points e notification policies (roteamento por `team`/`severity`) ficam no Grafana (ou no Alertmanager).

### Como aplicar

1. **Como código (padrão):**
   - **Provisioning por arquivo:** YAML em `provisioning/alerting/` (regras, contact points, policies, templates) carregado na inicialização do Grafana.
   - **Terraform:** provider `grafana` — `grafana_rule_group`, `grafana_contact_point`, `grafana_notification_policy`, `grafana_folder`.
   - **Regras Prometheus/Mimir/Loki:** arquivos de regras aplicados com `mimirtool rules sync`/`cortextool` ou montados no Prometheus.
   - Dica: crie o alerta na UI, use **Export** (formato de provisioning/HCL) para obter o YAML/Terraform e versione.
2. **API direta, com confirmação** (`scripts/grafana_apply.py` ou MCP do Grafana):
   - Alertas: `GET/POST/PUT /api/v1/provisioning/alert-rules` (e `/folder/{uid}/rule-groups/{group}`), `/api/v1/provisioning/contact-points`, `/api/v1/provisioning/policies`.
   - Dashboards: `POST /api/dashboards/db` (com `overwrite` e `folderUid`), `GET /api/dashboards/uid/{uid}`.
   - Autenticação: token de **service account** com permissão mínima (`Authorization: Bearer $GRAFANA_TOKEN`).
   - UID estável por regra/dashboard; dry-run (GET + diff) antes de qualquer escrita; staging antes de produção.
   - Recursos criados via provisioning ficam marcados como "provisioned" e não editáveis na UI (o header `X-Disable-Provenance` permite edição — evite, porque cria divergência com o arquivo).

## 5.1 Criar alertas no Grafana — passo a passo

Exemplo único usado em todos os formatos: **burn rate rápido do SLO de checkout** (99,5%, janelas 1h e 5m, burn rate 14,4, volume mínimo de 100 req/h), roteado para o plantão do time `payments`.

### Passo 1 — Escolher a forma

- Regras geradas por **Sloth/Pyrra** ou volume alto de regras → **data source-managed** (formato Prometheus, seção "Data source-managed" abaixo).
- Demais casos → **Grafana-managed** (o resto desta seção).

### Passo 2 — Pré-requisitos

1. **UID do data source** Prometheus/Mimir: `GET /api/datasources` ou Connections → Data sources (a URL mostra o UID). Os exemplos usam `prometheus`.
2. **Pasta** para as regras (ex.: `Checkout`): toda regra Grafana-managed vive numa pasta.
3. **Contact point** e **notification policy** que roteiam por `team` e `severity` (passo 4).
4. **Runbook** e **dashboard** já existentes, para linkar nas anotações.

### Passo 3 — A regra (provisioning por arquivo)

Arquivo versionado em `observability/alerts/grafana/checkout-slo.yaml`, montado em `provisioning/alerting/` do Grafana:

```yaml
apiVersion: 1
groups:
  - orgId: 1
    name: checkout-slo                 # grupo = regras avaliadas juntas no mesmo intervalo
    folder: Checkout
    interval: 1m
    rules:
      - uid: checkout-burn-fast        # UID estável: reaplicar atualiza, não duplica
        title: CheckoutErrorBudgetBurnFast
        condition: C                   # refId que decide se dispara
        data:
          - refId: A                   # burn rate na janela longa (1h), com volume mínimo
            relativeTimeRange: { from: 3600, to: 0 }
            datasourceUid: prometheus
            model:
              refId: A
              instant: true
              expr: |
                (
                  sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout",error_type!=""}[1h]))
                  / sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[1h]))
                ) / (1 - 0.995)
                and on() sum(increase(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[1h])) > 100
          - refId: B                   # burn rate na janela curta (5m)
            relativeTimeRange: { from: 300, to: 0 }
            datasourceUid: prometheus
            model:
              refId: B
              instant: true
              expr: |
                (
                  sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout",error_type!=""}[5m]))
                  / sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[5m]))
                ) / (1 - 0.995)
          - refId: C                   # condição: as duas janelas acima de 14,4
            datasourceUid: __expr__
            model:
              refId: C
              type: math
              expression: "$A > 14.4 && $B > 14.4"
        for: 2m
        noDataState: OK                # sem tráfego (filtrado pelo volume mínimo) não é alerta
        execErrState: Error
        labels:
          severity: page
          team: payments
          service: checkout
          env: production
        annotations:
          summary: "Checkout consumindo o error budget 14x mais rápido que o normal"
          description: "Burn rate 1h = {{ humanize $values.A.Value }}, 5m = {{ humanize $values.B.Value }} (SLO 99,5%)."
          runbook_url: "https://git.example.com/org/checkout/blob/main/observability/runbooks/checkout-availability.md"
          __dashboardUid__: checkout-overview
          __panelId__: "2"
```

Pontos que mais causam erro:
- **Templates de anotação** no Grafana usam `$values.<refId>.Value` (e `$labels`), não o `$value` do Prometheus.
- **`noDataState`**: `OK` para alertas com volume mínimo; para alertas de **ausência** use `Alerting` (ou `NoData` com roteamento próprio).
- **`for`** curto (1–5m) para page; maior para ticket.
- A regra do ticket (burn rate 1×, janelas 3d/6h) é igual, com outros `relativeTimeRange`, janelas, limite e `severity: ticket`.

### Passo 4 — Contact point e notification policy

```yaml
# observability/alerts/grafana/notifications.yaml
apiVersion: 1
contactPoints:
  - orgId: 1
    name: payments-oncall
    receivers:
      - uid: payments-pagerduty
        type: pagerduty
        settings:
          integrationKey: $PAGERDUTY_PAYMENTS_KEY    # variável de ambiente do Grafana; nunca o segredo no arquivo
  - orgId: 1
    name: payments-tickets
    receivers:
      - uid: payments-slack-tickets
        type: slack
        settings:
          url: $SLACK_PAYMENTS_WEBHOOK
policies:
  - orgId: 1
    receiver: default-email                         # receptor padrão (precisa existir)
    group_by: [grafana_folder, alertname, service]
    routes:
      - receiver: payments-oncall
        object_matchers: [["team", "=", "payments"], ["severity", "=", "page"]]
      - receiver: payments-tickets
        object_matchers: [["team", "=", "payments"], ["severity", "=", "ticket"]]
```

**Cuidado:** provisionar `policies` **substitui a árvore inteira** de notification policies da organização. Se outros times mantêm rotas pela UI, não provisione a árvore — crie só a sua rota (pela UI/Terraform com coordenação) ou centralize a árvore num único arquivo dono.

### Passo 4b — Microsoft Teams como destino

**Mudança importante:** os *Office 365 Connectors* (webhooks `…webhook.office.com/webhookb2/…`) foram **aposentados pela Microsoft** (legado parou de funcionar por volta de abril/2026). O caminho atual é **Workflows (Power Automate)**. Se o projeto ainda tem URL `webhook.office.com`, trate como achado de audit e migre.

**1. Criar o webhook do canal (uma vez por canal, no Teams):** no canal → **Workflows** → template **"Post to a channel when a webhook request is received"** (nome pode variar por idioma) → escolha equipe e canal → copie a URL gerada. Essa URL é um **segredo** (quem a tem posta no canal): guarde no cofre de segredos e exponha ao Grafana por variável de ambiente.

**2. Contact point do tipo `teams`:**

```yaml
# observability/alerts/grafana/notifications.yaml (trecho)
contactPoints:
  - orgId: 1
    name: payments-teams
    receivers:
      - uid: payments-teams-workflow
        type: teams
        settings:
          url: $TEAMS_PAYMENTS_WORKFLOW_URL          # URL do Workflow, via variável de ambiente
          title: '{{ template "teams.title" . }}'      # opcional: templates de notificação
          message: '{{ template "teams.message" . }}'
```

Terraform:

```hcl
resource "grafana_contact_point" "payments_teams" {
  name = "payments-teams"
  teams {
    url     = var.teams_payments_workflow_url   # sensitive = true na variável
    title   = "{{ template \"teams.title\" . }}"
    message = "{{ template \"teams.message\" . }}"
  }
}
```

Templates de mensagem (`grafana_message_template` ou `templates:` no provisioning) definem título e texto — inclua `summary`, valores atuais, `runbook_url` e link do dashboard. A aparência do cartão não é customizável pelo Grafana.

**3. Rotear:** na notification policy, aponte as rotas desejadas para `payments-teams` (ex.: `severity=ticket`, ou `severity=page` **em paralelo** com o PagerDuty/Grafana IRM via `continue: true`).

**4. Testar:** botão **Test** do contact point (ou dispare em staging). Se não aparecer: o Workflow responde **HTTP 202 antes de postar**, então o Grafana não vê falhas — veja o **histórico de execuções** do flow no Power Automate.

**Limitações conhecidas:** mensagens via Workflows podem perder o preview/resumo que os connectors mostravam; há relatos de mensagens de "resolved" que não chegam — teste o ciclo dispara/resolve. O Teams **não acorda ninguém**: para `page`, use uma ferramenta de plantão (PagerDuty, Opsgenie, Grafana IRM) e o Teams como canal complementar.

**Alertmanager puro / Mimir:** receiver `msteamsv2_configs` (para URLs de Workflows; `msteams_configs` era para os connectors antigos) com `webhook_url_file` apontando para o segredo e `send_resolved: true` — confira na referência de configuração da sua versão do Alertmanager se o receiver existe.

### Passo 5 — Aplicar

**Por arquivo (padrão):** monte `observability/alerts/grafana/` em `/etc/grafana/provisioning/alerting/` e reinicie o Grafana (versões recentes também recarregam via `POST /api/admin/provisioning/alerting/reload`, com permissão de admin — confira na sua versão).

**Terraform** (equivalente da regra do passo 3):

```hcl
locals {
  # mesmas expressões das queries A e B do passo 3
  burn_1h = "(sum(rate(http_server_request_duration_seconds_count{job=\"checkout\",http_route=\"/checkout\",error_type!=\"\"}[1h])) / sum(rate(http_server_request_duration_seconds_count{job=\"checkout\",http_route=\"/checkout\"}[1h]))) / (1 - 0.995) and on() sum(increase(http_server_request_duration_seconds_count{job=\"checkout\",http_route=\"/checkout\"}[1h])) > 100"
  burn_5m = "(sum(rate(http_server_request_duration_seconds_count{job=\"checkout\",http_route=\"/checkout\",error_type!=\"\"}[5m])) / sum(rate(http_server_request_duration_seconds_count{job=\"checkout\",http_route=\"/checkout\"}[5m]))) / (1 - 0.995)"
}

resource "grafana_folder" "checkout" {
  title = "Checkout"
  uid   = "checkout"
}

resource "grafana_rule_group" "checkout_slo" {
  name             = "checkout-slo"
  folder_uid       = grafana_folder.checkout.uid
  interval_seconds = 60

  rule {
    name           = "CheckoutErrorBudgetBurnFast"
    condition      = "C"
    for            = "2m"
    no_data_state  = "OK"
    exec_err_state = "Error"
    labels      = { severity = "page", team = "payments", service = "checkout", env = "production" }
    annotations = {
      summary     = "Checkout consumindo o error budget 14x mais rápido que o normal"
      runbook_url = "https://git.example.com/org/checkout/blob/main/observability/runbooks/checkout-availability.md"
    }

    data {
      ref_id         = "A"
      datasource_uid = "prometheus"
      relative_time_range { from = 3600, to = 0 }
      model = jsonencode({ refId = "A", instant = true, expr = local.burn_1h })
    }
    data {
      ref_id         = "B"
      datasource_uid = "prometheus"
      relative_time_range { from = 300, to = 0 }
      model = jsonencode({ refId = "B", instant = true, expr = local.burn_5m })
    }
    data {
      ref_id         = "C"
      datasource_uid = "__expr__"
      relative_time_range { from = 0, to = 0 }
      model = jsonencode({ refId = "C", type = "math", expression = "$A > 14.4 && $B > 14.4" })
    }
  }
}
```

Contact points e policies: `grafana_contact_point`, `grafana_notification_policy` (este também gerencia a árvore inteira).

**API direta (com `scripts/grafana_apply.py`, dry-run e confirmação):**

```bash
# dry-run: o que existe hoje
curl -s -H "Authorization: Bearer $GRAFANA_TOKEN" \
  "$GRAFANA_URL/api/v1/provisioning/alert-rules/checkout-burn-fast"

# criar (404 no GET) ou atualizar (PUT .../alert-rules/{uid})
curl -s -X POST -H "Authorization: Bearer $GRAFANA_TOKEN" -H "Content-Type: application/json" \
  "$GRAFANA_URL/api/v1/provisioning/alert-rules" -d @checkout-burn-fast.json
```

O JSON tem os mesmos campos da regra do passo 3, mais `folderUID`, `ruleGroup` e `orgID`. O intervalo do grupo se define com `PUT /api/v1/provisioning/folder/{folderUid}/rule-groups/{group}`. Contact points: `/api/v1/provisioning/contact-points`; policies: `/api/v1/provisioning/policies` (árvore inteira).

**Pela UI e exportar:** Alerting → Alert rules → New alert rule, monte as queries A/B e a expressão C, teste com **Preview**, salve e use **More → Export** (YAML de provisioning ou HCL do Terraform) para versionar em `observability/alerts/grafana/`. A regra criada pela UI continua editável na UI; a provisionada não.

### Passo 6 — Verificar

0. **Test** de cada contact point (Teams: confira também o histórico do Workflow no Power Automate).
1. **Preview** da regra na UI (mostra o valor de A, B e o estado de C agora).
2. Em **staging**, force o erro (ex.: feature flag que devolve 500 em parte das requisições) e confira: a regra entra em *Pending*, depois *Firing* após o `for`, e a notificação chega no contact point certo.
3. Remova o erro e confira que o alerta resolve em poucos minutos (efeito da janela curta).
4. Para regras **data source-managed**, rode também `promtool test rules` (template `alert-rules.test.yaml`). Regras Grafana-managed não têm teste unitário oficial: teste as expressões PromQL isoladamente com `promtool` e o fluxo em staging.

### Data source-managed (formato Prometheus, ruler do Mimir/Loki)

```yaml
# observability/alerts/mimir/checkout-slo.rules.yaml
groups:
  - name: checkout-slo
    rules:
      - alert: CheckoutErrorBudgetBurnFast
        expr: |
          (
            (sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout",error_type!=""}[1h]))
              / sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[1h]))) > (14.4 * (1 - 0.995))
          and
            (sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout",error_type!=""}[5m]))
              / sum(rate(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[5m]))) > (14.4 * (1 - 0.995))
          and on()
            sum(increase(http_server_request_duration_seconds_count{job="checkout",http_route="/checkout"}[1h])) > 100
          )
        for: 2m
        labels: { severity: page, team: payments, service: checkout, env: production }
        annotations:
          summary: "Checkout consumindo o error budget 14x mais rápido que o normal"
          description: "Taxa de erro de {{ $value | humanizePercentage }} (SLO 99,5%)."
          runbook_url: "https://git.example.com/org/checkout/blob/main/observability/runbooks/checkout-availability.md"
```

Aplicar: `mimirtool rules sync --address=$MIMIR_URL --id=$TENANT observability/alerts/mimir/*.yaml` (ou montar no Prometheus em `rule_files`). Aparecem no Grafana como regras do data source; o roteamento vai pelo Alertmanager do Mimir ou pelo Grafana, conforme a configuração. Aqui os templates usam `$value` (sintaxe Prometheus).

## 6. Dashboards

- **Formato:** JSON do Grafana (schema do dashboard). Em projeto novo, **JSON simples via provisioning** (`provisioning/dashboards/*.yaml` apontando para uma pasta de JSONs) ou Terraform `grafana_dashboard`.
- **Como código avançado:** Grafonnet (Jsonnet), Grafana Foundation SDK (Go/TS/Python…), se o projeto já usa.
- Variáveis: `job`/`service_name`, `deployment_environment_name`, `http_route`; marcações (annotations) de deploy por query ou API (`POST /api/annotations`).
- Correlação: data links e "Explore → Traces/Logs" configurados nos data sources.

## 6.1 Criar e atualizar dashboards no Grafana — passo a passo

Exemplo: o **dashboard padrão do serviço checkout** (`dashboards.md`, seção 2), com UID `checkout-overview` — o mesmo que a regra de alerta da seção 5.1 referencia em `__dashboardUid__`.

### Passo 1 — O JSON do dashboard

Gere a partir de `observability/dashboards/checkout-overview.spec.md` (template `dashboard-spec.md`) e salve em `observability/dashboards/grafana/checkout-overview.json`.

**Caminho gerado (recomendado em projeto novo):** copie `templates/dashboard.yaml` para `observability/dashboards/checkout.dashboard.yaml`, ajuste e rode:

```bash
pip install 'grafana-foundation-sdk~=0.0.22'     # Python >= 3.11; versão fixa (sem ela o pip pega release antiga com epoch)
python scripts/gen_dashboard.py observability/dashboards/checkout.dashboard.yaml          # CREATE/UPDATE/UNCHANGED
python scripts/gen_dashboard.py observability/dashboards/checkout.dashboard.yaml --check  # no CI
```

Avisos `DSH-*`/`MET-03` no stderr apontam painéis que fogem das regras (`dashboards.md`, seção 3). Siga para o Passo 2.

**Caminho manual** (sem Python 3.11 ou sem o SDK) — esqueleto com os campos que importam:

```json
{
  "uid": "checkout-overview",
  "title": "Checkout — visão geral",
  "tags": ["checkout", "service-overview", "managed-by-code"],
  "timezone": "browser",
  "time": { "from": "now-6h", "to": "now" },
  "graphTooltip": 1,
  "templating": { "list": [
    { "name": "env", "type": "custom", "query": "production,staging", "current": { "text": "production", "value": "production" } }
  ]},
  "annotations": { "list": [
    { "name": "Deploys", "datasource": { "type": "grafana", "uid": "-- Grafana --" },
      "enable": true, "iconColor": "blue",
      "target": { "type": "tags", "tags": ["deploy", "checkout"] } }
  ]},
  "panels": [
    { "id": 2, "type": "timeseries", "title": "Taxa de erro por error.type",
      "description": "Se subir acima da linha vermelha (meta do SLO), veja o painel de dependências.",
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "fieldConfig": { "defaults": { "unit": "percentunit",
        "thresholds": { "mode": "absolute", "steps": [ { "color": "green", "value": null }, { "color": "red", "value": 0.005 } ] } } },
      "targets": [ { "refId": "A", "expr":
        "sum by (error_type) (rate(http_server_request_duration_seconds_count{job=\"checkout\",error_type!=\"\"}[$__rate_interval])) / ignoring(error_type) group_left sum(rate(http_server_request_duration_seconds_count{job=\"checkout\"}[$__rate_interval]))" } ],
      "gridPos": { "h": 8, "w": 12, "x": 0, "y": 0 } }
  ],
  "schemaVersion": 39
}
```

- **`uid` fixo** — é a identidade do dashboard: reaplicar com o mesmo UID atualiza; UID novo cria outro. Nunca inclua `id` (é interno de cada Grafana; use `null` ou remova).
- **`id` dos painéis fixo** — alertas apontam para `__panelId__`; renumerar quebra o link.
- `$__rate_interval` em vez de janela fixa no `rate()`.
- `schemaVersion`: use o que o seu Grafana exporta (o Grafana migra versões antigas ao carregar).

### Passo 2 — Pasta

Mesma pasta das regras de alerta (`Checkout`, UID `checkout`) — o acesso é controlado por pasta.

### Passo 3 — Aplicar

**Por arquivo (padrão):** um provider de dashboards apontando para a pasta de JSONs:

```yaml
# observability/dashboards/grafana/provider.yaml → provisioning/dashboards/
apiVersion: 1
providers:
  - name: checkout
    orgId: 1
    folder: Checkout
    folderUid: checkout
    type: file
    disableDeletion: true          # remover o JSON não apaga o dashboard
    allowUiUpdates: false          # edições na UI não sobrevivem; mude o arquivo
    updateIntervalSeconds: 30      # o Grafana relê os arquivos sozinho
    options:
      path: /var/lib/grafana/dashboards/checkout
```

Monte os JSONs em `options.path`; o Grafana detecta mudanças no intervalo configurado (sem reiniciar).

**Terraform:**

```hcl
resource "grafana_dashboard" "checkout_overview" {
  folder      = grafana_folder.checkout.uid
  config_json = file("${path.module}/../observability/dashboards/grafana/checkout-overview.json")
  overwrite   = true
}
```

**API direta (com `scripts/grafana_apply.py`, dry-run e confirmação):**

```bash
# dry-run: versão atual (404 = não existe)
curl -s -H "Authorization: Bearer $GRAFANA_TOKEN" "$GRAFANA_URL/api/dashboards/uid/checkout-overview"

# criar/atualizar
curl -s -X POST -H "Authorization: Bearer $GRAFANA_TOKEN" -H "Content-Type: application/json" \
  "$GRAFANA_URL/api/dashboards/db" -d '{
    "dashboard": { ...conteúdo do JSON..., "id": null },
    "folderUid": "checkout",
    "message": "checkout-overview: painel de dependências (commit abc123)",
    "overwrite": false
  }'
```

- Com `"overwrite": false` e o campo `version` do dashboard igual ao atual, a API recusa (412) se alguém alterou o dashboard pela UI desde a última leitura — é assim que o script detecta edição manual em vez de sobrescrever. `"overwrite": true` só com `--force` confirmado.
- `message` aparece no histórico de versões do dashboard: inclua o commit.
- Pasta: `GET /api/folders/checkout`; se 404, `POST /api/folders` com `{"uid": "checkout", "title": "Checkout"}`.

**Pela UI e exportar:** edite na UI, depois **Share → Export → Save to file** (desmarque "Export for sharing externally" para manter os UIDs dos data sources) e versione o JSON.

### Passo 4 — Marcações de deploy

O dashboard acima mostra anotações com as tags `deploy` e `checkout`. O pipeline de deploy cria cada uma:

```bash
curl -s -X POST -H "Authorization: Bearer $GRAFANA_TOKEN" -H "Content-Type: application/json" \
  "$GRAFANA_URL/api/annotations" \
  -d "{\"time\": $(date +%s000), \"tags\": [\"deploy\", \"checkout\"], \"text\": \"checkout $VERSION\"}"
```

### Passo 5 — Verificar

1. O dashboard abre na pasta certa, sem erro em painéis, com unidades e a variável `env` padrão em `production`.
2. A regra de alerta da seção 5.1 mostra o link para o painel (e o painel mostra o estado do alerta).
3. Um deploy de teste cria a marcação.
4. Edição pela UI: com `allowUiUpdates: false` não é possível salvar; via API, o dry-run seguinte acusa a divergência.

## 6.2 Aplicar dashboards e alertas juntos

Um único comando aplica tudo o que está em `observability/` no Grafana, nesta ordem (cada passo depende do anterior):

| Ordem | Recurso | Por quê |
|---|---|---|
| 1 | conferir data sources (UIDs usados existem) | queries com UID errado falham em silêncio |
| 2 | pastas | dashboards e regras vivem em pastas |
| 3 | dashboards | regras referenciam `__dashboardUid__`/`__panelId__` |
| 4 | regras de alerta (grupos) | |
| 5 | contact points | policies referenciam contact points |
| 6 | notification policies | por último: substituem a árvore inteira |

```bash
# dry-run (padrão): mostra o diff de tudo, nada é alterado
python scripts/grafana_apply.py --url "$GRAFANA_URL" --path observability/

# aplicar em staging, depois produção — exige confirmação explícita do usuário na conversa
python scripts/grafana_apply.py --url "$GRAFANA_STAGING_URL" --path observability/ --apply
```

Equivalentes:
- **Por arquivo:** monte `observability/dashboards/grafana/` em `provisioning/dashboards/` e `observability/alerts/grafana/` em `provisioning/alerting/`; o Grafana carrega na ordem certa na inicialização.
- **Terraform:** `grafana_folder` → `grafana_dashboard` → `grafana_rule_group` → `grafana_contact_point` → `grafana_notification_policy`; use referências entre recursos (`grafana_folder.checkout.uid`) para o Terraform ordenar sozinho.

## 7. Custo e uso

- **Self-hosted:** custo = memória/disco (séries ativas e churn dominam a memória do Prometheus/Mimir). Monitore `prometheus_tsdb_head_series`.
- **Grafana Cloud:** cobrança por séries ativas (métricas), GB (logs, traces, profiles) e usuários; páginas de uso e **Adaptive Metrics** (sugere agregações para séries não usadas) — confira a página de preços.
- Métricas sem uso: ferramentas como `mimirtool analyze` (cruza regras e dashboards com as métricas existentes).

## 8. Limites e armadilhas

- Labels demais promovidos de resource → séries multiplicadas.
- `rate()` com janela menor que 4× o intervalo de scrape → buracos.
- `histogram_quantile` sobre buckets não agregados por `le` → resultado errado.
- Delta enviado ao Prometheus sem `deltatocumulative`.
- Nomes diferentes entre o que o SDK emite e o que a query usa (tradução de nomes) — confira em Explore antes de escrever regras.
- Loki: labels de alta cardinalidade nos **stream labels** (use structured metadata para `trace_id`, `user_id`).
- Tempo: busca por atributos depende de configuração de colunas dedicadas para performance.

## 9. Grafana Alloy

Distribuição do Collector da Grafana (sucessora do Grafana Agent), com sintaxe própria ("Alloy syntax") e componentes OTel e Prometheus. Use quando o projeto já está na stack Grafana e prefere o agente da Grafana; os conceitos de `collector.md` (ordem de processors, `memory_limiter`, batch, redação, tail sampling) valem igual. Não misture Alloy e Collector fazendo o mesmo papel no mesmo host.

## 10. VictoriaMetrics

Compatível com PromQL (MetricsQL é um superconjunto) e com remote write/OTLP. As receitas da seção 4 funcionam na maioria; alertas via `vmalert` com regras no formato Prometheus.
