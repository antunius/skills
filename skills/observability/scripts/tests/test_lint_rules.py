import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import lint_rules  # noqa: E402
from test_scripts import TEMPLATES, run, write  # noqa: E402

GOOD = 'sum(rate(http_server_requests_seconds_count{application="orders",%sstatus!~"5.."}[{{.window}}]))'
TOTAL = 'sum(rate(http_server_requests_seconds_count{application="orders"%s}[{{.window}}]))'


def slo(name="place-order", good=None, total=None, journey="place-order", route='uri="/orders"'):
    good = good or GOOD % (route + "," if route else "")
    total = total or TOTAL % ("," + route if route else "")
    note = f"\n  annotations: {{observability/journey: {journey}}}" if journey else ""
    return f"""apiVersion: openslo/v1
kind: SLO
metadata:
  name: {name}{note}
spec:
  service: orders
  indicator:
    spec:
      ratioMetric:
        good: {{metricSource: {{spec: {{query: '{good}'}}}}}}
        total: {{metricSource: {{spec: {{query: '{total}'}}}}}}
"""


def rules(expr, name="PlaceOrderBurnFast", labels="severity: page, team: orders", record="", notes="runbook_url: x"):
    return f"""groups:
  - name: g
    rules:{record}
      - alert: {name}
        expr: '{expr}'
        labels: {{{labels}}}
        annotations: {{{notes}}}
"""


BURN = ('slo:place_order:error_ratio_rate1h > (14.4 * 0.005) and slo:place_order:error_ratio_rate5m > (14.4 * 0.005) '
        'and on() slo:place_order:requests_1h > 100')


ZERO = 'sum(rate(http_server_requests_seconds_count{uri="/orders"}[10m] offset 1w)) > 0 and on() ' \
       '(sum(rate(http_server_requests_seconds_count{uri="/orders"}[10m])) or vector(0)) == 0'


class TestLintRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def lint(self, **files):
        for name, text in files.items():
            write(os.path.join(self.tmp, name + (".md" if name == "coverage" else ".yaml")), text)
        project, findings = lint_rules.load_project([self.tmp])
        # ALR-17 has its own tests: the rules of the other ones do not bring checks
        return {(f.target, f.code) for f in findings + lint_rules.lint(project) if f.code != "ALR-17"}

    def checks_missing(self, text):
        write(os.path.join(self.tmp, "rules.yaml"), rules(BURN))
        write(os.path.join(self.tmp, "x.checks.yaml"), text)
        project, findings = lint_rules.load_project([self.tmp])
        return {f.code for f in findings + lint_rules.lint(project)} & {"ALR-17", "UNRESOLVED"}

    def test_page_without_checks(self):
        name = lint_rules.load_project([self.write_rules()])[0].alerts[0].name
        body = 'checks:\n  - {name: a, query: up, when: "> 0", means: b, then: c}\n'
        self.assertEqual(set(), self.checks_missing(f"alert: {name}\n{body}"))
        self.assertEqual({"ALR-17"}, self.checks_missing(f"alert: Other\n{body}"))
        self.assertEqual({"ALR-17", "UNRESOLVED"}, self.checks_missing(f"alert: {name}\nchecks: []\n"))

    def write_rules(self):
        path = os.path.join(self.tmp, "rules.yaml")
        write(path, rules(BURN))
        return path

    BARRIERS = "| Tests and CI | no rule | no test sends status FAILED | test |"

    def postmortem(self, by, *actions, barriers=BARRIERS):
        folder = os.path.join(self.tmp, "incidents")
        os.makedirs(folder, exist_ok=True)
        write(os.path.join(folder, "2026-01-14-x.md"), f"# Postmortem: X\n\n| | |\n|---|---|\n| **Detected by** | {by} |\n\n## Actions\n\n"
              "| Action | Type | Owner | Priority | Done when | Changes | Status |\n|---|---|---|---|---|---|---|\n" + "\n".join(actions) +
              (f"\n\n| Barrier | Outcome | Evidence | What changes |\n|---|---|---|---|\n{barriers}\n" if barriers else ""))
        return self.lint()

    def test_postmortem(self):
        good = "| Alert on zero | detect | payments | P1 | fires in the drill | observability/alerts/x.yaml | open |"
        self.assertEqual(set(), self.postmortem("customer", good))
        self.assertEqual({("X", "INC-01")}, self.postmortem("alert"))
        self.assertEqual({("X", "INC-01")}, self.postmortem("alert", good, "| Fix | prevent | <owner> | P1 | x | code | open |"))
        self.assertEqual({("X", "INC-02")}, self.postmortem("customer", "| Fix | prevent | a | P1 | x \\| y | code | open |"))
        self.assertEqual(set(), self.postmortem("alert", "| Fix | prevent | a | P1 | x \\| y | code | open |"))

    def test_postmortem_says_why_nothing_caught_it(self):
        good = "| Alert on zero | detect | payments | P1 | fires in the drill | observability/alerts/x.yaml | open |"
        gap = {("X", "INC-04")}
        self.assertEqual(gap, self.postmortem("alert", good, barriers=""))
        self.assertEqual(gap, self.postmortem("alert", good, barriers="| Audit | bad luck | audits/x.md | none |"))
        self.assertEqual(gap, self.postmortem("alert", good, barriers="| Audit | not run |  | lint in CI |"))
        self.assertEqual(gap, self.postmortem("alert", good, barriers=self.BARRIERS + "\n| Audit | <…> | <…> | <…> |"))
        self.assertEqual(set(), self.postmortem("alert", good, barriers="| Audit | not verified |  | — |"))
        self.assertEqual(set(), self.postmortem("alert", good, barriers="| Audit | `Not run` | no audits/ folder | lint in CI |"))
        # a gap of the analysis does not break the build of a project with older postmortems
        self.postmortem("alert", good, barriers="")
        self.assertEqual(0, run(lint_rules.main, [self.tmp])[0])

    def test_summary_compares_the_times_of_the_postmortems(self):
        folder = os.path.join(self.tmp, "incidents")
        os.makedirs(folder)
        for name, date, detected in (("a", "2026-03-02", "5 min"), ("b", "2026-01-14", "<duration>")):
            write(os.path.join(folder, name + ".md"), f"# Postmortem: {name}\n\n| | |\n|---|---|\n| **Date** | {date} |\n"
                  f"| **Began → detected** | {detected} |\n| **Detected → mitigated** | 20 min |\n")
        out = run(lint_rules.main, [self.tmp, "--summary"])[1]
        self.assertIn("| a | 2026-03-02 | not known | not known | 5 min | 20 min |", out)
        self.assertIn("| b | 2026-01-14 | not known | not known | not known | 20 min |", out)
        self.assertLess(out.index("| b |"), out.index("| a |"))

    def test_the_postmortem_template_is_read(self):
        project = lint_rules.load_project([os.path.join(TEMPLATES, "postmortem.md")])[0]
        self.assertEqual({"INC-01", "INC-04"}, {f.code for f in lint_rules.lint(project)})     # placeholders do not count as filled
        self.assertEqual(1, len(project.postmortems[0].actions))
        self.assertEqual(4, len(project.postmortems[0].barriers))

    def test_templates_are_clean(self):
        paths = [os.path.join(TEMPLATES, f) for f in (
            "slo.yaml", "alert-rules.yaml", "alert-rules.test.yaml", "alert-rules.grafana.yaml", "critical-journeys.yaml",
            "critical-journeys.rules.yaml", "critical-journeys.test.yaml")]
        code, out, _ = run(lint_rules.main, paths)
        self.assertEqual(0, code, out)
        self.assertIn("0 error(s), 1 warning(s)", out)      # ALR-17: only one alert has an example of checks

    def test_good_project(self):
        self.assertEqual(set(), self.lint(slo=slo(), rules=rules(BURN), zero=rules(ZERO, name="PlaceOrderZero")))

    def test_journey_without_a_zero_alert(self):
        self.assertEqual({("place-order", "ALR-12")}, self.lint(slo=slo(), rules=rules(BURN)))
        # another endpoint going to zero, or zero successes, does not say that this journey stopped
        for wrong in (ZERO.replace("/orders", "/carts"), ZERO.replace('uri="/orders"', 'uri="/orders",status="200"')):
            self.assertIn(("place-order", "ALR-12"), self.lint(slo=slo(), rules=rules(BURN), zero=rules(wrong, name="Zero")), wrong)

    def test_critical_journeys_file(self):
        na = "{all_failing: r, no_outcome: r, slow: r, dependency: r, backlog: r, telemetry: r, stuck: r, divergence: r, degraded: r}"
        text = "critical_journeys:\n  - {name: place-order, service: orders, metric: m, confirmed: true, not_applicable: %s}\n"
        base = dict(slo=slo(), rules=rules(BURN), zero=rules(ZERO, name="PlaceOrderZero"))
        self.assertEqual(set(), self.lint(journeys=text % na, **base))
        self.assertEqual({("place-order", "ALR-13")}, self.lint(journeys=text % na.replace("slow: r, ", ""), **base))
        self.assertEqual({("place-order", "ALR-13")}, self.lint(journeys=text % na.replace("slow: r", "slow: ''"), **base))
        self.assertEqual({("place-order", "ALR-13")}, self.lint(journeys=text % na.replace("}", ", typo: r}"), **base))
        self.assertEqual({("place-order", "SLO-08"), ("place-order", "MET-12")}, self.lint(
            journeys=(text % na).replace("metric: m, confirmed: true", "confirmed: false"), **base))

    def test_silent_business_cases_only_warn(self):
        na = "{all_failing: r, no_outcome: r, slow: r, dependency: r, backlog: r, telemetry: r}"
        write(os.path.join(self.tmp, "critical-journeys.yaml"),
              "critical_journeys:\n  - {name: place-order, service: orders, metric: m, confirmed: true, not_applicable: %s}\n" % na)
        write(os.path.join(self.tmp, "slo.yaml"), slo())
        write(os.path.join(self.tmp, "rules.yaml"), rules(BURN))
        write(os.path.join(self.tmp, "zero.yaml"), rules(ZERO, name="PlaceOrderZero"))
        code, out, _ = run(lint_rules.main, [self.tmp])
        self.assertEqual(0, code, out)
        self.assertIn("0 error(s), 4 warning(s)", out)      # stuck, divergence, degraded + ALR-17

    def test_zero_is_never_not_applicable(self):
        text = "critical_journeys:\n  - {name: refund, service: orders, metric: m, confirmed: true, not_applicable: {stopped: r}}\n"
        f = self.lint(journeys=text)
        self.assertIn(("refund", "ALR-12"), f)
        self.assertIn(("refund", "SLO-06"), f)

    def test_failure_case_labels_and_tests(self):
        labels = "severity: page, team: orders, service: orders, journey: place-order, failure_case: %s"
        text = "critical_journeys:\n  - {name: place-order, service: orders, metric: m, confirmed: true}\n"
        cases = {c: rules("sum(a_b) > 1", name="A_" + c, labels=labels % c) for c in lint_rules.FAILURE_CASES}
        # telemetry is one per service: it does not need the journey label
        cases["telemetry"] = cases["telemetry"].replace("journey: place-order, ", "")
        f = self.lint(slo=slo(), rules=rules(BURN), journeys=text, **cases)
        self.assertEqual({("A_" + c, "ALR-14") for c in cases}, f)
        checks = "".join("      - {eval_time: 1m, alertname: A_%s, exp_alerts: %s}\n" % (c, e) for c in cases
                         for e in ("[]", "[{exp_labels: {a: b}}]"))
        self.assertEqual(set(), self.lint(unit="tests:\n  - interval: 1m\n    alert_rule_test:\n" + checks))

    def test_slo_for_the_whole_service(self):
        f = self.lint(slo=slo(name="orders", route="", journey=""))
        self.assertIn(("orders", "SLO-06"), f)
        for not_a_filter in ('uri=~".*"', 'uri!="/health"', 'method="POST"'):
            self.assertIn(("place-order", "SLO-06"), self.lint(slo=slo(route=not_a_filter)), not_a_filter)

    def test_domain_metric_is_already_a_journey(self):
        q = "sum(rate(orders_notifications_total[{{.window}}]))"
        self.assertNotIn(("place-order", "SLO-06"), self.lint(slo=slo(good=q, total=q)))

    def test_sli_on_the_proxy(self):
        q = 'sum(rate(haproxy_backend_http_responses_total{proxy="orders"}[{{.window}}]))'
        self.assertIn(("place-order", "SLO-07"), self.lint(slo=slo(good=q, total=q)))

    def test_proxy_behind_a_recording_rule(self):
        record = "\n      - {record: 'orders:errors:rate5m', expr: 'sum(rate(haproxy_backend_http_responses_total[5m]))'}"
        f = self.lint(slo=slo(good="orders:errors:rate5m", total="orders:errors:rate5m"),
                      rules=rules("orders:errors:rate5m > 1", name="OrdersErrors", record=record))
        self.assertIn(("place-order", "SLO-07"), f)
        self.assertIn(("OrdersErrors", "ALR-10"), f)

    def test_proxy_alert_as_complement(self):
        expr = 'sum(haproxy_backend_active_servers{proxy="orders"}) == 0'
        labeled = "severity: ticket, team: orders, signal_source: proxy"
        self.assertIn(("X", "ALR-10"), self.lint(rules=rules(expr, name="X")))
        self.assertEqual(set(), self.lint(rules=rules(expr, name="X", labels=labeled)))
        whole_app = "sum(haproxy_backend_active_servers) == 0"
        self.assertIn(("X", "ALR-10"), self.lint(rules=rules(whole_app, name="X", labels=labeled)))
        self.assertIn(("XBurnFast", "ALR-10"), self.lint(rules=rules(expr, name="XBurnFast", labels=labeled)))

    def test_proxy_name_in_a_label_value_is_not_a_proxy_metric(self):
        expr = 'rate(container_cpu_usage_seconds_total{container="nginx_app"}[5m]) > 1'
        self.assertEqual(set(), self.lint(rules=rules(expr, name="X")))

    def test_the_proxy_team_monitors_the_proxy(self):
        expr = "sum(rate(haproxy_process_failed_total[5m])) > 1"
        self.assertEqual(set(), self.lint(rules=rules(expr, name="X", labels="severity: page, team: infra, service: haproxy")))

    def test_slo_without_burn_rate(self):
        self.assertIn(("place-order", "ALR-11"), self.lint(slo=slo()))
        # the volume clause of another SLO's alert does not count as coverage
        other = BURN.replace("place_order:error", "follow_order:error")
        self.assertIn(("place-order", "ALR-11"), self.lint(slo=slo(), rules=rules(other, name="FollowOrderBurnFast")))

    def test_inline_burn_rate_matches_by_metric_and_operation(self):
        expr = ('(sum(rate(http_server_requests_seconds_count{uri="%s",status=~"5.."}[1h])) / '
                'sum(rate(http_server_requests_seconds_count{uri="%s"}[1h]))) / (1 - 0.995) > 14.4')
        self.assertNotIn(("place-order", "ALR-11"),
                         self.lint(slo=slo(), rules=rules(expr.replace("%s", "/orders"), name="OrdersBudget")))
        self.assertIn(("place-order", "ALR-11"),
                      self.lint(slo=slo(), rules=rules(expr.replace("%s", "/carts"), name="CartsBudget")))

    def test_runbook_owner_and_volume(self):
        f = self.lint(rules=rules(BURN.split(" and on()")[0], labels="severity: page", notes="summary: x"))
        self.assertIn(("PlaceOrderBurnFast", "ALR-02"), f)
        self.assertIn(("PlaceOrderBurnFast", "ALR-04"), f)

    def test_critical_entry_point_without_slo(self):
        coverage = ("| Point | Type | Crit. | SLO |\n|---|---|:-:|:-:|\n| `POST /orders` | inbound HTTP | C | ❌ |\n"
                    "| `GET /a` | inbound HTTP | N | — |\n| Stripe | outbound HTTP | C | — |\n| `GET /b` | inbound HTTP | C | ✅ |\n")
        self.assertEqual({("`POST /orders`", "SLO-06")}, self.lint(coverage=coverage))

    def test_sloth(self):
        text = ('version: prometheus/v1\nservice: orders\nslos:\n  - name: orders\n    sli:\n      events:\n'
                "        error_query: 'sum(rate(haproxy_backend_http_responses_total[{{.window}}]))'\n"
                "        total_query: 'sum(rate(haproxy_backend_http_responses_total[{{.window}}]))'\n    alerting: {name: X}\n")
        f = self.lint(sloth=text)
        self.assertIn(("orders", "SLO-07"), f)
        self.assertNotIn(("orders", "ALR-11"), f)

    def dashboard(self, title="orders — overview", **exprs):
        panels = [{"title": k, "targets": [{"expr": v}]} for k, v in exprs.items()]
        write(os.path.join(self.tmp, "%d.json" % len(os.listdir(self.tmp))), json.dumps({"title": title, "panels": panels}))

    def test_dashboard_on_the_proxy_or_without_a_filter(self):
        self.dashboard(Traffic="sum(rate(haproxy_frontend_http_requests_total[5m]))", All="sum(rate(http_requests_total[5m]))")
        self.assertEqual({("orders — overview / Traffic", "DSH-07"), ("orders — overview / All", "DSH-07")}, self.lint())

    def test_the_proxy_dashboard_is_allowed(self):
        self.dashboard(title="HAProxy", Traffic="sum(rate(haproxy_frontend_http_requests_total[5m]))")
        self.assertEqual(set(), self.lint())

    def test_dashboard_without_red_per_endpoint(self):
        m, by = 'rate(http_server_requests_seconds_%s{application="orders"}[5m])', "sum by (method, uri) (%s)"
        self.dashboard(Rate=by % (m % "count"), Latency="histogram_quantile(0.95, sum by (le) (%s))" % (m % "bucket"),
                       Pay="sum(rate(http_client_requests_seconds_count{application=\"orders\"}[5m]))")
        project, _ = lint_rules.load_project([self.tmp])
        messages = " | ".join(f.message for f in lint_rules.lint(project))
        self.assertIn("inbound without error rate, latency percentile per endpoint", messages)
        self.assertIn("outbound without rate, error rate, latency percentile per endpoint", messages)
        # the debug dashboard of the same service completes the inbound; the outbound is still missing
        self.dashboard(title="orders — debug", Errors=(by % (m % "count")) + " / " + (by % (m % "count")),
                       Latency="histogram_quantile(0.95, sum by (le, method, uri) (%s))" % (m % "bucket"))
        project, _ = lint_rules.load_project([self.tmp])
        messages = " | ".join(f.message for f in lint_rules.lint(project))
        self.assertNotIn("inbound", messages)
        self.assertIn("outbound without", messages)

    def test_example_dashboard_is_clean(self):
        project, _ = lint_rules.load_project([os.path.join(TEMPLATES, "grafana-dashboard.json")])
        self.assertEqual([], lint_rules.lint(project))
        self.assertEqual(1, len(project.dashboards))

    def test_cli(self):
        write(os.path.join(self.tmp, "slo.yaml"), slo())
        write(os.path.join(self.tmp, "helm.yaml"), "groups:\n  {{- range .Values.x }}\n  - a: [\n")
        code, out, _ = run(lint_rules.main, [self.tmp, "--summary"])
        self.assertEqual(1, code)
        self.assertIn("| place-order | orders | place-order | `http_server_requests_seconds_count` | `uri=/orders` | — (none) |", out)
        self.assertIn("could not be read", out)
        _, out, _ = run(lint_rules.main, [self.tmp, "--format", "json"])
        self.assertEqual(1, json.loads(out)["slos"])


if __name__ == "__main__":
    unittest.main()
