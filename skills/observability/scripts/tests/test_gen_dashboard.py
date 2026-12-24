"""Tests for scripts/gen_dashboard.py.

YAML validation, PromQL and linting run on any Python 3.9+. Generating the JSON needs Python >= 3.11
and grafana-foundation-sdk~=0.0.22; without them, those tests are skipped.

    python3 -m unittest discover -s skills/observability/scripts/tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_scripts import TEMPLATES, FakeGrafana, read, run, write  # noqa: E402

import gen_dashboard  # noqa: E402
import grafana_apply  # noqa: E402
import obs_yaml  # noqa: E402

try:
    gen_dashboard._import_sdk()
    HAS_SDK = True
except gen_dashboard.ConfigError:
    HAS_SDK = False

needs_sdk = unittest.skipUnless(HAS_SDK, "requires Python >= 3.11 and grafana-foundation-sdk~=0.0.22")


def template_config():
    return obs_yaml.load(read(os.path.join(TEMPLATES, "dashboard.yaml")))


def template_slos():
    slos, warnings = gen_dashboard.load_slos([os.path.join(TEMPLATES, "slo.yaml")])
    assert not warnings, warnings
    return slos


def all_exprs(dash):
    for p in gen_dashboard.all_panels(dash):
        for t in p.get("targets") or []:
            yield p["title"], t["expr"]


class TestConfig(unittest.TestCase):
    def test_template_is_valid(self):
        self.assertEqual(gen_dashboard.validate(template_config()), [])

    def test_missing_fields(self):
        errors = gen_dashboard.validate({"service": "x"})
        for key in ("selector", "env_label", "environments", "inbound"):
            self.assertTrue(any(key in e for e in errors), (key, errors))

    def test_inbound_metric_must_be_base(self):
        cfg = dict(template_config(), inbound={"metric": "http_server_request_duration_seconds_bucket"})
        self.assertTrue(any("histogram base name" in e for e in gen_dashboard.validate(cfg)))

    def test_bad_dependency_kind(self):
        cfg = dict(template_config(), dependencies=[{"name": "Redis", "kind": "cache"}])
        self.assertTrue(any("Redis" in e and "kind" in e for e in gen_dashboard.validate(cfg)))
        cfg["dependencies"][0]["metric"] = "redis_client_duration_seconds"
        self.assertTrue(any("DSH-08" in e for e in gen_dashboard.validate(cfg)))   # which label is the operation?
        cfg["dependencies"][0].update(endpoint_labels=["command"], error_match='status="error"')
        self.assertEqual(gen_dashboard.validate(cfg), [])

    def test_panel_requires_unit_and_description(self):
        cfg = dict(template_config(), panels=[{"title": "Queue", "expr": "x", "viz": "pie"}])
        errors = " ".join(gen_dashboard.validate(cfg))
        self.assertIn("DSH-03", errors)
        self.assertIn("what to look for", errors)
        self.assertIn("viz", errors)


FEIGN_CONFIG = obs_yaml.load("""
service: orders
selector: application="orders"
env_label: env
environments: [production]
convention: micrometer
inbound: {}
dependencies:
  - {name: payments (Feign), kind: feign, critical: true, match: 'clientName="com.example.PaymentClient"'}
  - {name: stock (RestClient), kind: http, match: 'client_name="stock.internal"'}
