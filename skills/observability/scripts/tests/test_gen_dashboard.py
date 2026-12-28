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
        self.assertEqual(rows, ["Health", "Inbound (RED per endpoint)", "Consumers", "Outbound (RED per dependency)",
                                "Saturation"])
        types = {p["type"] for p in self.dash["panels"]}
        self.assertTrue({"stat", "timeseries", "table"} <= types, types)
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

    def test_every_panel_answers_a_question(self):
        """DSH-09, in every ready-made panel: one service, shared and overview, with all the optional blocks."""
        everything = {"blocks": ["disk", "network", "circuit_breaker"]}
        dashes = [gen_dashboard.build(dict(template_config(), **everything), template_slos()).dashboard]
        for convention in ("otel", "micrometer"):
            cfg = dict(gen_dashboard.load_config(os.path.join(SHARED, f"{convention}.dashboard.yaml")), **everything)
            dashes += [gen_dashboard.build(cfg, []).dashboard, gen_dashboard.build_overview(cfg).dashboard]
        for dash in dashes:
            for p in gen_dashboard.all_panels(dash):
                if p["type"] != "row":
                    self.assertTrue(gen_dashboard.asks(p["description"]), (dash["uid"], p["title"], p["description"]))

    def test_a_free_panel_without_a_question_is_a_warning(self):
        panel = {"title": "Cache", "unit": "short", "description": "Cache size.", "expr": "sum(cache_size{ {{selector}} })"}
        found = lambda p: [w for w in gen_dashboard.build(dict(template_config(), panels=[p]), template_slos()).warnings if "DSH-09" in w]
        self.assertEqual(1, len(found(panel)))
        self.assertEqual([], found(dict(panel, description="Is the cache full? At the limit = evictions.")))

    def test_queries_follow_rules(self):
        for title, expr in all_exprs(self.dash):
            self.assertEqual(gen_dashboard.lint_expr(expr), [], (title, expr))
            if "SLO" not in title:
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
        titles = [p["title"] for p in gen_dashboard.all_panels(gen_dashboard.build(cfg, template_slos()).dashboard)]
        self.assertGreater(titles.index("OpenAI"), titles.index("PostgreSQL (critical)"))

    def test_annotation_and_links_visible(self):
        ann = self.dash["annotations"]["list"][0]
        self.assertEqual(ann["target"]["tags"], ["deploy", "checkout"])
        self.assertNotIn("placement", ann)
        self.assertTrue(self.dash["links"])
        self.assertTrue(all("placement" not in link for link in self.dash["links"]))

    def test_failures_say_where_and_why(self):
        for cfg, cause in ((template_config(), "error_type"), (FEIGN_CONFIG, "exception")):
            panels = {p["title"]: p for p in gen_dashboard.all_panels(gen_dashboard.build(cfg, []).dashboard)}
            sig = gen_dashboard.signal(cfg)
            for title, match, label, column in (("Failure causes", sig.error_match, cause, "Cause"),
                                                ("Refused requests (4xx)", sig.client_match, sig.client_by[0], "Status")):
                p = panels[title]
                renames = p["transformations"][-1]["options"]["renameByName"]
                self.assertEqual(("Endpoint", column), (renames["endpoint"], renames[column.lower()]))
                for t in p["targets"]:
                    self.assertIn(match, t["expr"])
                    for x in (label, *sig.endpoint_labels):
                        self.assertIn(x, t["expr"], title)
                    self.assertEqual(t["expr"].count("[$__range]"), t["expr"].count("[$__range] @ end()"))
            order = panels["Refused requests (4xx)"]["transformations"][-1]["options"]["indexByName"]
            self.assertLess(order["Value"], order["Trend #B"])          # with one instant query Grafana does not number it
            p99 = panels["Failure causes"]["targets"][3]["expr"]        # a timeout shows in the latency of the failures
            self.assertIn("histogram_quantile(0.99", p99)
            self.assertNotIn(sig.ok_match, p99)

    def test_trends_of_errors_start_at_zero(self):
        # with the automatic scale of the sparkline a constant 100% is drawn at the bottom, like a zero
        for dash in (self.dash, gen_dashboard.build_overview(
                gen_dashboard.load_config(os.path.join(SHARED, "otel.dashboard.yaml"))).dashboard):
            found = [(p["title"], o) for p in gen_dashboard.all_panels(dash) for o in p.get("fieldConfig", {}).get("overrides", [])
                     if o["matcher"]["options"] == "Error trend"]
            self.assertTrue(found)
            for title, o in found:
                self.assertIn({"id": "min", "value": 0}, o["properties"], title)

    def test_slos_and_burn_rate(self):
        by_title = {p["title"]: p for p in self.dash["panels"]}
        slo_table = by_title["SLOs"]                                       # one row per SLO, one column per question
        self.assertEqual(5, len(slo_table["targets"]))
        for slo in template_slos():
            self.assertTrue(all(f'"{slo.title}"' in t["expr"] for t in slo_table["targets"]), slo.title)
        burn = by_title["Burn rate 1h per SLO"]
        self.assertEqual(len(burn["targets"]), len(template_slos()))      # one series per journey SLO
        steps = [s["value"] for s in burn["fieldConfig"]["defaults"]["thresholds"]["steps"]]
        self.assertEqual(steps, [None, 14.4])
        self.assertEqual(burn["fieldConfig"]["defaults"]["custom"]["thresholdsStyle"]["mode"], "line")

    def test_panel_budget(self):
        cfg = template_config()
        cfg["dependencies"] = [{"name": f"svc{i}", "kind": "http", "critical": i < 4} for i in range(9)]
        result = gen_dashboard.build(cfg, template_slos())
        self.assertFalse(any("DSH-01" in w for w in result.warnings), result.warnings)      # the excess is collapsed
        row = next(p for p in result.dashboard["panels"] if p["title"].startswith("Outbound"))
        self.assertTrue(row["collapsed"])
        self.assertEqual(9, len(row["panels"]))
        cfg["panels"] = [{"title": f"S{i}", "unit": "short", "description": "x",
                          "expr": "sum(process_cpu_usage{ {{selector}} })"} for i in range(12)]
        result = gen_dashboard.build(cfg, template_slos())
        self.assertTrue(any("DSH-01" in w for w in result.warnings), result.warnings)
        self.assertFalse(any("DSH-01" in w for w in self.result.warnings), self.result.warnings)

    def test_every_client_has_the_three_signals_per_endpoint(self):
        for cfg in (template_config(), FEIGN_CONFIG):
            panels = {p["title"]: p for p in gen_dashboard.all_panels(gen_dashboard.build(cfg, []).dashboard)}
            for dep in [None, *cfg["dependencies"]]:
                title = "Endpoints" if dep is None else dep["name"] + (" (critical)" if dep.get("critical") else "")
                exprs = [t["expr"] for t in panels[title]["targets"]]
                by = ", ".join(gen_dashboard.signal(cfg, dep).endpoint_labels)
                self.assertTrue(all(by + ")" in e and "topk" not in e and e.startswith("sum by (endpoint) (label_join(") for e in exprs), title)
                self.assertTrue(any("histogram_quantile(0.99" in e for e in exprs), title)
                self.assertTrue(any(" / sum by" in e for e in exprs), title)
                self.assertTrue(any("quantile" not in e and " / " not in e for e in exprs), title)

    def test_a_table_with_a_single_row_is_joined(self):
        # Grafana reads an instant result with one row as a time series, unless its Time is removed first
        seen = 0
        for p in gen_dashboard.all_panels(self.dash):
            if p["type"] != "table" or "timeSeriesTable" not in [t["id"] for t in p["transformations"]]:
                continue
            seen += 1
            instants = [t["refId"] for t in p["targets"] if t.get("instant")]
            self.assertEqual(["filterFieldsByName", "timeSeriesTable", "joinByField", "organize"],
                             [t["id"] for t in p["transformations"]], p["title"])
            self.assertEqual(f"/^(?:{'|'.join(instants)})$/", p["transformations"][0]["filter"]["options"], p["title"])
        self.assertTrue(seen)

    def test_no_traffic_is_not_green(self):
        # 0/0 = NaN: with only thresholds Grafana paints it with the base color, green
        for p in gen_dashboard.all_panels(self.dash):
            for o in p.get("fieldConfig", {}).get("overrides", []):
                props = {x["id"]: x["value"] for x in o["properties"]}
                if props.get("thresholds"):
                    self.assertEqual("null+nan", props["mappings"][0]["options"]["match"], p["title"])

    def test_tables_name_every_column(self):
        for p in gen_dashboard.all_panels(self.dash):
            if p["type"] != "table":
                continue
            renames = p["transformations"][-1]["options"]["renameByName"]
            for t in p["targets"]:
                prefix = "Value" if t.get("instant") else "Trend"
                self.assertIn(f"{prefix} #{t['refId']}", renames, p["title"])

    def test_example_json_is_up_to_date(self):
        """templates/grafana-dashboard.json = dashboard.yaml + slo.yaml through the generator."""
        self.assertEqual(gen_dashboard.render(self.dash), read(os.path.join(TEMPLATES, "grafana-dashboard.json")))

    def test_deterministic(self):
        again = gen_dashboard.build(template_config(), template_slos()).dashboard
        self.assertEqual(gen_dashboard.render(self.dash), gen_dashboard.render(again))


