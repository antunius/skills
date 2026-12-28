# Prometheus, Grafana and the LGTM stack

Prometheus/Mimir (metrics), Loki (logs), Tempo (traces), Pyroscope (profiles) and Grafana (visualization and alerts), self-hosted or Grafana Cloud. Note on VictoriaMetrics at the end.

## Contents
0. Header
1. Detect
2. Sending
3. Data model peculiarities
3.1 Linking the data sources (metric ↔ trace ↔ log)
4. Query recipes
4.1 Checking a query before it becomes a panel or an alert
5. SLO and alerts
5.1 Creating alerts in Grafana — step by step
5.2 Alert history
6. Dashboards
6.1 Creating and updating dashboards in Grafana — step by step
6.2 Applying dashboards and alerts together
7. Cost and usage
8. Limits and pitfalls
8.1 "It does not show up in Grafana": find the hop that loses the data
9. Grafana Alloy
10. VictoriaMetrics

## 0. Header

- **Checked in:** 2026-11. Prometheus 3.x (native OTLP receiver, UTF-8 names, native histograms), Grafana 11/12 (unified alerting).
- **Docs:** https://prometheus.io/docs/ · https://grafana.com/docs/grafana/latest/alerting/ · https://grafana.com/docs/loki/latest/ · https://grafana.com/docs/tempo/latest/ · https://grafana.com/docs/alloy/latest/

## 1. Detect

`prometheus.yml`, `rules/*.yml`, `alertmanager.yml`, ServiceMonitor/PodMonitor (Prometheus Operator), Helm `kube-prometheus-stack`, `loki`/`tempo`/`mimir` configs, `grafana/provisioning/`, Terraform `grafana_*`, `config.alloy`, `GRAFANA_*` variables, `*.grafana.net` endpoints.

## 2. Sending

