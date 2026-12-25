"""Tests for the observability skill's scripts (standard library only).

    python3 -m unittest discover -s skills/observability/scripts/tests -v
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
SKILL = os.path.dirname(SCRIPTS)
TEMPLATES = os.path.join(SKILL, "templates")
sys.path.insert(0, SCRIPTS)

import obs_yaml  # noqa: E402
import lint_metrics  # noqa: E402
import grafana_apply  # noqa: E402


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run(main, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- YAML


class TestMiniYaml(unittest.TestCase):
    def parse(self, text):
        return obs_yaml._MiniParser(text).parse()

    def test_core_constructs(self):
        text = """
# comment
a: 1
b: "x # not a comment"
c: [1, 2.5, "naïve", [4]]
d: {k: v, n: null, t: true}
e:
  - x
  - k: v
    w: 2
  -
    z: 3
f: |
  line 1
    line 2
g: >-
  folded
  together
h:
- no extra indentation
url: https://x.example.com/a#frag
"""
        self.assertEqual(self.parse(text), {
            "a": 1, "b": "x # not a comment", "c": [1, 2.5, "naïve", [4]],
            "d": {"k": "v", "n": None, "t": True},
            "e": ["x", {"k": "v", "w": 2}, {"z": 3}],
            "f": "line 1\n  line 2\n", "g": "folded together",
            "h": ["no extra indentation"], "url": "https://x.example.com/a#frag",
        })

    def test_templates_match_pyyaml(self):
        try:
            import yaml  # type: ignore
        except ImportError:
            self.skipTest("PyYAML not installed")
        for name in sorted(os.listdir(TEMPLATES)):
            if not name.endswith(".yaml"):
                continue
            with self.subTest(template=name):
                text = read(os.path.join(TEMPLATES, name))
                expected = [d for d in yaml.safe_load_all(text) if d is not None]
                got = [d for d in (obs_yaml._MiniParser(c).parse()
                                   for c in re.split(r"^---[ \t]*$", text, flags=re.M)) if d is not None]
                self.assertEqual(expected, got)


# --------------------------------------------------------------------------- lint_metrics


class TestLintMetrics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for f in ("attributes.yaml", "budget.yaml", "metrics.yaml"):
            shutil.copy(os.path.join(TEMPLATES, f), self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def codes(self, findings):
        return {f.code for f in findings}

    def test_template_is_clean(self):
        code, out, _ = run(lint_metrics.main, [os.path.join(self.tmp, "metrics.yaml")])
        self.assertEqual(code, 0, out)
        self.assertIn("0 error(s), 0 warning(s)", out)

    def test_detects_problems(self):
        catalog = obs_yaml.load(read(os.path.join(self.tmp, "attributes.yaml")))["attributes"]
        defs = {"service": "s", "target": "otel", "instances": 10, "metrics": [
            {"name": "orders_total", "type": "counter", "description": "x"},
            {"name": "checkout.latency", "type": "histogram", "unit": "seconds", "description": "x"},
            {"name": "checkout.wait", "type": "histogram", "unit": "s", "description": "x",
             "buckets": [5, 10, 100, 1000]},
            {"name": "checkout.orders.created", "type": "counter", "unit": "{order}", "description": "x",
             "attributes": {"user.id": 1000, "http.route": "unbounded", "error.type": 50, "foo.bar": 2}},
            {"name": "checkout.big", "type": "histogram", "unit": "s", "description": "x",
             "buckets": [0.1, 1], "attributes": {"tenant.tier": 3, "checkout.payment.method": 4}},
        ]}
        f = lint_metrics.lint_definitions(defs, catalog, {"defaults": {"max_series_per_metric": 100}})
        codes = self.codes(f)
        for expected in ("NAME", "MET-05", "UNIT", "MET-02", "MET-01", "ATR-01", "ATR-02", "ATR-03", "CST-04"):
            self.assertIn(expected, codes)

    def test_series_estimate(self):
        # 4 × 6 × 20 instances × (14 boundaries + 3) = 8160
        est = lint_metrics.estimate_series("histogram", {"a": 4, "b": 6}, 20, [0.1] * 14)
        self.assertEqual(est, 8160)
        self.assertIsNone(lint_metrics.estimate_series("counter", {"a": "unbounded"}, 1, None))

    def test_prometheus_target(self):
        f = lint_metrics.check_name("orders", "counter", "1", "prometheus")
        self.assertIn("MET-08", self.codes(f))

    def test_scan(self):
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        write(os.path.join(src, "a.py"), 
            'h = meter.create_histogram("checkout.pay.duration", unit="s")\n'
            'c = meter.create_counter("orders_total")\n'
            'ok = meter.create_histogram("checkout.ok.duration", unit="s", explicit_bucket_boundaries_advisory=B)\n')
        write(os.path.join(src, "B.java"), 
            'meter.histogramBuilder("checkout.x.duration")\n    .setUnit("s")\n    .build();\n')
        write(os.path.join(src, "c.go"), 
            'meter.Float64Histogram("checkout.y.duration", metric.WithUnit("s"), metric.WithExplicitBucketBoundaries(b...))\n')
        findings = lint_metrics.scan(src, "otel")
        by_target = {(x.target, x.code) for x in findings}
        self.assertIn(("checkout.pay.duration", "MET-02"), by_target)
        self.assertIn(("checkout.x.duration", "MET-02"), by_target)
        self.assertIn(("orders_total", "UNIT"), by_target)
        self.assertNotIn(("checkout.ok.duration", "MET-02"), by_target)
        self.assertNotIn(("checkout.y.duration", "MET-02"), by_target)
        self.assertNotIn(("checkout.y.duration", "UNIT"), by_target)


class TestScanPrometheusClients(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def found(self):
        return {(f.target, f.code) for f in lint_metrics.scan(self.tmp, "otel")}

    def test_go_client_golang(self):
        write(os.path.join(self.tmp, "m.go"), '''
var reqs = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "orders_requests",
	Help: "x",
}, []string{"path", "method", "user_id"})
var lat = promauto.NewSummaryVec(prometheus.SummaryOpts{Name: "orders_latency_ms"}, []string{"route"})
var ok = promauto.NewHistogramVec(prometheus.HistogramOpts{Name: "orders_request_duration_seconds"}, []string{"route", "code"})
''')
        f = self.found()
        self.assertIn(("orders_requests → user_id", "MET-01"), f)
        self.assertIn(("orders_requests → path", "ATR-01"), f)
        self.assertIn(("orders_requests", "MET-08"), f)
        self.assertIn(("orders_latency_ms", "MET-04"), f)
        self.assertIn(("orders_latency_ms", "MET-09"), f)
        self.assertFalse([x for x in f if x[0].startswith("orders_request_duration_seconds")])

    def test_python_prometheus_client(self):
        write(os.path.join(self.tmp, "m.py"), '''from prometheus_client import Counter, Histogram
from collections import Counter as C
c = Counter("checkout_orders", "Orders", ["payment_method", "user_email"])
h = Histogram("checkout_latency_seconds", "Lat", labelnames=["route"])
x = C("abc")
''')
        f = self.found()
        self.assertIn(("checkout_orders → user_email", "MET-01"), f)
        self.assertIn(("checkout_orders", "MET-08"), f)
        self.assertFalse([x for x in f if x[0].startswith("checkout_latency_seconds")])

    def test_js_prom_client(self):
        write(os.path.join(self.tmp, "m.js"), '''const client = require('prom-client');
const c = new client.Counter({ name: 'jobs_processed_total', help: 'x', labelNames: ['queue', 'session_id'] });
''')
        self.assertIn(("jobs_processed_total → session_id", "MET-01"), self.found())


class TestScanMicrometer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def found(self):
        return {(f.target, f.code) for f in lint_metrics.scan(self.tmp, "otel")}

    def test_builders_registry_and_annotations(self):
        write(os.path.join(self.tmp, "src", "Checkout.java"), '''import io.micrometer.core.instrument.*;
class Checkout {
  Counter ok = Counter.builder("checkout.orders.created").tag("method", "pix").register(r);
  Counter bad = Counter.builder("checkout.orders.total").tag("user_id", uid).register(r);
  Timer pct = Timer.builder("checkout.payment.duration").publishPercentiles(0.99).register(r);
  Timer good = Timer.builder("checkout.fraud.duration").publishPercentileHistogram()
      .serviceLevelObjectives(Duration.ofMillis(300)).register(r);
  void x() {
    r.counter("checkout.orders.created", "method", m, "channel", c).increment();
    r.timer("inventory.lookup.duration").record(d);
    r.counter("checkout.requests", Tags.of("uri", req.getRequestURI())).increment();
    r.gauge("checkout.queue.size", queue, Queue::size);
    Metrics.counter("ORDERS-Created").increment();
  }
  @Timed(value = "checkout.api.duration", histogram = true) void a() {}
  @Timed("checkout.slow.duration") void b() {}
}
''')
        f = self.found()
        self.assertIn(("checkout.orders.total → user_id", "MET-01"), f)
        self.assertIn(("checkout.orders.total", "MET-05"), f)
        self.assertIn(("checkout.requests → uri", "ATR-01"), f)
        self.assertIn(("checkout.payment.duration", "MET-04"), f)
        self.assertIn(("checkout.payment.duration", "MET-10"), f)
        self.assertIn(("checkout.slow.duration", "MET-10"), f)
        self.assertIn(("inventory.lookup.duration", "MET-10"), f)
        self.assertIn(("checkout.orders.created", "MET-11"), f)
        self.assertIn(("ORDERS-Created", "NAME"), f)
        for clean in ("checkout.fraud.duration", "checkout.api.duration", "checkout.queue.size"):
            self.assertFalse([x for x in f if x[0].startswith(clean)], clean)

    def test_spring_property_enables_histogram(self):
        write(os.path.join(self.tmp, "src", "A.kt"), '''import io.micrometer.core.instrument.Timer
val t = Timer.builder("inventory.lookup.duration").register(registry)
val u = Timer.builder("checkout.db.duration").register(registry)
''')
        write(os.path.join(self.tmp, "src", "main", "resources", "application.yml"), '''management:
  metrics:
    distribution:
      percentiles-histogram:
        inventory: true
''')
        write(os.path.join(self.tmp, "application.properties"),
              "management.metrics.distribution.percentiles-histogram.checkout.db=true\n")
        self.assertFalse([x for x in self.found() if x[1] == "MET-10"])

    def test_ignores_files_without_micrometer(self):
        write(os.path.join(self.tmp, "A.java"), '''class A { void x() { cache.counter("Bad-Name"); } }''')
        self.assertEqual(set(), self.found())

    def test_consistent_tags_are_fine(self):
        write(os.path.join(self.tmp, "A.java"), '''import io.micrometer.core.instrument.*;
class A {
  void x() { r.counter("checkout.orders.created", "method", m).increment(); }
  void y() { Counter.builder("checkout.orders.created").tag("method", "pix").register(r).increment(); }
  void z() { r.counter("checkout.orders.created", tags).increment(); }
}
''')
        self.assertFalse([x for x in self.found() if x[1] == "MET-11"])


class TestScanTagKeys(unittest.TestCase):
    """Every tag key gets a verdict, in every client; what cannot be read is never silently approved."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def project(self, files, **kw):
        for name, text in files.items():
            write(os.path.join(self.tmp, name), text)
        metrics, findings = lint_metrics.scan_project(self.tmp, **kw)
        return {m.name: m for m in metrics}, {(f.target, f.code) for f in findings}

    def test_micrometer_camel_case(self):
        metrics, f = self.project({"A.java": """import io.micrometer.core.instrument.*;
class A { void x() { registry.counter("checkout.orders.created", "paymentMethod", m, "Status", s, "userId", u); } }
"""})
        self.assertIn(("checkout.orders.created → paymentMethod", "ATR-03"), f)
        self.assertIn(("checkout.orders.created → Status", "ATR-03"), f)
        self.assertIn(("checkout.orders.created → userId", "MET-01"), f)
        self.assertEqual(["Status", "paymentMethod", "userId"], metrics["checkout.orders.created"].nonstandard_tags)

    def test_suggestion_is_snake_case(self):
        out = lint_metrics.check_tag_key("m", "checkout.paymentMethod", "otel", None)
        self.assertIn("'checkout.payment_method'", out[0].message)
        out = lint_metrics.check_tag_key("m", "httpStatus", "prometheus", None)
        self.assertIn("'http_status'", out[0].message)

    def test_semconv_duplicates_by_client(self):
        def codes(key, client):
            return {x.code for x in lint_metrics.check_tag_key("m", key, client, None)}
        self.assertIn("ATR-04", codes("http.status", "micrometer"))
        self.assertIn("ATR-04", codes("db_name", "prometheus"))
        self.assertIn("ATR-04", codes("status", "otel"))
        for idiomatic in ("method", "status", "outcome", "exception"):
            self.assertEqual(set(), codes(idiomatic, "micrometer"), idiomatic)
        for semconv in ("http.route", "http.request.method", "url.template", "server.address", "error.type"):
            self.assertEqual(set(), codes(semconv, "otel"), semconv)
            self.assertEqual(set(), codes(semconv.replace(".", "_"), "prometheus"), semconv)

    def test_otel_tags_from_call_sites(self):
        metrics, f = self.project({
            "m.py": 'orders = meter.create_counter("checkout.orders.created", unit="{order}")\n'
                    'orders.add(1, {"checkout.payment.method": m, "userId": u})\n',
            "m.go": 'hits, err := meter.Int64Counter("cache.requests", metric.WithUnit("{request}"))\n'
                    'hits.Add(ctx, 1, metric.WithAttributes(attribute.String("cache.result", r)))\n',
            "M.java": 'LongCounter paid = meter.counterBuilder("billing.invoices.paid").setUnit("{invoice}").build();\n'
                      'paid.add(1, Attributes.of(AttributeKey.stringKey("billing.planName"), p));\n',
            "m.js": "this.jobs = meter.createCounter('jobs.runs', { unit: '{run}' });\n"
                    "this.jobs.add(1, { 'job.name': n });\n"})
        self.assertIn(("checkout.orders.created → userId", "MET-01"), f)
        self.assertIn(("billing.invoices.paid → billing.planName", "ATR-03"), f)
        self.assertEqual(["cache.result"], metrics["cache.requests"].tags)
        self.assertEqual("ok", metrics["cache.requests"].verdict)
        self.assertEqual("ok", metrics["jobs.runs"].verdict)

    def test_instrument_used_in_another_file(self):
        metrics, _ = self.project({
            "metrics.py": 'orders = meter.create_counter("checkout.orders.created", unit="{order}")\n',
            "api.py": 'metrics.orders.add(1, {"tenant.tier": t})\n'})
        self.assertEqual(["tenant.tier"], metrics["checkout.orders.created"].tags)

    def test_constants_are_resolved(self):
        metrics, f = self.project({
            "Names.java": 'class Names { static final String ORDERS = "checkoutOrders"; static final String TAG = "userId"; }',
            "A.java": """import io.micrometer.core.instrument.*;
class A { void x() { registry.counter(Names.ORDERS, Names.TAG, u); } }
"""})
        self.assertIn(("checkoutOrders", "NAME"), f)
        self.assertIn(("checkoutOrders → userId", "MET-01"), f)
        self.assertEqual("A.java:2", metrics["checkoutOrders"].location)

    def test_unreadable_names_and_tags_are_unresolved(self):
        metrics, f = self.project({
            "A.java": """import io.micrometer.core.instrument.*;
class A { void x() { registry.counter(nameFor(y), "a", b); registry.counter("checkout.x", tags); } }
""",
            "m.go": 'var c = prometheus.NewCounterVec(prometheus.CounterOpts{Name: "x_total"}, labels)\n'})
        self.assertIn(("checkout.x", "UNRESOLVED"), f)
        self.assertIn(("x_total", "UNRESOLVED"), f)
        self.assertTrue([t for t, c in f if c == "UNRESOLVED" and t.startswith("<nameFor")])
        self.assertEqual("check by hand", metrics["x_total"].verdict)

    def test_observation_api(self):
        metrics, _ = self.project({"A.java": """import io.micrometer.observation.*;
class A { void x() {
  Observation obs = Observation.createNotStarted("orders.processing", registry).lowCardinalityKeyValue("product", p);
  obs.lowCardinalityKeyValue("outcome", o);
} }
"""})
        # "error" is added by the Observation handler itself
        self.assertEqual(["error", "outcome", "product"], metrics["orders.processing"].tags)

    def test_spellings_across_the_project(self):
        _, f = self.project({"A.java": """import io.micrometer.core.instrument.*;
class A { void x() { r.counter("a.b", "payment.method", m); r.counter("a.c", "payment_method", m); } }
"""})
        self.assertIn(("payment.method × payment_method", "ATR-03"), f)

    def test_catalog(self):
        os.makedirs(os.path.join(self.tmp, "observability"))
        write(os.path.join(self.tmp, "observability", "attributes.yaml"),
              "attributes:\n  plan.tier:\n    allowed_in: [metric]\n  region.zone:\n    allowed_in: [span]\n")
        write(os.path.join(self.tmp, "src", "m.go"),
              'var c = prometheus.NewCounterVec(prometheus.CounterOpts{Name: "x_total"}, '
              '[]string{"plan_tier", "region_zone", "color"})\n')
        code, out, _ = run(lint_metrics.main, ["--scan", os.path.join(self.tmp, "src")])
        self.assertEqual(1, code)
        self.assertNotIn("plan_tier", out)
        self.assertRegex(out, r"MET-01 +x_total → region_zone")
        self.assertRegex(out, r"ATR-03 +x_total → color")

    def test_names(self):
        self.assertTrue(lint_metrics.check_name("myService_ordersCreated_total", "counter", None, "prometheus"))
        self.assertFalse(lint_metrics.check_name("orders_amount_BRL", "gauge", None, "prometheus"))
        self.assertTrue(lint_metrics.check_service_prefix("order_service_requests_total", "order-service"))
        self.assertTrue(lint_metrics.check_service_prefix("checkout.service.orders", "checkout"))
        self.assertFalse(lint_metrics.check_service_prefix("checkout.orders.created", "checkout"))

    def test_inventory_lists_metrics_without_findings(self):
        write(os.path.join(self.tmp, "A.java"), """import io.micrometer.core.instrument.*;
class A { void x() { r.counter("checkout.orders.created", "method", m); r.counter("checkout.orders.paid", "userId", u); } }
""")
        _, out, _ = run(lint_metrics.main, ["--scan", self.tmp, "--inventory"])
        self.assertRegex(out, r"\| `checkout.orders.created` .*\| ok \|")
        self.assertRegex(out, r"\| `checkout.orders.paid` .*MET-01 \|")
        self.assertIn("2 metric(s) found", out)
        _, out, _ = run(lint_metrics.main, ["--scan", self.tmp, "--inventory", "--format", "json"])
        self.assertEqual(2, len(json.loads(out)["inventory"]))

    def test_empty_scan_says_nothing_was_validated(self):
        _, out, _ = run(lint_metrics.main, ["--scan", self.tmp])
        self.assertIn("nothing was validated", out)