class TestPresets(unittest.TestCase):
    """Consumers, runtime and pods without PromQL in the YAML."""

    def test_worker_needs_no_inbound(self):
        cfg = dict(template_config())
        cfg.pop("inbound")
        self.assertEqual([], gen_dashboard.validate(cfg))
        cfg["consumers"] = []
        self.assertTrue(any("inbound" in e for e in gen_dashboard.validate(cfg)))

    def test_invalid_values(self):
        for key, value, text in (("runtime", "cobol", "runtime"), ("kubernetes", {"pods": "x"}, "kubernetes"),
                                 ("consumers", [{"match": 'x="y"'}], "name"),
                                 ("consumers", [{"name": "q", "lag": {"expr": "max(x)"}}], "unit")):
            errors = gen_dashboard.validate(dict(template_config(), **{key: value}))
            self.assertTrue(any(text in e for e in errors), (key, value, errors))

    def test_lag_must_belong_to_the_service(self):
        cfg = dict(template_config(), consumers=[
            {"name": "q", "lag": {"expr": 'max(queue_age_seconds{env="$env"})', "unit": "s"}}])
        self.assertTrue(any("DSH-07" in e for e in gen_dashboard.validate(cfg)))

    def test_every_preset_filters_service_and_environment(self):
        for convention in ("otel", "micrometer"):
            cfg = dict(template_config(), convention=convention)
            panels = gen_dashboard.saturation_panels(cfg)
            self.assertEqual(2, len(panels))
            for p in panels:
                self.assertTrue(p["unit"] and p["description"] and p["no_data"], p["title"])
                self.assertEqual([], gen_dashboard._validate_scope(p, "x", "checkout"), p["title"])
            exprs = [e for p in panels for e in gen_dashboard.panel_exprs(p)] + [
                c[1] for c in gen_dashboard.presets.pod_columns(cfg) + gen_dashboard.instance_columns(cfg)]
            for e in exprs:
                expr = gen_dashboard.expand(e, cfg)
                self.assertIn("$env", expr)
                self.assertEqual([], gen_dashboard.lint_expr(expr), expr)

    def test_only_the_declared_blocks(self):
        def names(**extra):
            cfg = dict(template_config(), **extra)
            return [x["legend"] for p in gen_dashboard.saturation_panels(cfg) for x in p["queries"]]
        self.assertEqual([], names(runtime=None, kubernetes=None))
        self.assertNotIn("CPU of the limit", names(kubernetes=None))
        self.assertNotIn("JVM heap, of the maximum", names(runtime=None))

    def test_kubernetes_names(self):
        cfg = dict(template_config(), kubernetes={"container": "{service}-app", "namespace": "shop"})
        self.assertIn('container="checkout-app",namespace="shop"', gen_dashboard.presets.pod_columns(cfg)[0][1])
        cfg["kubernetes"] = {"container": "app", "pod": "{service}-[a-z0-9]+-[a-z0-9]+"}
        self.assertIn('container="app",namespace="$env",pod=~"checkout-[a-z0-9]+-[a-z0-9]+"',
                      gen_dashboard.presets.pod_columns(cfg)[0][1])

    def test_spring_kafka_failure_matches_timer_and_observation(self):
        sig = gen_dashboard.CONVENTIONS["micrometer"]["consumer"]
        matchers = gen_dashboard.lint_rules.MATCHER.findall(sig.error_match)

        def failed(labels):
            return all(labels.get(k, "") != v for k, _, v in matchers)
        self.assertTrue(failed({"result": "failure"}) and failed({"error": "ListenerExecutionFailedException"}))
        self.assertFalse(failed({"result": "success"}) or failed({"error": "none"}))

    def test_missing_series_covers_presets_but_not_pods(self):
        cfg = dict(FEIGN_CONFIG, runtime="jvm", kubernetes=True, consumers=[{"name": "orders"}])
        missing = " ".join(gen_dashboard.missing_series(cfg, EXPOSITION))
        for name in ("jvm_memory_used_bytes", "hikaricp_connections_active", "spring_kafka_listener_seconds"):
            self.assertIn(name, missing)
        self.assertNotIn("kube_", missing)

    def test_counting_series_is_not_a_raw_counter(self):
        self.assertEqual([], gen_dashboard.lint_expr('count(count by (instance) (http_requests_total{job="x"}))'))
        self.assertTrue(gen_dashboard.lint_expr('sum(http_requests_total{job="x"})'))