""")
FEIGN_CONFIG["inbound"] = {"latency_threshold": 1}

EXPOSITION = """# TYPE http_server_requests_seconds histogram
http_server_requests_seconds_bucket{method="GET",uri="/orders",status="200",exception="none",le="+Inf"} 1
http_server_requests_seconds_count{method="GET",uri="/orders",status="200",exception="none"} 1
# TYPE http_client_requests_seconds summary
http_client_requests_seconds_count{clientName="com.example.PaymentClient",http_method="POST",http_url="/v1/charges",http_status_code="200"} 1
"""


class TestServiceOnly(unittest.TestCase):
    """DSH-07 and DSH-08: only the service's signals, and all of the RED per endpoint."""

    def errors(self, expr, **panel):
        base = {"title": "X", "unit": "short", "description": "x", "expr": expr}
        return [e for e in gen_dashboard.validate(dict(template_config(), panels=[{**base, **panel}])) if "DSH-07" in e]

    def test_proxy_is_refused(self):
        for expr in ('sum(rate(haproxy_backend_http_responses_total{proxy="checkout"}[5m]))',
                     'sum(rate(nginx_ingress_controller_requests{ {{selector}} }[5m]))'):
            self.assertEqual(1, len(self.errors(expr)), expr)
        cfg = dict(template_config(), inbound={"metric": "haproxy_backend_response_time_seconds"})
        self.assertTrue(any("DSH-07" in e for e in gen_dashboard.validate(cfg)))

    def test_query_must_filter_the_service(self):
        self.assertEqual(1, len(self.errors("sum(rate(jvm_gc_pause_seconds_count[$__rate_interval]))")))
        self.assertEqual(1, len(self.errors('sum(jvm_memory_used_bytes{area="heap",env="$env"})')))
        for ok in ("sum(jvm_memory_used_bytes{ {{selector}}, area=\"heap\"})", 'sum(process_cpu_usage{container="checkout-api"})'):
            self.assertEqual([], self.errors(ok), ok)

    def test_declared_resource(self):
        expr = 'max(rabbitmq_queue_messages_ready{queue="orders"})'
        self.assertEqual(1, len(self.errors(expr)))
        self.assertEqual([], self.errors(expr, service_filter='queue="orders"'))

    def test_micrometer_and_feign_labels(self):
        self.assertEqual([], gen_dashboard.validate(FEIGN_CONFIG))
        feign, spring = (gen_dashboard.dependency_queries(FEIGN_CONFIG, d) for d in FEIGN_CONFIG["dependencies"])
        self.assertIn("sum by (http_method, http_url)", feign["requests"])
        self.assertIn('http_status_code!~"[123].."', feign["errors"])
        self.assertIn('clientName="com.example.PaymentClient"', feign["p99"])
        self.assertIn("sum by (method, uri)", spring["requests"])
        self.assertIn("outcome!~", spring["errors"])
        self.assertIn('status=~"5.."', gen_dashboard.red_queries(FEIGN_CONFIG)["errors"])
        self.assertNotIn("error_type!", json.dumps([feign, spring, gen_dashboard.red_queries(FEIGN_CONFIG)]))

    def test_route_label_of_older_yamls_still_works(self):
        cfg = dict(template_config(), inbound={"metric": "http_server_request_duration_seconds", "route_label": "path_template"})
        self.assertEqual(["http_request_method", "path_template"], gen_dashboard.signal(cfg).endpoint_labels)

    def test_invalid_convention(self):
        self.assertTrue(any("convention" in e for e in gen_dashboard.validate(dict(FEIGN_CONFIG, convention="statsd"))))

    def test_missing_series(self):
        missing = gen_dashboard.missing_series(FEIGN_CONFIG, EXPOSITION)
        self.assertEqual(2, len(missing), missing)
        self.assertIn("payments (Feign): http_client_requests_seconds has no buckets", missing[0])
        self.assertIn('no series of http_client_requests_seconds with client_name="stock.internal"', missing[1])
        wrong = dict(FEIGN_CONFIG, dependencies=[{"name": "payments", "kind": "http"}])
        self.assertIn("has no label method, uri, outcome", " ".join(gen_dashboard.missing_series(wrong, EXPOSITION)))

    def test_feign_clients_left_out(self):
        tmp = tempfile.mkdtemp()
        try:
            write(os.path.join(tmp, "A.java"), '@FeignClient(name = "payments", url = "${x.url}")\npublic interface PaymentClient {}\n')
            write(os.path.join(tmp, "B.kt"), '@FeignClient("fraud")\ninterface FraudApi\n')
            missing = gen_dashboard.missing_clients(FEIGN_CONFIG, tmp)
            self.assertEqual(1, len(missing), missing)
            self.assertIn("FraudApi (fraud)", missing[0])
        finally:
            shutil.rmtree(tmp)