class TestRequiredTags(unittest.TestCase):
    """ATR-05: the tags that are missing, not only the ones that are wrong."""

    EXPOSITION = """# TYPE http_server_requests_seconds histogram
http_server_requests_seconds_bucket{env="prod",method="GET",status="200",outcome="SUCCESS",exception="none",le="0.1"} 3 # {trace_id="abc"} 0.05
http_server_requests_seconds_count{env="prod",method="GET",status="200",outcome="SUCCESS",exception="none"} 3
# TYPE http_client_requests_seconds summary
http_client_requests_seconds_count{env="prod",http_method="GET",http_url="/v1/stock/{id}",http_status_code="200",clientName="com.x.StockClient"} 3
# TYPE jvm_memory_used_bytes gauge
jvm_memory_used_bytes{env="prod",id="heap"} 3
# TYPE orders_created_total counter
orders_created_total{env="prod",channel="web"} 1
"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.rules = obs_yaml.load(read(os.path.join(TEMPLATES, "required-tags.yaml")))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def lint(self, text, definitions=None, **kw):
        metrics, findings = lint_metrics.lint_exposition(text, lint_metrics.Requirements(self.rules, definitions), **kw)
        return {m.name: m for m in metrics}, {(f.target, f.code) for f in findings}

    def test_library_metric_without_required_tag(self):
        metrics, f = self.lint(self.EXPOSITION)
        self.assertIn(("http_server_requests_seconds → uri", "ATR-05"), f)
        self.assertEqual(["uri"], metrics["http_server_requests_seconds"].missing_tags)

    def test_feign_default_names_satisfy_the_rule(self):
        metrics, f = self.lint(self.EXPOSITION)
        self.assertEqual([], metrics["http_client_requests_seconds"].missing_tags)
        self.assertFalse([x for x in f if x[0].startswith("http_client") and x[1] != "UNRESOLVED"])

    def test_error_tag_never_seen_is_not_an_error(self):
        _, f = self.lint(self.EXPOSITION)
        self.assertIn(("http_server_requests_seconds → exception", "UNRESOLVED"), f)
        self.assertNotIn(("http_server_requests_seconds → exception", "ATR-05"), f)
        _, f = self.lint(self.EXPOSITION.replace('exception="none"', 'exception="IllegalStateException"'))
        self.assertNotIn(("http_server_requests_seconds → exception", "UNRESOLVED"), f)

    def test_tag_missing_in_part_of_the_series(self):
        text = ('# TYPE x_jobs_total counter\nx_jobs_total{result="ok"} 1\nx_jobs_total 2\n')
        metrics, f = self.lint(text, {"metrics": [{"name": "x.jobs", "attributes": {"result": 2}}]})
        self.assertIn(("x_jobs_total → result", "ATR-05"), f)

    def test_common_tags(self):
        _, f = self.lint(self.EXPOSITION)
        self.assertIn(("every metric → service.name", "UNRESOLVED"), f)       # the scrape may add it
        self.assertNotIn(("every metric → deployment.environment.name", "UNRESOLVED"), f)
        _, f = self.lint(self.EXPOSITION, scrape_labels=["job"])
        self.assertNotIn(("every metric → service.name", "ATR-05"), f)
        self.assertIn(("every metric → service.version", "ATR-05"), f)
        _, f = self.lint(self.EXPOSITION + 'target_info{service_version="1"} 1\n', scrape_labels=["job"])
        self.assertNotIn(("every metric → service.version", "ATR-05"), f)

    def test_own_metrics_come_from_the_definitions(self):
        defs = {"metrics": [{"name": "orders.created", "attributes": {"payment.method": 4, "error.type": 5}},
                            {"name": "orders.amount", "unit": "BRL"}, {"name": "orders.lost"}]}
        text = self.EXPOSITION + "# TYPE orders_amount_BRL gauge\norders_amount_BRL 1\n# TYPE other_total counter\nother_total 1\n"
        _, f = self.lint(text, defs)
        self.assertIn(("orders_created_total → payment.method", "ATR-05"), f)
        self.assertIn(("orders_created_total → error.type", "UNRESOLVED"), f)
        self.assertIn(("orders_created_total → channel", "ATR-03"), f)         # emitted, not declared
        self.assertIn(("other_total", "UNDECLARED"), f)
        self.assertIn(("orders.lost", "UNRESOLVED"), f)                         # declared, not exported
        self.assertFalse([x for x in f if x[0].startswith("orders_amount_BRL")])

    def test_raw_path_and_library_metrics(self):
        text = self.EXPOSITION.replace("/v1/stock/{id}", "/v1/stock/123")
        metrics, f = self.lint(text)
        self.assertIn(("http_client_requests_seconds → http_url", "ATR-01"), f)
        self.assertEqual("library", metrics["jvm_memory_used_bytes"].verdict)

    def test_scan_checks_missing_tags(self):
        write(os.path.join(self.tmp, "src", "A.java"), """import io.micrometer.core.instrument.*;