class TestMethods(unittest.TestCase):
    """RED, USE and golden signals: what used to be invisible."""

    def test_4xx_is_shown_and_is_not_an_error(self):
        for convention, match in (("otel", 'http_response_status_code=~"4.."'), ("micrometer", 'status=~"4.."')):
            cfg = dict(template_config(), convention=convention)
            queries = gen_dashboard.red_queries(cfg)
            self.assertIn(match, queries["all_refused"])
            self.assertNotIn("4..", queries["all_errors"])
            self.assertIn(match, gen_dashboard.headline_queries(cfg, "x")["refused"])

    def test_failures_do_not_lower_the_latency(self):
        queries = gen_dashboard.red_queries(template_config())
        for name in ("all_p99", "all_p95", "all_p50"):
            self.assertIn('error_type=""', queries[name], name)
        # a failed call to a dependency is usually a timeout: it stays in the latency of the client
        cfg = template_config()
        self.assertNotIn('error_type=""', gen_dashboard.dependency_queries(cfg, cfg["dependencies"][0])["all_p99"])

    def test_another_error_or_metric_does_not_inherit_the_defaults(self):
        cfg = dict(template_config(), inbound={"metric": "rpc_server_duration_seconds", "endpoint_labels": ["rpc_method"],
                                               "error_match": 'rpc_grpc_status_code!="0"'})
        queries = gen_dashboard.red_queries(cfg)
        self.assertNotIn("all_refused", queries)
        self.assertNotIn("error_type", queries["all_p99"])

    def test_a_failing_queue_is_not_hidden_by_healthy_http(self):
        cfg = template_config()
        errors = gen_dashboard.headline_queries(cfg, "x", "job")["errors"]
        self.assertTrue(errors.startswith("max by (job) (label_replace("), errors)
        self.assertIn("http_server_request_duration_seconds_count", errors)
        self.assertIn("messaging_process_duration_seconds_count", errors)
        cfg.pop("inbound")
        self.assertNotIn("max", gen_dashboard.headline_queries(cfg, "x", "job")["errors"])

    def test_use_of_threads_and_connections(self):
        for convention, metrics in (
                ("otel", ("tomcat_thread_busy_count", "db_client_connection_timeouts_total")),
                ("micrometer", ("tomcat_threads_busy_threads", "hikaricp_connections_timeout_total"))):
            text = " ".join(c[1] for c in gen_dashboard.instance_columns(dict(template_config(), convention=convention)))
            for m in metrics:
                self.assertIn(m, text)
        self.assertEqual([], gen_dashboard.instance_columns(dict(template_config(), runtime=None)))

    def test_blocks(self):
        cfg = dict(template_config(), blocks=["circuit_breaker", "disk", "network"])
        self.assertEqual([], gen_dashboard.validate(cfg))
        panels = gen_dashboard.presets.block_panels(cfg, gen_dashboard.selector(cfg))
        self.assertEqual(["Volumes", "Network", "Circuit breakers and retries"], [p["title"] for p in panels])
        for p in panels:
            for name, expr, unit, _ in p["columns"]:
                self.assertIn("$env", expr, name)
                self.assertIn("checkout", expr, name)       # volumes and network have no container label: joined by the pod
                self.assertEqual([], gen_dashboard.lint_expr(expr), name)
        self.assertEqual([], gen_dashboard.presets.block_panels(template_config(), "x"))
        self.assertTrue(any("blocks" in e for e in gen_dashboard.validate(dict(cfg, blocks=["gpu"]))))
        self.assertTrue(any("kubernetes" in e for e in gen_dashboard.validate(dict(cfg, kubernetes=None))))
        self.assertEqual([], gen_dashboard.validate(dict(cfg, kubernetes=None, blocks=["circuit_breaker"])))