class TestBusinessSeparation(unittest.TestCase):
    """DSH-06: the service dashboard carries no business metric."""

    def test_template_has_no_business_panels(self):
        self.assertEqual(gen_dashboard.business_warnings(template_config()), [])

    def test_business_panel_warns(self):
        cfg = dict(template_config(), panels=[{
            "title": "Orders per minute", "unit": "short", "description": "x",
            "expr": "sum(rate(checkout_orders_created_total{ {{selector}} }[5m]))"}])
        warnings = gen_dashboard.business_warnings(cfg)
        self.assertEqual(len(warnings), 1)
        self.assertIn("DSH-06", warnings[0])
        self.assertIn("checkout_orders_created_total", warnings[0])

    def test_business_in_queries_list_warns(self):
        cfg = dict(template_config(), panels=[{
            "title": "Logins", "unit": "short", "description": "x",
            "queries": [{"expr": "sum(rate(http_server_request_duration_seconds_count{ {{selector}} }[5m]))"},
                        {"expr": "sum(rate(auth_logins_total{ {{selector}} }[5m]))"}]}])
        warnings = gen_dashboard.business_warnings(cfg)
        self.assertEqual(len(warnings), 1)
        self.assertIn("auth_logins_total", warnings[0])
        self.assertNotIn("http_server", warnings[0])

    def test_technical_panels_do_not_warn(self):
        cfg = dict(template_config(), panels=[
            {"title": "Payment latency", "unit": "s", "description": "x",
             "expr": "histogram_quantile(0.95, sum by (le) (rate(checkout_payment_duration_seconds_bucket[5m])))"},
            {"title": "Targets", "unit": "short", "description": "x", "expr": "sum(up{job=\"checkout\"})"},
            {"title": "Lag", "unit": "short", "description": "x",
             "expr": "sum by (topic) (kafka_consumergroup_lag{group=\"x\"}) offset 1h"}])
        self.assertEqual(gen_dashboard.business_warnings(cfg), [])

    def test_technical_prefixes_silence(self):
        panel = {"title": "Cache", "unit": "short", "description": "x",
                 "expr": "sum(rate(cache_hits_total{ {{selector}} }[5m]))"}
        cfg = dict(template_config(), panels=[panel])
        self.assertEqual(len(gen_dashboard.business_warnings(cfg)), 1)
        cfg["technical_prefixes"] = ["cache_"]
        self.assertEqual(gen_dashboard.validate(cfg), [])
        self.assertEqual(gen_dashboard.business_warnings(cfg), [])

    def test_technical_prefixes_must_be_list(self):
        cfg = dict(template_config(), technical_prefixes="cache_")
        self.assertTrue(any("technical_prefixes" in e for e in gen_dashboard.validate(cfg)))


class TestQueries(unittest.TestCase):
    def setUp(self):
        self.cfg = template_config()

    def test_selector_has_env_and_version(self):
        self.assertEqual(gen_dashboard.selector(self.cfg),
                         'job="checkout",deployment_environment_name="$env",service_version=~"$version"')
        cfg = dict(self.cfg)
        cfg.pop("version_label")
        self.assertNotIn("$version", gen_dashboard.selector(cfg))

    def test_red_and_dependency_queries(self):
        red = gen_dashboard.red_queries(self.cfg)
        exprs = list(red.values())
        dep = gen_dashboard.dependency_queries(self.cfg, self.cfg["dependencies"][1])
        self.assertIn("db_client_operation_duration_seconds_count", dep["errors"])
        self.assertIn('db_system_name="postgresql"', dep["errors"])
        for e in exprs + list(dep.values()):
            self.assertIn('deployment_environment_name="$env"', e)
            self.assertEqual(gen_dashboard.lint_expr(e), [], e)

    def test_slo_queries(self):
        slo = template_slos()[0]
        q = gen_dashboard.slo_queries(slo)
        self.assertNotIn("{{.window}}", "".join(q.values()))
        self.assertIn("[28d]", q["sli"])
        self.assertIn("[1h]", q["burn_1h"])
        self.assertIn("[6h]", q["burn_6h"])
        self.assertTrue(q["burn_1h"].endswith("/ 0.005"), q["burn_1h"])

    def test_lint(self):
        self.assertTrue(gen_dashboard.lint_expr("sum(http_server_request_duration_seconds_count)"))
        self.assertTrue(gen_dashboard.lint_expr("sum(orders_created_total)"))
        avg = ("sum(rate(http_server_request_duration_seconds_sum[5m])) / "
               "sum(rate(http_server_request_duration_seconds_count[5m]))")
        self.assertTrue(any("MET-03" in p for p in gen_dashboard.lint_expr(avg)))
        # semconv UpDownCounter ending in _count is an instantaneous value: not DSH-04
        self.assertEqual(gen_dashboard.lint_expr('sum(db_client_connection_count{state="used"})'), [])

    def test_unsupported_slo_is_warning(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "slo.yaml")
            write(path, "apiVersion: openslo/v1\nkind: SLO\nmetadata: {name: x}\n"
                        "spec:\n  indicator:\n    spec:\n      thresholdMetric: {}\n")
            slos, warnings = gen_dashboard.load_slos([path])
            self.assertEqual(slos, [])
            self.assertTrue(any("ratioMetric" in w for w in warnings))
        finally:
            shutil.rmtree(tmp)