class A { void x() { r.counter("checkout.orders.created", "method", m); r.counter("checkout.orders.paid", tags); } }
""")
        os.makedirs(os.path.join(self.tmp, "observability"))
        write(os.path.join(self.tmp, "observability", "metrics.yaml"),
              "metrics:\n  - name: checkout.orders.created\n    attributes: {method: 3, channel: 2}\n"
              "  - name: checkout.orders.paid\n    attributes: {method: 3}\n")
        code, out, _ = run(lint_metrics.main, ["--scan", os.path.join(self.tmp, "src"), "--inventory"])
        self.assertEqual(1, code)
        self.assertRegex(out, r"ATR-05 +checkout.orders.created → channel")
        self.assertNotRegex(out, r"ATR-05 +checkout.orders.paid")                # tags unreadable: by hand, no guess
        self.assertIn("run --exposition", out)

    def test_cli_exposition(self):
        path = os.path.join(self.tmp, "m.txt")
        write(path, self.EXPOSITION)
        code, out, _ = run(lint_metrics.main, ["--exposition", path, "--inventory"])
        self.assertEqual(1, code)
        self.assertIn("| `uri` |", out)
        write(path, "<html></html>")
        code, _, err = run(lint_metrics.main, ["--exposition", path])
        self.assertEqual(1, code)
        self.assertIn("no metric found", err)

    def test_project_rules_override_the_template(self):
        os.makedirs(os.path.join(self.tmp, "observability"))
        write(os.path.join(self.tmp, "observability", "required-tags.yaml"), "common: [team]\nmetrics: []\n")
        write(os.path.join(self.tmp, "A.py"), "x = 1\n")
        path = os.path.join(self.tmp, "m.txt")
        write(path, self.EXPOSITION)
        _, out, _ = run(lint_metrics.main, ["--scan", self.tmp, "--exposition", path, "--scrape-labels", ""])
        self.assertRegex(out, r"ATR-05 +every metric → team")
        self.assertNotIn("→ uri", out)


# --------------------------------------------------------------------------- Fake Grafana


class FakeGrafana:
    def __init__(self, datasources=("prometheus",)):
        self.datasources = set(datasources)
        self.folders = {}           # uid -> title
        self.dashboard_folders = {}  # dashboard uid -> folder uid
        self.dashboards = {}        # uid -> {"dashboard", "versions": [(version, message)], "updatedBy"}
        self.templates = {}
        self.contact_points = {}    # uid -> dict
        self.groups = {}            # (folderUid, name) -> {"title","interval","rules"}
        self.policies = {"receiver": "grafana-default-email"}
        self.writes = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body=None):
                raw = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n)) if n else None

            def do_GET(self):
                status, body = fake.handle("GET", self.path, None)
                self._send(status, body)

            def do_POST(self):
                status, body = fake.handle("POST", self.path, self._body())
                self._send(status, body)

            def do_PUT(self):
                status, body = fake.handle("PUT", self.path, self._body())
                self._send(status, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def handle(self, method, raw_path, body):
        path = unquote(urlparse(raw_path).path)
        if method != "GET":
            self.writes.append((method, path))
        m = re.fullmatch(r"/api/datasources/uid/(.+)", path)
        if m:
            return (200, {"uid": m.group(1)}) if m.group(1) in self.datasources else (404, {"message": "not found"})
        if path == "/api/folders":
            if method == "GET":
                return 200, [{"uid": u, "title": t} for u, t in self.folders.items()]
            self.folders[body["uid"]] = body["title"]
            return 200, {"uid": body["uid"]}
        m = re.fullmatch(r"/api/dashboards/uid/([^/]+)/versions", path)
        if m:
            d = self.dashboards.get(m.group(1))
            if not d:
                return 404, None
            return 200, {"versions": [{"version": v, "message": msg} for v, msg in reversed(d["versions"])]}
        m = re.fullmatch(r"/api/dashboards/uid/([^/]+)", path)
        if m:
            d = self.dashboards.get(m.group(1))
            if not d:
                return 404, {"message": "Dashboard not found"}
            return 200, {"dashboard": d["dashboard"], "meta": {"updatedBy": d["updatedBy"]}}
        if path == "/api/dashboards/db":
            dash = body["dashboard"]
            uid = dash["uid"]
            cur = self.dashboards.get(uid)
            if cur and not body.get("overwrite") and dash.get("version") != cur["dashboard"]["version"]:
                return 412, {"message": "version-mismatch"}
            version = (cur["dashboard"]["version"] + 1) if cur else 1
            saved = dict(dash, version=version, id=7)
            versions = (cur["versions"] if cur else []) + [(version, body.get("message", ""))]
            self.dashboard_folders[uid] = body.get("folderUid")
            self.dashboards[uid] = {"dashboard": saved, "versions": versions, "updatedBy": "sa-apply"}
            return 200, {"uid": uid, "version": version}
        m = re.fullmatch(r"/api/v1/provisioning/templates/(.+)", path)
        if m:
            if method == "GET":
                t = self.templates.get(m.group(1))
                return (200, {"name": m.group(1), "template": t}) if t is not None else (404, None)
            self.templates[m.group(1)] = body["template"]
            return 202, {}
        if path == "/api/v1/provisioning/contact-points":
            if method == "GET":
                return 200, [dict(c, settings={k: ("[REDACTED]" if grafana_apply.SECRET_KEYS.search(k) else v)
                                               for k, v in c["settings"].items()})
                             for c in self.contact_points.values()]
            self.contact_points[body["uid"]] = body
            return 202, body
        m = re.fullmatch(r"/api/v1/provisioning/contact-points/(.+)", path)
        if m:
            self.contact_points[m.group(1)] = body
            return 202, {}
        m = re.fullmatch(r"/api/v1/provisioning/folder/([^/]+)/rule-groups/(.+)", path)
        if m:
            key = (m.group(1), m.group(2))
            if method == "GET":
                g = self.groups.get(key)
                return (200, g) if g else (404, {"message": "rule group not found"})
            if m.group(1) not in self.folders:
                return 404, {"message": "folder not found"}
            self.groups[key] = {"title": body["title"], "folderUid": m.group(1), "interval": body["interval"],
                                "rules": [dict(r, id=1, updated="now") for r in body["rules"]]}
            return 200, self.groups[key]
        if path == "/api/v1/provisioning/policies":
            if method == "GET":
                return 200, self.policies
            self.policies = body
            return 202, {}
        return 404, {"message": f"route not emulated: {method} {path}"}

    def edit_in_ui(self, uid):
        d = self.dashboards[uid]
        d["dashboard"] = dict(d["dashboard"], title="edited in the UI", version=d["dashboard"]["version"] + 1)
        d["versions"].append((d["dashboard"]["version"], ""))
        d["updatedBy"] = "alice"


class TestGrafanaApply(unittest.TestCase):
    ENV = {"PAGERDUTY_PAYMENTS_KEY": "pd-secret", "TEAMS_PAYMENTS_WORKFLOW_URL": "https://teams.example/wf",
           "WATCHDOG_HEARTBEAT_URL": "https://hb.example/x", "GRAFANA_TOKEN": "tok"}

    def setUp(self):
        self.fake = FakeGrafana()
        self.tmp = tempfile.mkdtemp()
        obs = os.path.join(self.tmp, "observability")
        os.makedirs(os.path.join(obs, "dashboards", "grafana"))
        os.makedirs(os.path.join(obs, "alerts", "grafana"))
        shutil.copy(os.path.join(TEMPLATES, "grafana-dashboard.json"),
                    os.path.join(obs, "dashboards", "grafana", "checkout-overview.json"))
        shutil.copy(os.path.join(TEMPLATES, "grafana-dashboard-provider.yaml"),
                    os.path.join(obs, "dashboards", "grafana", "provider.yaml"))
        shutil.copy(os.path.join(TEMPLATES, "alert-rules.grafana.yaml"), os.path.join(obs, "alerts", "grafana", "checkout.yaml"))
        shutil.copy(os.path.join(TEMPLATES, "grafana-notifications.yaml"),
                    os.path.join(obs, "alerts", "grafana", "notifications.yaml"))
        self.obs = obs
        self.saved_env = {k: os.environ.get(k) for k in self.ENV}
        os.environ.update(self.ENV)

    def tearDown(self):
        self.fake.stop()
        shutil.rmtree(self.tmp)
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def apply(self, *extra):
        return run(grafana_apply.main, ["--url", self.fake.url, "--path", self.obs, *extra])

    def test_shared_and_business_go_to_their_own_folder(self):
        for sub, name in (("shared", "shared-dashboards/grafana/microservice-otel.json"), ("business", "grafana-business-dashboard.json")):
            os.makedirs(os.path.join(self.obs, "dashboards", sub, "grafana"))
            shutil.copy(os.path.join(TEMPLATES, name), os.path.join(self.obs, "dashboards", sub, "grafana"))
        write(os.path.join(self.obs, "dashboards", "business", "grafana", "provider.yaml"),
              "apiVersion: 1\nproviders:\n  - {name: business, folder: Checkout product, folderUid: checkout-product}\n")
        project = grafana_apply.load_project(self.obs, "dashboards")
        self.assertEqual({"checkout-overview", "microservice-otel", "checkout-business"}, {d["uid"] for _, d in project.dashboards})
        folders = {os.path.relpath(k, self.obs): v[0] for k, v in project.dashboard_folders.items()}
        self.assertEqual({"dashboards/grafana": "checkout", "dashboards/business/grafana": "checkout-product"}, folders)
        code, out, err = self.apply("--only", "dashboards", "--apply")
        self.assertIn("checkout-business", out, err)
        self.assertEqual({"checkout-business": "checkout-product", "checkout-overview": "checkout", "microservice-otel": None},
                         self.fake.dashboard_folders)

    def test_dry_run_changes_nothing(self):
        code, out, err = self.apply()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.fake.writes, [])
        for expected in ("CREATE    folder", "CREATE    dashboard       checkout-overview",
                         "CREATE    rule-group      Checkout/checkout-slo", "CREATE    contact-point",
                         "SKIP      policies", "CHECK     datasource      prometheus"):
            self.assertIn(expected, out)
        self.assertNotIn("pd-secret", out)
        self.assertNotIn("teams.example", out)

    def test_apply_then_unchanged(self):
        code, out, err = self.apply("--apply")
        self.assertEqual(code, 0, out + err)
        self.assertIn("checkout", self.fake.folders)
        self.assertIn("checkout-overview", self.fake.dashboards)
        self.assertIn(("checkout", "checkout-slo"), self.fake.groups)
        self.assertEqual(len(self.fake.groups[("checkout", "checkout-slo")]["rules"]), 4)
        self.assertEqual(self.fake.contact_points["payments-teams-workflow"]["settings"]["url"], "https://teams.example/wf")
        self.assertEqual(self.fake.policies, {"receiver": "grafana-default-email"})  # without --include-policies
        code, out, _ = self.apply()
        self.assertEqual(code, 0)
        self.assertNotIn("CREATE", out)
        self.assertNotIn("UPDATE", out)
        self.assertIn("UNCHANGED dashboard", out)
        self.assertIn("UNCHANGED rule-group", out)

    def test_local_change_is_update(self):
        self.apply("--apply")
        path = os.path.join(self.obs, "dashboards", "grafana", "checkout-overview.json")
        d = json.loads(read(path))
        d["title"] = "Checkout — new title"
        write(path, json.dumps(d))
        code, out, _ = self.apply()
        self.assertIn("UPDATE    dashboard       checkout-overview", out)
        code, out, err = self.apply("--apply")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.fake.dashboards["checkout-overview"]["dashboard"]["title"], "Checkout — new title")

    def test_ui_edit_is_conflict(self):
        self.apply("--apply")
        self.fake.edit_in_ui("checkout-overview")
        code, out, _ = self.apply()
        self.assertIn("CONFLICT  dashboard", out)
        self.assertIn("alice", out)
        code, out, err = self.apply("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.dashboards["checkout-overview"]["dashboard"]["title"], "edited in the UI")
        code, out, err = self.apply("--apply", "--force")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.fake.dashboards["checkout-overview"]["dashboard"]["title"], "Checkout — overview")

    def test_rule_change_is_update(self):
        self.apply("--apply")
        path = os.path.join(self.obs, "alerts", "grafana", "checkout.yaml")
        write(path, read(path).replace("for: 2m", "for: 5m", 1))
        code, out, _ = self.apply()
        self.assertIn("UPDATE    rule-group", out)
        self.assertIn("checkout-burn-fast/for: 2m → 5m", out)

    def test_policies_only_with_flag(self):
        code, out, err = self.apply("--apply", "--include-policies")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.fake.policies["receiver"], "default-email")

    def test_missing_datasource_blocks(self):
        self.fake.datasources = set()
        code, out, _ = self.apply()
        self.assertEqual(code, 1)
        self.assertIn("ERROR     datasource      prometheus", out)
        code, out, err = self.apply("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.writes, [])

    def test_missing_env_blocks(self):
        os.environ.pop("TEAMS_PAYMENTS_WORKFLOW_URL")
        code, out, _ = self.apply("--apply")
        self.assertEqual(code, 1)
        self.assertIn("TEAMS_PAYMENTS_WORKFLOW_URL", out)
        self.assertEqual(self.fake.writes, [])

    def test_requires_token(self):
        os.environ.pop("GRAFANA_TOKEN")
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("GRAFANA_TOKEN", err)


if __name__ == "__main__":
    unittest.main()