SHARED = os.path.join(TEMPLATES, "shared-dashboards")


class TestSharedConfig(unittest.TestCase):
    def test_service_specific_fields_are_refused(self):
        base = obs_yaml.load(read(os.path.join(SHARED, "otel.dashboard.yaml")))
        for extra in ({"slos": ["../slo"]}, {"dependencies": [{"name": "x"}]}, {"service": "checkout"}):
            with self.assertRaises(gen_dashboard.ConfigError):
                gen_dashboard.shared_config(dict(base, **extra))
        base.pop("service_label")
        with self.assertRaises(gen_dashboard.ConfigError):
            gen_dashboard.shared_config(base)

    def test_spring_and_feign_errors_in_the_same_query(self):
        cfg = gen_dashboard.load_config(os.path.join(SHARED, "micrometer.dashboard.yaml"))
        match = gen_dashboard.signal(cfg, cfg["dependencies"][0]).error_match
        matchers = gen_dashboard.lint_rules.MATCHER.findall(match)
        import re

        def failed(labels):
            return all(not re.fullmatch(v, labels.get(k, "")) for k, _, v in matchers)
        self.assertFalse(failed({"outcome": "SUCCESS"}) or failed({"http_status_code": "200"}))
        self.assertTrue(failed({"outcome": "SERVER_ERROR"}) and failed({"http_status_code": "503"}))
        self.assertTrue(failed({"http_status_code": "CLIENT_ERROR"}))