@needs_sdk
class TestBuild(unittest.TestCase):
    def setUp(self):
        self.result = gen_dashboard.build(template_config(), template_slos())
        self.dash = self.result.dashboard

    def test_identity(self):
        self.assertEqual(self.dash["uid"], "checkout-overview")
        self.assertIn("managed-by-code", self.dash["tags"])
        self.assertIn("Owner: team-payments", self.dash["description"])
        self.assertEqual(self.dash["graphTooltip"], 1)
        self.assertEqual([v["name"] for v in self.dash["templating"]["list"]], ["env", "version", "route"])
        self.assertEqual(self.dash["templating"]["list"][0]["current"]["value"], "production")

    def test_sections_and_types(self):
        rows = [p["title"] for p in self.dash["panels"] if p["type"] == "row"]
        self.assertEqual(rows, ["SLOs", "Inbound (RED per endpoint)", "Outbound: Stripe API (critical)",
                                "Outbound: PostgreSQL (critical)", "Outbound: orders (producer) (critical)", "Saturation"])
        types = {p["type"] for p in self.dash["panels"]}
        self.assertTrue({"stat", "gauge", "timeseries", "heatmap", "table"} <= types, types)
        # no legacy panels (Angular)
        self.assertFalse(types & {"graph", "singlestat"})

    def test_every_panel_has_unit_description_and_unique_id(self):
        ids = [p["id"] for p in gen_dashboard.all_panels(self.dash)]
        self.assertEqual(len(ids), len(set(ids)))
        for p in self.dash["panels"]:
            if p["type"] == "row":
                continue
            self.assertTrue(p["fieldConfig"]["defaults"].get("unit"), p["title"])
            self.assertTrue(p.get("description"), p["title"])

    def test_queries_follow_rules(self):
        for title, expr in all_exprs(self.dash):
            self.assertEqual(gen_dashboard.lint_expr(expr), [], (title, expr))
            if "per SLO" not in title:
                self.assertIn("$env", expr, title)

    def test_no_overlap(self):
        boxes = [(p["gridPos"], p["title"]) for p in self.dash["panels"]]
        for i, (a, ta) in enumerate(boxes):
            self.assertLessEqual(a["x"] + a["w"], 24, ta)
            for b, tb in boxes[i + 1:]:
                overlap = (a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
                           and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"])
                self.assertFalse(overlap, (ta, tb))

    def test_critical_dependencies_first(self):
        cfg = template_config()
        cfg["dependencies"].insert(0, {"name": "OpenAI", "kind": "http", "match": 'server_address="api.openai.com"'})
        dash = gen_dashboard.build(cfg, template_slos()).dashboard
        titles = [p["title"] for p in gen_dashboard.all_panels(dash) if "— Error rate" in p["title"]]
        self.assertTrue(titles[-1].startswith("OpenAI"), titles)

    def test_annotation_and_links_visible(self):
        ann = self.dash["annotations"]["list"][0]
        self.assertEqual(ann["target"]["tags"], ["deploy", "checkout"])
        self.assertNotIn("placement", ann)
        self.assertTrue(self.dash["links"])
        self.assertTrue(all("placement" not in link for link in self.dash["links"]))

    def test_heatmap_and_burn_rate(self):
        by_title = {p["title"]: p for p in self.dash["panels"]}
        hm = by_title["Latency distribution"]
        self.assertFalse(hm["options"]["calculate"])
        self.assertEqual(hm["targets"][0]["format"], "heatmap")
        burn = by_title["Burn rate 1h per SLO"]
        self.assertEqual(len(burn["targets"]), len(template_slos()))      # one series per journey SLO
        steps = [s["value"] for s in burn["fieldConfig"]["defaults"]["thresholds"]["steps"]]
        self.assertEqual(steps, [None, 14.4])
        self.assertEqual(burn["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"]["mode"], "line")

    def test_panel_budget_warning(self):
        cfg = template_config()
        cfg["dependencies"] = [{"name": f"svc{i}", "kind": "http", "critical": i < 4} for i in range(9)]
        result = gen_dashboard.build(cfg, template_slos())
        self.assertFalse(any("DSH-01" in w for w in result.warnings), result.warnings)      # the excess is collapsed
        rows = [p for p in result.dashboard["panels"] if p["title"].startswith("Outbound")]
        self.assertEqual([False] * 2 + [True] * 7, [bool(p["collapsed"]) for p in rows])
        self.assertTrue(all(len(p["panels"]) == 3 for p in rows[2:]))
        cfg["panels"] = cfg["saturation"] * 4
        result = gen_dashboard.build(cfg, template_slos())
        self.assertTrue(any("DSH-01" in w for w in result.warnings), result.warnings)
        self.assertFalse(any("DSH-01" in w for w in self.result.warnings), self.result.warnings)

    def test_every_client_has_the_three_signals_per_endpoint(self):
        for cfg in (template_config(), FEIGN_CONFIG):
            dash = gen_dashboard.build(cfg, []).dashboard
            exprs = {}
            for title, expr in all_exprs(dash):
                exprs.setdefault(title, []).append(expr)
            for dep in [None, *cfg["dependencies"]]:
                prefix = f"{dep['name']} — " if dep else ""
                by = ", ".join(gen_dashboard.signal(cfg, dep).endpoint_labels)
                for panel in ("Rate per endpoint", "Error rate per endpoint", "Latency p95 / p99 per endpoint"):
                    for expr in exprs[prefix + panel]:
                        self.assertIn(by + ")", expr)
                self.assertEqual(2, len(exprs[prefix + "Latency p95 / p99 per endpoint"]))

    def test_example_json_is_up_to_date(self):
        """templates/grafana-dashboard.json = dashboard.yaml + slo.yaml through the generator."""
        self.assertEqual(gen_dashboard.render(self.dash), read(os.path.join(TEMPLATES, "grafana-dashboard.json")))

    def test_deterministic(self):
        again = gen_dashboard.build(template_config(), template_slos()).dashboard
        self.assertEqual(gen_dashboard.render(self.dash), gen_dashboard.render(again))


@needs_sdk
class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.obs = os.path.join(self.tmp, "observability")
        os.makedirs(os.path.join(self.obs, "dashboards"))
        os.makedirs(os.path.join(self.obs, "slo"))
        self.cfg = os.path.join(self.obs, "dashboards", "checkout.dashboard.yaml")
        shutil.copy(os.path.join(TEMPLATES, "dashboard.yaml"), self.cfg)
        shutil.copy(os.path.join(TEMPLATES, "slo.yaml"), os.path.join(self.obs, "slo", "checkout.yaml"))
        self.out = os.path.join(self.obs, "dashboards", "grafana", "checkout-overview.json")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_create_unchanged_check(self):
        code, out, err = run(gen_dashboard.main, [self.cfg])
        self.assertEqual(code, 0, err)
        self.assertIn("CREATE", out)
        self.assertEqual(json.loads(read(self.out))["uid"], "checkout-overview")
        code, out, _ = run(gen_dashboard.main, [self.cfg])
        self.assertIn("UNCHANGED", out)
        self.assertEqual(run(gen_dashboard.main, [self.cfg, "--check"])[0], 0)

    def test_check_detects_drift(self):
        run(gen_dashboard.main, [self.cfg])
        write(self.cfg, read(self.cfg).replace("latency_threshold: 1", "latency_threshold: 0.5"))
        code, _, err = run(gen_dashboard.main, [self.cfg, "--check"])
        self.assertEqual(code, 1)
        self.assertIn("out of date", err)

    def test_invalid_config_exit_2(self):
        write(self.cfg, "service: checkout\n")
        code, _, err = run(gen_dashboard.main, [self.cfg])
        self.assertEqual(code, 2)
        self.assertIn("selector", err)

    def test_missing_slo_file_exit_2(self):
        shutil.rmtree(os.path.join(self.obs, "slo"))
        code, _, err = run(gen_dashboard.main, [self.cfg])
        self.assertEqual(code, 2)
        self.assertIn("SLO not found", err)

    def test_grafana_apply_accepts_output(self):
        run(gen_dashboard.main, [self.cfg])
        shutil.copy(os.path.join(TEMPLATES, "grafana-dashboard-provider.yaml"),
                    os.path.join(self.obs, "dashboards", "grafana", "provider.yaml"))
        fake = FakeGrafana()
        saved = os.environ.get("GRAFANA_TOKEN")
        os.environ["GRAFANA_TOKEN"] = "tok"
        try:
            args = ["--url", fake.url, "--path", self.obs, "--only", "dashboards"]
            code, out, err = run(grafana_apply.main, args)
            self.assertEqual(code, 0, out + err)
            self.assertIn("checkout-overview", out)
            self.assertEqual(fake.writes, [])
            code, out, err = run(grafana_apply.main, args + ["--apply"])
            self.assertEqual(code, 0, out + err)
            self.assertIn("checkout-overview", fake.dashboards)
        finally:
            fake.stop()
            if saved is None:
                os.environ.pop("GRAFANA_TOKEN", None)
            else:
                os.environ["GRAFANA_TOKEN"] = saved


if __name__ == "__main__":
    unittest.main()