| Signal | Recommended path | Alternatives |
|---|---|---|
| Metrics | OTLP → Collector → `prometheusremotewrite` (Prometheus/Mimir) **or** OTLP straight to Prometheus 3 (`--web.enable-otlp-receiver`, endpoint `/api/v1/otlp/v1/metrics`) / Mimir (`/otlp/v1/metrics`) | scraping `/metrics` (Prometheus client or the SDK's Prometheus exporter) |
| Logs | Collector (`filelog`) → `otlphttp` to Loki 3 (`/otlp`) | Alloy, Promtail (legacy) |
| Traces | OTLP → Tempo (4317/4318) | through a Collector/gateway with tail sampling |
| Profiles | Pyroscope SDK/Alloy | |

Grafana Cloud: a single OTLP endpoint (gateway) with basic authentication (instance ID + token) — use the `otlphttp` exporter with `basicauth`.

**To avoid lock-in:** SDKs speaking OTLP with semconv; the Collector decides the destination.

## 3. Data model peculiarities

- **Name translation** (OTel → Prometheus): `.` becomes `_` (or is kept with UTF-8, depending on `otlp.translation_strategy`), the unit becomes a suffix (`_seconds`, `_bytes`), counters gain `_total`. `http.server.request.duration` (s) → `http_server_request_duration_seconds` (+ `_bucket`, `_sum`, `_count`). Check the configured strategy before writing queries.
- **Temporality:** Prometheus expects **cumulative**. Delta needs the `deltatocumulative` processor in the Collector.
- **Histograms:** explicit ones become `_bucket{le=…}`; **OTel exponential → Prometheus native histograms** (enable native histograms; queries without `_bucket`).
- **Resource attributes:** `service.name` (+ `service.namespace`) becomes the `job` label; `service.instance.id` becomes `instance`; the others go to the `target_info` metric, unless they are promoted (`otlp.promote_resource_attributes` in Prometheus, `resource_to_telemetry_conversion` in the exporter). Promote only what is necessary (`deployment.environment.name`, `service.version`) — each promoted label goes on every series.
- **No access to promote** (Prometheus/Collector owned by another team): join with `target_info` in the query. `job`+`instance` identify the process on both sides:
  ```promql
  sum by (deployment_environment_name, http_route) (
    rate(http_server_request_duration_seconds_count{job="checkout"}[5m])
    * on (job, instance) group_left (deployment_environment_name)
      target_info
  )
  ```
  To filter by environment, filter on `target_info{deployment_environment_name="production"}`. In dashboards, create the variable with `label_values(target_info{job="$job"}, deployment_environment_name)`. If `target_info` does not exist, the resource is not arriving — fix it in the SDK first (`attributes.md`, "When you do not control the infra"). In recording/alerting rules the join works the same, but write the result to a recording rule if it is used in many panels.
- **Absent vs empty attribute:** `error_type!=""` selects series with errors; series without errors do not have the label.
- **Correlation:** Loki with `trace_id` in structured metadata; Tempo ↔ Loki ↔ Prometheus through data sources linked to each other (section 3.1).

## 3.1 Linking the data sources (metric ↔ trace ↔ log)

Without these links the on-call engineer copies `trace_id` by hand between screens. Template: `templates/grafana-datasources.yaml` (file provisioning, `provisioning/datasources/`).

| Jump | Configured in | Needs |
|---|---|---|
| metric → trace | Prometheus: `exemplarTraceIdDestinations` | exemplars emitted by the SDK and stored (`--enable-feature=exemplar-storage`) |
| log → trace | Loki: `derivedFields` | `trace_id` in the log |
| trace → logs | Tempo: `tracesToLogsV2` | `service.name` on the span equal to `service_name` in Loki |
| trace → metrics | Tempo: `tracesToMetrics` | attribute → label mapping in `tags` |

What most often goes wrong:
- **One direction only:** trace → logs lives in Tempo and log → trace lives in Loki. Configure both.
- **`$` not escaped:** in the provisioning file, Grafana variables are written `$${…}`. With a single `$` they become an empty environment variable and the link opens a broken query, with no error.
- **`trace_id` in the wrong place:** with OTLP it is structured metadata (`matcherType: label`); with JSON on stdout it is text in the line (regex, and `| json` in the query).
- **Window too tight:** a log is written slightly before or after the span; leave a few minutes of tolerance in `spanStartTimeShift`/`spanEndTimeShift`.
- **`job` with a namespace:** when `service.namespace` exists, `job` is `<namespace>/<name>` and mapping `service.name` → `job` finds nothing.
- **Existing data sources:** use their UIDs. Creating a second Prometheus just to have the links splits dashboards and alerts between the two.

**Check:** `GET /api/datasources/uid/<uid>/health` returns `"status":"OK"` for each one (it proves the connection, not the links). Then, in Explore, open a trace → span → **Related logs** (older versions: *Logs for this span*), and open a log line → **Open trace**.

## 4. Query recipes

Example metric: `http_server_request_duration_seconds` (classic histogram). For a native histogram, replace `…_bucket` with the base metric and remove `le`.

```promql
# 1. Request rate per route
sum by (http_route) (rate(http_server_request_duration_seconds_count{job="checkout"}[5m]))

# 2. Error rate by error.type
sum by (error_type) (rate(http_server_request_duration_seconds_count{job="checkout", error_type!=""}[5m]))
  / ignoring(error_type) group_left
sum(rate(http_server_request_duration_seconds_count{job="checkout"}[5m]))

# 3. p95 / p99 from the histogram
histogram_quantile(0.99, sum by (le) (rate(http_server_request_duration_seconds_bucket{job="checkout"}[5m])))
# native:
histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds{job="checkout"}[5m])))

# 4. Availability SLI (SLO window)
1 - (
  sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout", error_type!=""}[28d]))
  / sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout"}[28d]))
)
# Latency SLI (threshold on a bucket boundary: 1s)
sum(rate(http_server_request_duration_seconds_bucket{job="checkout", http_route="/checkout", le="1"}[28d]))
  / sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout"}[28d]))

# The same SLIs with Micrometer / Spring Boot (POST /orders): there is no error_type; the server's error is 5xx
1 - (
  sum(rate(http_server_requests_seconds_count{application="orders", method="POST", uri="/orders", status=~"5.."}[28d]))
  / sum(rate(http_server_requests_seconds_count{application="orders", method="POST", uri="/orders", status!~"429|499"}[28d]))
)
sum(rate(http_server_requests_seconds_bucket{application="orders", method="POST", uri="/orders", le="1.0"}[28d]))
  / sum(rate(http_server_requests_seconds_count{application="orders", method="POST", uri="/orders"}[28d]))

# 5. Burn rate (SLO 99.5%) over the 1h window — always with the journey's route/operation, never the whole service
(
  sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout", error_type!=""}[1h]))
  / sum(rate(http_server_request_duration_seconds_count{job="checkout", http_route="/checkout"}[1h]))
) / (1 - 0.995)

# 6. Slowest routes (p95)
topk(10, histogram_quantile(0.95,
  sum by (le, http_route) (rate(http_server_request_duration_seconds_bucket{job="checkout"}[5m]))))

# 7. Cardinality: metrics with the most series
topk(20, count by (__name__) ({__name__=~".+"}))
#    series of one service
count({job="checkout"})
```

Also: the Prometheus **Status → TSDB Status** page (top metrics and labels); in Mimir/Grafana Cloud, the cardinality dashboard and the usage page.

```logql
# 8. Logs of a trace (Loki 3 with OTLP: trace_id in structured metadata)
{service_name="checkout"} | trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
# JSON logs through filelog/promtail:
{service_name="checkout"} | json | trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
```

```traceql
# 9. Traces by attribute (Tempo)
{ resource.service.name = "checkout" && span.http.route = "/checkout" && status = error }
{ resource.service.name = "checkout" && duration > 2s }
```

```logql
# 10. Error lines of a service (OTLP: the level is structured metadata; no parsing, cheaper)
{service_name="checkout"} | detected_level="error"
# text and a field of the JSON line; the text filter comes first because it discards lines before the parsing
{service_name="checkout"} |= "timeout" | json | duration_ms > 500

# 11. Lines per route, from a JSON field
sum by (route) (count_over_time({service_name="checkout"} | json | __error__="" [5m]))

# 12. Share of lines that are errors (of the lines, not of the requests)
sum(rate({service_name="checkout"} | detected_level="error" [5m])) / sum(rate({service_name="checkout"}[5m]))

# 13. p95 of a number that only exists in the log
quantile_over_time(0.95, {service_name="checkout"} | json | unwrap duration_ms | __error__="" [5m]) by (route)
```

- `__error__=""` leaves out the lines the parser did not understand. Count them once (`__error__!=""`): if there are many, the result is about only part of the traffic.
- Recipes 11–13 read every line on each refresh: good for investigating, or for a service that has no metric yet. A page alert, an SLI or a permanent panel comes from a metric (`logs.md`, `alerting.md`).

14. **Exemplar → trace:** enable exemplars on the panel (Prometheus with `--enable-feature=exemplar-storage`; Mimir supports them) and configure the "Exemplars → Tempo" link by the `trace_id` label in the Prometheus data source.

Absence and jobs:

```promql
# critical journey at zero when there should be traffic: templates/critical-journeys.rules.yaml
absent_over_time(up{job="checkout"}[10m])                               # stopped reporting (scrape)
absent_over_time(target_info{job="checkout"}[10m])                      # stopped sending (OTLP)
time() - max(nightly_report_last_success_timestamp_seconds) > 26 * 3600 # cron did not run
```

Forecast (disk full within 4 hours, from the trend of the last 6; the second condition avoids firing on a large, half-empty disk that had a burst):

```promql
predict_linear(node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"}[6h], 4 * 3600) < 0
  and node_filesystem_avail_bytes / node_filesystem_size_bytes < 0.4
```

## 4.1 Checking a query before it becomes a panel or an alert

A query with a wrong name **is not an error**: Prometheus answers `success` with an empty list, the panel says "No data" and the alert never fires. Run each query once against real data.

```bash
PROM=http://localhost:9090
# without direct access to Prometheus, go through Grafana (service account token that can query the data source):
#   PROM="$GRAFANA_URL/api/datasources/proxy/uid/prometheus"  and add  -H "Authorization: Bearer $GRAFANA_TOKEN"

# 1. The query: "error" = syntax · "success" with 0 series = name, label or window is wrong
curl -sG "$PROM/api/v1/query" --data-urlencode 'query=sum(rate(http_server_request_duration_seconds_count{job="checkout"}[5m]))' \
  | jq '{status, error, series: (.data.result | length), sample: .data.result[0]}'

# 2. Zero series? What does this service really emit?
curl -sG "$PROM/api/v1/label/__name__/values" --data-urlencode 'match[]={job="checkout"}' | jq -r '.data[]'

# 3. Even that is empty? The filter is what is wrong: which services exist?
curl -s "$PROM/api/v1/label/job/values" | jq -r '.data[]'

# 4. The metric exists: which labels does it have, and with which values?
curl -sG "$PROM/api/v1/series" --data-urlencode 'match[]=http_server_request_duration_seconds_count{job="checkout"}' | jq '.data[:5]'
```

Every query of a dashboard at once (replace the dashboard's variables in the `sed`):

```bash
jq -r '.. | objects | .expr? // empty | gsub("\\s+"; " ")' observability/dashboards/grafana/checkout-overview.json \
  | sed -e 's/\$__rate_interval/5m/g' -e 's/\$__range/1h/g' -e 's/\$env/production/g' -e 's/\$service/checkout/g' -e 's/\$version/.*/g' -e 's/\$route/.*/g' \
  | while IFS= read -r q; do
      printf '%s\t%s\n' "$(curl -sG "$PROM/api/v1/query" --data-urlencode "query=$q" \
        | jq -r 'if .status == "success" then (.data.result | length) else "ERROR " + .error end')" "$q"
    done
```

- **`$` left in a printed query:** a dashboard variable is missing from the `sed`. Inside a label filter it gives no error, only a false 0. **Blank instead of a number:** Prometheus did not answer.
- **Empty can be correct:** `error_type!=""` has no series while there are no errors. Run the same query without the error filter: if that one returns data, the name and the service filter are right.
- **A number is not proof either:** compare the order of magnitude with something known (requests you just sent, the access log).
- **Alert rules:** also run the expression without the threshold (`> 14.4`), because with it an empty result is the normal state.
- **No backend within reach:** list the queries as **not verified**, with the command. For a local application, `gen_dashboard.py --metrics` checks the names against `/metrics`.
- Loki: `GET $LOKI/loki/api/v1/label/service_name/values`. Tempo: `GET $TEMPO/api/search/tag/service.name/values`.

## 5. SLO and alerts

### Generating rules from the SLO

- **Sloth:** translates a spec (close to `slo.yaml`) into recording rules and multi-window alerts:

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

- **Pyrra:** `ServiceLevelObjective` CRD/file with its own SLO UI; generates the same rules.
- Grafana Cloud has native **Grafana SLO** (generates rules and dashboards).

Minimum traffic volume: add `and sum(rate(…_count[1h])) > N` to the generated rules (Sloth allows customization) or use a traffic recording rule.

### The three forms of alerting in Grafana

| Form | Where the rule lives | When to use |
|---|---|---|
| **Grafana-managed** | in Grafana; can query any data source and combine them | default on Grafana self-hosted/Cloud; alerts on Loki/Tempo/SQL; a single place |
| **Data source-managed** | in the Mimir/Loki ruler (or Prometheus), Prometheus rule format | rules generated by Sloth/Pyrra; high volume; evaluation close to the data |
| **Plain Prometheus + Alertmanager** | `rules/*.yml` + `alertmanager.yml` | stack without Grafana alerting |

Contact points and notification policies (routing by `team`/`severity`) live in Grafana (or in Alertmanager).

### How to apply

1. **As code (default):**
   - **File provisioning:** YAML in `provisioning/alerting/` (rules, contact points, policies, templates) loaded when Grafana starts.
   - **Terraform:** `grafana` provider — `grafana_rule_group`, `grafana_contact_point`, `grafana_notification_policy`, `grafana_folder`.
   - **Prometheus/Mimir/Loki rules:** rule files applied with `mimirtool rules sync`/`cortextool` or mounted in Prometheus.
   - Tip: create the alert in the UI, use **Export** (provisioning/HCL format) to get the YAML/Terraform and version it.
2. **Direct API, with confirmation** (`scripts/grafana_apply.py` or the Grafana MCP):
   - Alerts: `GET/POST/PUT /api/v1/provisioning/alert-rules` (and `/folder/{uid}/rule-groups/{group}`), `/api/v1/provisioning/contact-points`, `/api/v1/provisioning/policies`.
   - Dashboards: `POST /api/dashboards/db` (with `overwrite` and `folderUid`), `GET /api/dashboards/uid/{uid}`.
   - Authentication: **service account** token with minimum permission (`Authorization: Bearer $GRAFANA_TOKEN`).
   - Stable UID per rule/dashboard; dry-run (GET + diff) before any write; staging before production.
   - Resources created through provisioning are marked "provisioned" and are not editable in the UI (the `X-Disable-Provenance` header allows editing — avoid it, because it creates divergence from the file).

## 5.1 Creating alerts in Grafana — step by step

A single example used in every format: **fast burn rate of the checkout SLO** (99.5%, 1h and 5m windows, burn rate 14.4, minimum volume of 100 req/h), routed to the `payments` team's on-call.

### Step 1 — Choose the form

- Rules generated by **Sloth/Pyrra** or a high volume of rules → **data source-managed** (Prometheus format, "Data source-managed" section below).
- Other cases → **Grafana-managed** (the rest of this section).

### Step 2 — Prerequisites

1. **UID of the data source** Prometheus/Mimir: `GET /api/datasources` or Connections → Data sources (the URL shows the UID). The examples use `prometheus`.
2. **Folder** for the rules (e.g. `Checkout`): every Grafana-managed rule lives in a folder.
3. **Contact point** and **notification policy** that route by `team` and `severity` (step 4).
4. **Runbook** and **dashboard** already in place, to link in the annotations.

### Step 3 — The rule (file provisioning)

File versioned in `observability/alerts/grafana/checkout-slo.yaml`, mounted in Grafana's `provisioning/alerting/`:

```yaml
apiVersion: 1
groups:
  - orgId: 1
    name: checkout-slo                 # group = rules evaluated together at the same interval
    folder: Checkout
    interval: 1m
    rules:
      - uid: checkout-burn-fast        # stable UID: reapplying updates, does not duplicate
        title: CheckoutErrorBudgetBurnFast
        condition: C                   # refId that decides whether it fires
        data:
          - refId: A                   # burn rate over the long window (1h), with minimum volume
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
          - refId: B                   # burn rate over the short window (5m)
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
          - refId: C                   # condition: both windows above 14.4
            datasourceUid: __expr__
            model:
              refId: C
              type: math
              expression: "$A > 14.4 && $B > 14.4"
        for: 2m
        noDataState: OK                # no traffic is not a burn rate alert; CheckoutStopped covers it
        execErrState: Error
        labels:
          severity: page
          team: payments
          service: checkout
          env: production
        annotations:
          summary: "Checkout consuming the error budget 14x faster than normal"
          description: "Burn rate 1h = {{ humanize $values.A.Value }}, 5m = {{ humanize $values.B.Value }} (SLO 99.5%)."
          runbook_url: "https://git.example.com/org/checkout/blob/main/observability/runbooks/checkout-availability.md"
          __dashboardUid__: checkout-overview
          __panelId__: "2"
```

What most often goes wrong:
- **Annotation templates** in Grafana use `$values.<refId>.Value` (and `$labels`), not Prometheus' `$value`.
- **`noDataState`**: `OK` for alerts with a minimum volume; for **absence** alerts use `Alerting` (or `NoData` with its own routing).
- **`for`** short (1–5m) for a page; longer for a ticket.
- The ticket rule (burn rate 1×, 3d/6h windows) is the same, with other `relativeTimeRange`, windows, threshold and `severity: ticket`.

### Step 4 — Contact point and notification policy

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
          integrationKey: $PAGERDUTY_PAYMENTS_KEY    # Grafana environment variable; never the secret in the file
  - orgId: 1
    name: payments-tickets
    receivers:
      - uid: payments-slack-tickets
        type: slack
        settings:
          url: $SLACK_PAYMENTS_WEBHOOK
policies:
  - orgId: 1
    receiver: default-email                         # default receiver (must exist)
    group_by: [grafana_folder, alertname, service]
    routes:
      - receiver: payments-oncall
        object_matchers: [["team", "=", "payments"], ["severity", "=", "page"]]
      - receiver: payments-tickets
        object_matchers: [["team", "=", "payments"], ["severity", "=", "ticket"]]
```

**Careful:** provisioning `policies` **replaces the entire tree** of the organization's notification policies. If other teams maintain routes in the UI, do not provision the tree — create only your route (through the UI/Terraform, in coordination) or centralize the tree in a single owning file.

**Recurring maintenance** (every Sunday at 2 a.m.) is a mute timing, versioned with the rest; a silence is for a one-off window. Both hold back only the notification: the rule keeps evaluating and the error budget keeps being spent.

```yaml
muteTimes:
  - orgId: 1
    name: weekly-maintenance
    time_intervals:
      - weekdays: [sunday]
        times: [{ start_time: "02:00", end_time: "04:00" }]
        location: America/Sao_Paulo            # without it, the time is UTC
```

In the route: `mute_time_intervals: [weekly-maintenance]`. Mute only the routes of the service under maintenance, never the root. `grafana_apply.py` does not apply `muteTimes`: use file provisioning or Terraform (`grafana_mute_timing`).

### Step 4b — Microsoft Teams as the destination

**Important change:** the *Office 365 Connectors* (webhooks `…webhook.office.com/webhookb2/…`) were **retired by Microsoft** (the legacy ones stopped working around April 2026). The current path is **Workflows (Power Automate)**. If the project still has a `webhook.office.com` URL, treat it as an audit finding and migrate.

**1. Create the channel webhook (once per channel, in Teams):** in the channel → **Workflows** → template **"Post to a channel when a webhook request is received"** (the name may vary by language) → choose the team and channel → copy the generated URL. That URL is a **secret** (whoever has it can post to the channel): keep it in the secrets vault and expose it to Grafana through an environment variable.

**2. Contact point of type `teams`:**

```yaml
# observability/alerts/grafana/notifications.yaml (excerpt)
contactPoints:
  - orgId: 1
    name: payments-teams
    receivers:
      - uid: payments-teams-workflow
        type: teams
        settings:
          url: $TEAMS_PAYMENTS_WORKFLOW_URL          # Workflow URL, through an environment variable
          title: '{{ template "teams.title" . }}'      # optional: notification templates
          message: '{{ template "teams.message" . }}'
```

Terraform:

```hcl
resource "grafana_contact_point" "payments_teams" {
  name = "payments-teams"
  teams {
    url     = var.teams_payments_workflow_url   # sensitive = true on the variable
    title   = "{{ template \"teams.title\" . }}"
    message = "{{ template \"teams.message\" . }}"
  }
}
```

Message templates (`grafana_message_template` or `templates:` in provisioning) define the title and text — include `summary`, current values, `runbook_url` and the dashboard link. The card's appearance cannot be customized from Grafana.

**3. Route:** in the notification policy, point the desired routes to `payments-teams` (e.g. `severity=ticket`, or `severity=page` **in parallel** with PagerDuty/Grafana IRM through `continue: true`).

**4. Test:** the contact point's **Test** button (or fire in staging). If nothing shows up: the Workflow answers **HTTP 202 before posting**, so Grafana does not see failures — look at the flow's **run history** in Power Automate.

**Known limitations:** messages through Workflows may lose the preview/summary that the connectors showed; there are reports of "resolved" messages that do not arrive — test the fire/resolve cycle. Teams **does not wake anyone up**: for `page`, use an on-call tool (PagerDuty, Opsgenie, Grafana IRM) and Teams as a complementary channel.

**Plain Alertmanager / Mimir:** `msteamsv2_configs` receiver (for Workflows URLs; `msteams_configs` was for the old connectors) with `webhook_url_file` pointing to the secret and `send_resolved: true` — check the configuration reference of your Alertmanager version to see whether the receiver exists.

### Step 5 — Apply

**By file (default):** mount `observability/alerts/grafana/` at `/etc/grafana/provisioning/alerting/` and restart Grafana (recent versions also reload through `POST /api/admin/provisioning/alerting/reload`, with admin permission — check in your version).

**Terraform** (equivalent of the rule in step 3):

```hcl
locals {
  # same expressions as queries A and B in step 3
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
      summary     = "Checkout consuming the error budget 14x faster than normal"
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

Contact points and policies: `grafana_contact_point`, `grafana_notification_policy` (the latter also manages the entire tree).

**Direct API (with `scripts/grafana_apply.py`, dry-run and confirmation):**

```bash
# dry-run: what exists today
curl -s -H "Authorization: Bearer $GRAFANA_TOKEN" \
  "$GRAFANA_URL/api/v1/provisioning/alert-rules/checkout-burn-fast"

# create (404 on the GET) or update (PUT .../alert-rules/{uid})
curl -s -X POST -H "Authorization: Bearer $GRAFANA_TOKEN" -H "Content-Type: application/json" \
  "$GRAFANA_URL/api/v1/provisioning/alert-rules" -d @checkout-burn-fast.json
```

The JSON has the same fields as the rule in step 3, plus `folderUID`, `ruleGroup` and `orgID`. The group interval is set with `PUT /api/v1/provisioning/folder/{folderUid}/rule-groups/{group}`. Contact points: `/api/v1/provisioning/contact-points`; policies: `/api/v1/provisioning/policies` (entire tree).

**Through the UI and export:** Alerting → Alert rules → New alert rule, build queries A/B and expression C, test with **Preview**, save and use **More → Export** (provisioning YAML or Terraform HCL) to version it in `observability/alerts/grafana/`. A rule created in the UI remains editable in the UI; a provisioned one does not.

### Step 6 — Verify

0. **Test** each contact point (Teams: also check the Workflow history in Power Automate).
1. **Preview** the rule in the UI (shows the value of A, B and the state of C right now).
2. In **staging**, force the error (e.g. a feature flag that returns 500 for part of the requests) and check: the rule goes to *Pending*, then *Firing* after the `for`, and the notification arrives at the right contact point.
3. Remove the error and check that the alert resolves within a few minutes (the effect of the short window).
4. For **data source-managed** rules, also run `promtool test rules` (template `alert-rules.test.yaml`). Grafana-managed rules have no official unit test: test the PromQL expressions in isolation with `promtool` and the flow in staging.

### Data source-managed (Prometheus format, Mimir/Loki ruler)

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
          summary: "Checkout consuming the error budget 14x faster than normal"
          description: "Error rate of {{ $value | humanizePercentage }} (SLO 99.5%)."
          runbook_url: "https://git.example.com/org/checkout/blob/main/observability/runbooks/checkout-availability.md"
```

Apply: `mimirtool rules sync --address=$MIMIR_URL --id=$TENANT observability/alerts/mimir/*.yaml` (or mount in Prometheus under `rule_files`). They show up in Grafana as data source rules; routing goes through Mimir's Alertmanager or through Grafana, depending on the configuration. Here the templates use `$value` (Prometheus syntax).

## 5.2 Alert history

Needed to review the load of the on-call (`oncall.md`, `scripts/alert_review.py`).

- **Rules evaluated by Prometheus or by the Mimir ruler:** nothing to do. Each rule writes `ALERTS{alertname, alertstate, <labels>}` while it is pending or firing, and it lasts as long as the retention.
- **Grafana-managed rules:** they do not write `ALERTS`. Grafana can write the same thing as `GRAFANA_ALERTS`:

  ```ini
  [unified_alerting.state_history]
  enabled = true
  backend = prometheus
  prometheus_target_datasource_uid = <uid of the Prometheus data source>
  ```

  The target must accept remote write (in Prometheus, `--web.enable-remote-write-receiver`), and the data source must have the right "Prometheus type". The history views of the Grafana UI work only with Loki; to have both, `backend = multiple` with `primary = loki` and `secondaries = prometheus`. History starts on the day it is turned on. It changes a shared server: propose it, do not apply it.
  Then: `alert_review.py --metric GRAFANA_ALERTS`. This path was written from the Grafana documentation; check the first report against the UI.

## 6. Dashboards

- **Format:** Grafana JSON (dashboard schema). In a new project, **plain JSON through provisioning** (`provisioning/dashboards/*.yaml` pointing to a folder of JSONs) or Terraform `grafana_dashboard`.
- **Advanced as-code:** Grafonnet (Jsonnet), Grafana Foundation SDK (Go/TS/Python…), if the project already uses it.
- Variables: `job`/`service_name`, `deployment_environment_name`, `http_route`; deploy annotations by query or API (`POST /api/annotations`).
- Correlation: data links and "Explore → Traces/Logs" configured in the data sources.

## 6.1 Creating and updating dashboards in Grafana — step by step

Example: the **standard dashboard of the checkout service** (`dashboards.md`, section 2), with UID `checkout-overview` — the same one the alert rule in section 5.1 references in `__dashboardUid__`.

### Step 1 — The dashboard JSON

Generate it from `observability/dashboards/checkout-overview.spec.md` (template `dashboard-spec.md`) and save it to `observability/dashboards/grafana/checkout-overview.json`.

**Generated path (recommended for a new project):** copy `templates/dashboard.yaml` to `observability/dashboards/checkout.dashboard.yaml`, adjust it and run:

```bash
pip install 'grafana-foundation-sdk~=0.0.22'     # Python >= 3.11; pinned version (without it pip picks an old release with an epoch)
python scripts/gen_dashboard.py observability/dashboards/checkout.dashboard.yaml          # CREATE/UPDATE/UNCHANGED
python scripts/gen_dashboard.py observability/dashboards/checkout.dashboard.yaml --check  # in CI
```

**Several microservices:** the dashboards that serve all of them come ready in `templates/shared-dashboards/` (`dashboards.md`, section 2.1); this one is the detail of a service with SLOs.

`DSH-*`/`MET-03` warnings on stderr point to panels that break the rules (`dashboards.md`, section 3). Continue to Step 2.

**Manual path** (without Python 3.11 or without the SDK) — skeleton with the fields that matter:

```json
{
  "uid": "checkout-overview",
  "title": "Checkout — overview",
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
    { "id": 2, "type": "timeseries", "title": "Error rate by error.type",
      "description": "If it rises above the red line (SLO target), see the dependencies panel.",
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

- **Fixed `uid`** — it is the dashboard's identity: reapplying with the same UID updates; a new UID creates another one. Never include `id` (it is internal to each Grafana; use `null` or remove it).
- **Fixed panel `id`s** — alerts point to `__panelId__`; renumbering breaks the link.
- `$__rate_interval` instead of a fixed window in `rate()`.
- `schemaVersion`: use what your Grafana exports (Grafana migrates old versions when loading).

### Step 2 — Folder

The same folder as the alert rules (`Checkout`, UID `checkout`) — access is controlled per folder.

### Step 3 — Apply

**By file (default):** a dashboard provider pointing to the folder of JSONs:

```yaml
# observability/dashboards/grafana/provider.yaml → provisioning/dashboards/
apiVersion: 1
providers:
  - name: checkout
    orgId: 1
    folder: Checkout
    folderUid: checkout
    type: file
    disableDeletion: true          # removing the JSON does not delete the dashboard
    allowUiUpdates: false          # UI edits do not survive; change the file
    updateIntervalSeconds: 30      # Grafana rereads the files by itself
    options:
      path: /var/lib/grafana/dashboards/checkout
```

Mount the JSONs at `options.path`; Grafana detects changes at the configured interval (without a restart).

**Terraform:**

```hcl
resource "grafana_dashboard" "checkout_overview" {
  folder      = grafana_folder.checkout.uid
  config_json = file("${path.module}/../observability/dashboards/grafana/checkout-overview.json")
  overwrite   = true
}
```

**Direct API (with `scripts/grafana_apply.py`, dry-run and confirmation):**

```bash
# dry-run: current version (404 = does not exist)
curl -s -H "Authorization: Bearer $GRAFANA_TOKEN" "$GRAFANA_URL/api/dashboards/uid/checkout-overview"

# create/update
curl -s -X POST -H "Authorization: Bearer $GRAFANA_TOKEN" -H "Content-Type: application/json" \
  "$GRAFANA_URL/api/dashboards/db" -d '{
    "dashboard": { ...JSON content..., "id": null },
    "folderUid": "checkout",
    "message": "checkout-overview: dependencies panel (commit abc123)",
    "overwrite": false
  }'
```

- With `"overwrite": false` and the dashboard's `version` field equal to the current one, the API refuses (412) if someone changed the dashboard in the UI since the last read — this is how the script detects manual edits instead of overwriting them. `"overwrite": true` only with a confirmed `--force`.
- `message` shows up in the dashboard's version history: include the commit.
- Folder: `GET /api/folders/checkout`; if 404, `POST /api/folders` with `{"uid": "checkout", "title": "Checkout"}`.

**Through the UI and export:** edit in the UI, then **Share → Export → Save to file** (uncheck "Export for sharing externally" to keep the data source UIDs) and version the JSON.

### Step 4 — Deploy annotations

The dashboard above shows annotations with the `deploy` and `checkout` tags. The deploy pipeline creates each one:

```bash
curl -s -X POST -H "Authorization: Bearer $GRAFANA_TOKEN" -H "Content-Type: application/json" \
  "$GRAFANA_URL/api/annotations" \
  -d "{\"time\": $(date +%s000), \"tags\": [\"deploy\", \"checkout\"], \"text\": \"checkout $VERSION\"}"
```

### Step 5 — Verify

1. The dashboard opens in the right folder, with no panel errors, with units and with the `env` variable defaulting to `production`.
2. The alert rule in section 5.1 shows the link to the panel (and the panel shows the alert state).
3. A test deploy creates the annotation.
4. UI editing: with `allowUiUpdates: false` it is not possible to save; through the API, the next dry-run flags the divergence.

## 6.2 Applying dashboards and alerts together

A single command applies everything in `observability/` to Grafana, in this order (each step depends on the previous one):

| Order | Resource | Why |
|---|---|---|
| 1 | check data sources (the UIDs used exist) | queries with a wrong UID fail silently |
| 2 | folders | dashboards and rules live in folders |
| 3 | dashboards | rules reference `__dashboardUid__`/`__panelId__` |
| 4 | alert rules (groups) | |
| 5 | contact points | policies reference contact points |
| 6 | notification policies | last: they replace the entire tree |

```bash
# dry-run (default): shows the diff of everything, nothing is changed
python scripts/grafana_apply.py --url "$GRAFANA_URL" --path observability/

# apply in staging, then production — requires explicit confirmation from the user in the conversation
python scripts/grafana_apply.py --url "$GRAFANA_STAGING_URL" --path observability/ --apply
```

Equivalents:
- **By file:** mount `observability/dashboards/grafana/` at `provisioning/dashboards/` and `observability/alerts/grafana/` at `provisioning/alerting/`; Grafana loads them in the right order at startup.
- **Terraform:** `grafana_folder` → `grafana_dashboard` → `grafana_rule_group` → `grafana_contact_point` → `grafana_notification_policy`; use references between resources (`grafana_folder.checkout.uid`) so Terraform orders them by itself.

## 7. Cost and usage

- **Self-hosted:** cost = memory/disk (active series and churn dominate Prometheus/Mimir memory). Monitor `prometheus_tsdb_head_series`.
- **Grafana Cloud:** billed by active series (metrics), GB (logs, traces, profiles) and users; usage pages and **Adaptive Metrics** (suggests aggregations for unused series) — check the pricing page.
- Unused metrics: tools such as `mimirtool analyze` (cross-references rules and dashboards with the existing metrics).

## 8. Limits and pitfalls

- Too many labels promoted from the resource → multiplied series.
- `rate()` with a window smaller than 4× the scrape interval → gaps.
- `histogram_quantile` over buckets not aggregated by `le` → wrong result.
- Delta sent to Prometheus without `deltatocumulative`.
- Different names between what the SDK emits and what the query uses (name translation) — check in Explore before writing rules.
- Loki: high-cardinality labels in the **stream labels** (use structured metadata for `trace_id`, `user_id`).
- Tempo: searching by attributes depends on dedicated column configuration for performance.

## 8.1 "It does not show up in Grafana": find the hop that loses the data

Test one hop at a time, from the application to the screen, and stop at the first one that fails. Changing configuration before knowing the hop only adds variables.

**1. Does the application produce it?** Export to the console (`OTEL_TRACES_EXPORTER=console`, `OTEL_METRICS_EXPORTER=console`; Java agent: `logging-otlp`) and send a request. Nothing printed → SDK not started, started after the framework, or sampler off (`languages/<x>.md`).

**2. Does the endpoint accept it?** From where the application runs (inside the container or pod, not from your machine), send an empty request:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$OTEL_EXPORTER_OTLP_ENDPOINT/v1/traces" \
  -H 'Content-Type: application/json' -d '{}'      # with authentication: -H "Authorization: Basic $OTLP_BASIC_AUTH"
```

| Answer | Meaning |
|---|---|
| `200` | network, path and credentials are fine → hop 3 |
| `401` / `403` | wrong credentials, or a token without write permission |
| `404` | wrong path. SDKs append `/v1/traces` to `OTEL_EXPORTER_OTLP_ENDPOINT`, but use `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` exactly as written |
| `000` / no HTTP answer | host, port, TLS or network policy. Common: `localhost` inside a container, or HTTP sent to the gRPC port (4317 is gRPC, 4318 is HTTP) |

The empty body is for traces: Loki answers `422` to an empty log request, which also proves it was reached.

**3. Does the Collector pass it on?** Compare what comes in with what goes out, twice, a few seconds apart:

```bash
curl -s http://localhost:8888/metrics \
  | grep -E '^otelcol_(receiver_(accepted|refused)|exporter_(sent|send_failed|enqueue_failed))_(spans|metric_points|log_records)'
```

| What you see | Where to look |
|---|---|
| `accepted` does not rise | the application sends somewhere else, or the receiver is not in the pipeline of that signal |
| `refused` rises | `memory_limiter`: Collector out of memory |
| `accepted` rises, `sent` does not, no failures | `filter`, sampling, or no exporter in the pipeline |
| `send_failed` or `enqueue_failed` rises | backend down, rejecting, or slow: the reason is in the Collector's log |

The names may end in `_total`, depending on the version. By default the port only answers on the Collector's own `localhost`.

**Grafana Alloy:** the same counters, on port `12345` (`curl -s http://localhost:12345/metrics`), with a `component_id` label that says which component lost the data.

**4. Did the backend store it?** Ask it directly, without Grafana: section 4.1, items 2 and 3, and the Loki and Tempo endpoints at its end. A name that is there but different from the one in the query is the translation in section 3.

**5. Does Grafana read it?** Data source health (section 3.1), then the time range, the environment variable of the dashboard, and the tenant (`X-Scope-OrgID`) in Mimir, Loki and Tempo.

**Only some of it is missing:** traces → sampling (`tracing.md`); a cut-off trace → checklist in `tracing.md` §11; metrics that show up and vanish → delta temporality or a window shorter than 4× the interval (section 8).

Report the hop where it stopped and the evidence (code or counter), not a list of possible causes.

## 9. Grafana Alloy

Grafana's distribution of the Collector (successor of the Grafana Agent), with its own syntax ("Alloy syntax") and OTel and Prometheus components. Use it when the project is already on the Grafana stack and prefers Grafana's agent; the concepts in `collector.md` (processor order, `memory_limiter`, batch, redaction, tail sampling) apply equally. Do not mix Alloy and the Collector doing the same job on the same host.

Each block is a component, and `output`/`forward_to` point to the next one. Minimum for OTLP, with the order of `collector.md` §5:

```alloy
otelcol.receiver.otlp "default" {
	grpc {
		endpoint = "0.0.0.0:4317"
	}

	http {
		endpoint = "0.0.0.0:4318"
	}

	output {
		metrics = [otelcol.processor.memory_limiter.default.input]
		logs    = [otelcol.processor.memory_limiter.default.input]
		traces  = [otelcol.processor.memory_limiter.default.input]
	}
}

otelcol.processor.memory_limiter "default" {
	check_interval         = "1s"
	limit_percentage       = 80
	spike_limit_percentage = 20

	output {
		metrics = [otelcol.processor.batch.default.input]
		logs    = [otelcol.processor.batch.default.input]
		traces  = [otelcol.processor.batch.default.input]
	}
}

otelcol.processor.batch "default" {
	output {
		metrics = [otelcol.exporter.otlphttp.backend.input]
		logs    = [otelcol.exporter.otlphttp.backend.input]
		traces  = [otelcol.exporter.otlphttp.backend.input]
	}
}

otelcol.exporter.otlphttp "backend" {
	client {
		endpoint = sys.env("OTLP_ENDPOINT") // Grafana Cloud: https://otlp-gateway-<region>.grafana.net/otlp
		auth     = otelcol.auth.basic.backend.handler
	}
}

otelcol.auth.basic "backend" {
	username = sys.env("OTLP_USERNAME") // Grafana Cloud: instance ID
	password = sys.env("OTLP_PASSWORD")
}
```

1. **Check the file:** `alloy fmt --test config.alloy` and `alloy validate config.alloy`.
2. **Then start it.** `validate` does not build the components: a configuration it accepts can still fail at startup. Real case, on v1.23.0: the documentation recommends the `client_auth` block in `otelcol.auth.basic`; it passes `validate` and the process stops with `no credential source provided`. Hence the older form above, marked as deprecated.
3. **See the components:** the UI at `http://localhost:12345` shows the graph and the health of each one. "Healthy" means it was built, not that data goes through it: for that, the counters in section 8.1, hop 3.

**Beyond this** (Kubernetes discovery, pod logs, Prometheus scrape, clustering, Fleet Management, modules): use the [component reference](https://grafana.com/docs/alloy/latest/reference/components/) or Grafana's own [`alloy` skill](https://github.com/grafana/skills/tree/main/skills/grafana-core/alloy), if installed. Check what comes from it with steps 1 and 2.

## 10. VictoriaMetrics

Compatible with PromQL (MetricsQL is a superset) and with remote write/OTLP. The recipes in section 4 work in most cases; alerts through `vmalert` with rules in the Prometheus format.