@needs_sdk
class TestSharedDashboards(unittest.TestCase):
    """One import serves every microservice."""

    def setUp(self):
        self.cfgs = {c: gen_dashboard.load_config(os.path.join(SHARED, f"{c}.dashboard.yaml")) for c in ("otel", "micrometer")}

    def test_every_query_filters_the_chosen_service_and_environment(self):
        for cfg in self.cfgs.values():
            result = gen_dashboard.build(cfg, [])
            self.assertEqual([], result.warnings)
            for title, expr in all_exprs(result.dashboard):
                for metric, labels in gen_dashboard.lint_rules.selectors(expr):
                    values = [v for _, v in labels.values()]
                    self.assertIn("$service", values, (title, metric))
                    self.assertIn("$env", values, (title, metric))

    def test_variables(self):
        dash = gen_dashboard.build(self.cfgs["otel"], []).dashboard
        variables = {v["name"]: v for v in dash["templating"]["list"]}
        self.assertEqual(["datasource", "env", "service", "version", "route"], list(variables))
        self.assertFalse(variables["service"].get("includeAll") or variables["service"].get("multi"))
        self.assertIn("messaging_process_duration_seconds_count", json.dumps(variables["service"]))     # workers too
        self.assertTrue(all(p["datasource"]["uid"] == "${datasource}" for p in gen_dashboard.all_panels(dash)
                            if p["type"] != "row"))

    def test_nothing_is_hidden_and_an_empty_panel_says_what_is_missing(self):
        for cfg in self.cfgs.values():
            dash = gen_dashboard.build(cfg, []).dashboard
            panels = [p for p in dash["panels"] if p["type"] != "row"]
            self.assertLessEqual(len(panels), gen_dashboard.MAX_PANELS)
            self.assertFalse([r["title"] for r in dash["panels"] if r.get("collapsed")])
            for p in panels:
                self.assertTrue(p["fieldConfig"]["defaults"].get("noValue"), p["title"])

    def test_overview_links_to_the_service(self):
        for convention, cfg in self.cfgs.items():
            result = gen_dashboard.build_overview(cfg)
            self.assertEqual([], result.warnings)
            table = result.dashboard["panels"][1]
            self.assertEqual("table", table["type"])
            self.assertIn(f"/d/microservice-{convention}?var-service=", json.dumps(table["fieldConfig"]["overrides"]))
            self.assertEqual(6, len(table["targets"]))
        cfg = dict(self.cfgs["otel"], kubernetes={"container": "app", "pod": "{service}-[a-z0-9]+-[a-z0-9]+"})
        restarts = gen_dashboard.build_overview(cfg).dashboard["panels"][1]["targets"][5]["expr"]
        self.assertIn('"$1", "pod", "(.+)-[a-z0-9]+-[a-z0-9]+"', restarts)
        cfg = dict(self.cfgs["otel"], kubernetes={"namespace": "{service}"})
        self.assertEqual(5, len(gen_dashboard.build_overview(cfg).dashboard["panels"][1]["targets"]))

    def test_overview_says_which_endpoints_fail(self):
        for label, route, cfg in (("job", "http_route", self.cfgs["otel"]), ("application", "uri", self.cfgs["micrometer"])):
            table = {p["title"]: p for p in gen_dashboard.build_overview(cfg).dashboard["panels"]}["Endpoints with the most errors"]
            failures, errors, trend, requests = (t["expr"] for t in table["targets"])
            self.assertEqual([True, True, False, True], [bool(t.get("instant")) for t in table["targets"]])
            self.assertEqual(trend.count("[$__range]"), trend.count("[$__range] @ end()"))      # one choice for the whole period
            self.assertIn("[$__rate_interval]", trend)
            for expr in (failures, errors, trend, requests):
                self.assertEqual(expr.count("("), expr.count(")"))
                self.assertIn("topk(20, ", expr)                # the same rows in every column
                self.assertIn(route, expr)
                self.assertIn(gen_dashboard.signal(cfg, cfg["consumers"][0], "consumer").metric, expr)
            self.assertTrue(failures.startswith("label_join("))     # keeps the labels that become columns
            organize = table["transformations"][-1]["options"]
            self.assertTrue(organize["excludeByName"]["id"])
            self.assertEqual({label: "Service", "endpoint": "Endpoint"},
                             {k: organize["renameByName"][k] for k in (label, "endpoint")})
            self.assertEqual([label, "endpoint"], list(organize["indexByName"])[:2])
            service = next(o for o in table["fieldConfig"]["overrides"] if o["matcher"]["options"] == "Service")
            self.assertIn("var-service=${__value.raw}", json.dumps(service))
            scale = next(o for o in table["fieldConfig"]["overrides"] if o["matcher"]["options"] == "Error trend")
            self.assertIn({"id": "min", "value": 0}, scale["properties"])      # 100% all the time must not look like zero

    def test_example_jsons_are_up_to_date_and_pass_the_lint(self):
        for convention in self.cfgs:
            code, out, err = run(gen_dashboard.main, [os.path.join(SHARED, f"{convention}.dashboard.yaml"), "--check"])
            self.assertEqual((0, 2), (code, out.count("up to date")), out + err)
        project, _ = gen_dashboard.lint_rules.load_project([SHARED])
        self.assertEqual(4, len(project.dashboards))
        self.assertEqual([], [f for d in project.dashboards for f in gen_dashboard.lint_rules.lint_dashboard(d, project)])

    def test_out_is_refused(self):
        code, _, err = run(gen_dashboard.main, [os.path.join(SHARED, "otel.dashboard.yaml"), "--out", "x.json"])
        self.assertEqual(2, code)
        self.assertIn("two dashboards", err)

    def test_versions_side_by_side(self):
        panels = {p["title"]: p for p in gen_dashboard.build(self.cfgs["otel"], []).dashboard["panels"]}
        for t in panels["Versions"]["targets"]:
            self.assertNotIn("$version", t["expr"])         # filtered by version there would be nothing to compare
            self.assertIn("by (service_version", t["expr"].replace("by (le, ", "by ("))
        self.assertNotIn("Versions", [p["title"] for p in gen_dashboard.build(self.cfgs["micrometer"], []).dashboard["panels"]])

    def test_blocks_start_collapsed_when_they_do_not_fit(self):
        cfg = dict(self.cfgs["otel"], blocks=["disk", "network", "circuit_breaker"],
                   panels=[{"title": "Cache", "unit": "short", "description": "Is it full?", "expr": 'sum(x{job="$service"})'}])
        result = gen_dashboard.build(cfg, [])
        self.assertEqual([], result.warnings)
        row, = [p for p in result.dashboard["panels"] if p.get("collapsed")]
        self.assertEqual(3, len(row["panels"]))

    def test_worker_dashboard(self):
        cfg = dict(template_config())
        cfg.pop("inbound")
        dash = gen_dashboard.build(cfg, []).dashboard
        self.assertNotIn("route", [v["name"] for v in dash["templating"]["list"]])
        self.assertFalse(any("http_server" in e for _, e in all_exprs(dash)))


def business_config(**extra):
    return dict(obs_yaml.load(read(os.path.join(TEMPLATES, "business-dashboard.yaml"))), **extra)


BUSINESS_EXPOSITION = """# TYPE checkout_orders_started_total counter
checkout_orders_started_total{checkout_payment_method="pix"} 5
# TYPE checkout_orders_created_total counter
checkout_orders_created_total{channel="app"} 3
# TYPE checkout_payments_declined_total counter
checkout_payments_declined_total{checkout_decline_reason="fraud"} 1
# TYPE checkout_cart_value summary
checkout_cart_value_sum 100
checkout_cart_value_count 3
"""


class TestBusinessConfig(unittest.TestCase):
    """kind: business — one dashboard per journey, for product."""

    def errors(self, **extra):
        return " ".join(gen_dashboard.business.validate(business_config(**extra)))

    def test_template_is_valid(self):
        self.assertEqual("", self.errors())
        self.assertEqual([], gen_dashboard.business_warnings(business_config()))

    def test_required_and_invalid(self):
        for key in ("journey", "owner", "steps", "env_label", "environments"):
            self.assertIn(f"'{key}' is required", self.errors(**{key: None}))
        step = {"name": "Started", "metric": "started_total"}
        for extra, text in (
                ({"steps": [{"name": "Orders", "metric": "checkout.orders.created"}]}, "not a Prometheus name"),
                ({"steps": [{"name": 'Say "hi"', "metric": "x_total"}]}, "quotes"),
                ({"steps": [step, step]}, "same name"), ({"steps": [dict(step, metric="value_sum")]}, "is a counter"),
                ({"refusals": [{"name": "Declined", "metric": "x_total"}]}, "'by' is required"),
                ({"refusals": [{"name": "Declined", "metric": "x_total", "by": "r", "of": "Nope"}]}, "name of a step"),
                ({"value": {"name": "V", "metric": "v_bucket", "unit": "currencyBRL"}}, "base name"),
                ({"conversion_target": 60}, "proportion"), ({"window": "one hour"}, "window"), ({"steps": "x"}, "must be a list")):
            self.assertIn(text, self.errors(**extra), extra)

    def test_technical_sections_are_refused_and_technical_metrics_warn(self):
        for key in ("inbound", "dependencies", "runtime", "kubernetes"):
            self.assertIn("DSH-06", self.errors(**{key: {"x": 1}}))
        cfg = business_config(steps=[{"name": "Started", "metric": "http_server_request_duration_seconds_count"}], panels=[
            {"title": "Heap", "unit": "bytes", "description": "x", "expr": "sum(jvm_memory_used_bytes{ {{selector}} })"}])
        self.assertEqual(2, len(gen_dashboard.business_warnings(cfg)))

    def test_every_query_has_the_environment_and_no_raw_counter(self):
        cfg = business_config(region_label="cloud_region", selector='tenant_tier!="internal"')
        queries = [*gen_dashboard.business.funnel(cfg).values(), gen_dashboard.business.conversion(cfg, "1w"),
                   gen_dashboard.business.quantile(cfg, 0.5, "1h")]
        for q in queries:
            self.assertEqual([], gen_dashboard.lint_expr(q))
            for metric, labels in gen_dashboard.lint_rules.selectors(q):
                self.assertEqual({"tenant_tier", "deployment_environment_name", "cloud_region"}, set(labels) - {"le"}, metric)

    def test_flow_and_dashboard_templates_agree(self):
        """business-flows.yaml is where the dashboard comes from: same facts, same metrics."""
        flow, cfg = obs_yaml.load(read(os.path.join(TEMPLATES, "business-flows.yaml")))["business_flows"][0], business_config()

        def prom(name, suffix=""):
            return name.replace(".", "_") + suffix
        self.assertEqual(flow["name"], cfg["journey"])
        for key in ("question", "owner", "services", "conversion_target"):
            self.assertEqual(flow[key], cfg[key], key)
        self.assertEqual([(x["name"], prom(x["metric"], "_total")) for x in flow["steps"]],
                         [(x["name"], x["metric"]) for x in cfg["steps"]])
        self.assertEqual([(x["name"], prom(x["metric"], "_total"), prom(x["by"]), x["of"]) for x in flow["refusals"]],
                         [(x["name"], x["metric"], x["by"], x["of"]) for x in cfg["refusals"]])
        self.assertEqual((flow["value"]["name"], prom(flow["value"]["metric"])), (cfg["value"]["name"], cfg["value"]["metric"]))
        self.assertEqual([prom(x) for x in flow["segments"]], [x["by"] for x in cfg["breakdowns"]])
        self.assertEqual(flow["pulse"], flow["steps"][-1]["name"])
        self.assertTrue(all(x.get("counts_when") for x in [*flow["steps"], *flow["refusals"], flow["value"]]))

    def test_metrics_that_the_service_does_not_emit(self):
        missing = gen_dashboard.missing_series(business_config(), BUSINESS_EXPOSITION)
        text = " ".join(missing)
        self.assertEqual(3, len(missing), missing)
        self.assertIn("checkout_payments_approved_total is not exported", text)
        self.assertIn("has no label checkout_payment_method", text)
        self.assertIn("no buckets", text)


@needs_sdk
class TestBusinessDashboard(unittest.TestCase):
    def setUp(self):
        self.result = gen_dashboard.build_business(business_config(), template_slos())
        self.dash = self.result.dashboard
        self.panels = {p["title"]: p for p in self.dash["panels"]}

    def test_identity_and_links(self):
        self.assertEqual([], self.result.warnings)
        self.assertEqual("checkout-business", self.dash["uid"])
        self.assertIn("business", self.dash["tags"])
        self.assertEqual(["env"], [v["name"] for v in self.dash["templating"]["list"]])
        link = self.dash["links"][0]
        self.assertEqual(("/d/checkout-overview", True, True), (link["url"], link["keepTime"], link["includeVars"]))
        self.assertEqual(["deploy", "checkout"], self.dash["annotations"]["list"][0]["target"]["tags"])

    def test_every_panel_is_explained_and_has_a_unit(self):
        for p in self.dash["panels"]:
            if p["type"] != "row":
                defaults = p["fieldConfig"]["defaults"]
                self.assertTrue(p["description"] and defaults.get("unit") and defaults.get("noValue"), p["title"])

    def test_no_technical_signal_except_the_status_of_the_slos(self):
        for title, expr in all_exprs(self.dash):
            if title != "Journey SLOs":
                for metric, _ in gen_dashboard.lint_rules.selectors(expr):
                    self.assertTrue(metric.startswith("checkout_"), (title, metric))

    def test_only_the_slos_of_the_journey(self):
        text = json.dumps(self.panels["Journey SLOs"])
        self.assertNotIn("Order confirmation", text)
        for word in ("Exhausted", "At risk", "/d/checkout-overview?var-env=$env"):
            self.assertIn(word, text)

    def test_funnel_in_order_and_refusals_as_a_share(self):
        funnel = self.panels["Funnel"]
        self.assertFalse(funnel["options"]["sortBy"][0]["desc"])
        for name in ("1. Checkouts started", "2. Payments approved", "3. Orders created"):
            self.assertTrue(all(name in t["expr"] for t in funnel["targets"]), name)
        share = self.panels["Payments declined, share by reason"]["targets"][0]["expr"]
        self.assertIn("sum by (checkout_decline_reason)", share)
        self.assertIn("checkout_orders_started_total", share)

    def test_minimum_and_several_services(self):
        cfg = {k: v for k, v in business_config().items() if k not in ("value", "refusals", "breakdowns", "slos", "conversion_target")}
        cfg.update(steps=cfg["steps"][-1:], services=["checkout", "payments"], service_url="/d/microservice-otel?var-service={service}")
        dash = gen_dashboard.build_business(cfg, []).dashboard
        titles = [p["title"] for p in dash["panels"] if p["type"] != "row"]
        self.assertEqual(["In the period", "Orders created per hour, now and last week"], titles)       # no conversion of one step
        self.assertEqual(["Deploys checkout", "Deploys payments"], [a["name"] for a in dash["annotations"]["list"]])
        self.assertEqual("/d/microservice-otel?var-service=payments", dash["links"][1]["url"])

    def test_example_json_and_lint(self):
        self.assertEqual(gen_dashboard.render(self.dash), read(os.path.join(TEMPLATES, "grafana-business-dashboard.json")))
        lint = gen_dashboard.lint_rules
        project, _ = lint.load_project([os.path.join(TEMPLATES, "grafana-business-dashboard.json")])
        self.assertEqual([], lint.lint_dashboard(project.dashboards[0], project))
        bad = lint.load_project([os.path.join(TEMPLATES, "grafana-dashboard.json")])[0]
        bad.dashboards[0].tags.append("business")
        self.assertTrue(any(f.code == "DSH-06" for f in lint.lint_dashboard(bad.dashboards[0], bad)))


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
