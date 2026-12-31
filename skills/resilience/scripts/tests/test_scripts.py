"""Tests for the resilience skill's scripts (standard library only).

    cd skills/resilience && python3 -m unittest discover -s scripts/tests -v
"""
from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import uuid
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
ASSETS = os.path.join(SCRIPTS, "assets")
TEMPLATES = os.path.join(os.path.dirname(SCRIPTS), "templates")
sys.path.insert(0, SCRIPTS)

import chaos  # noqa: E402
import scan_risks  # noqa: E402

ALL_RULES = {
    "RES-HTTP-01", "RES-HTTP-02", "RES-RETRY-01", "RES-RETRY-02", "RES-CB-01", "RES-CONS-01", "RES-CONS-02",
    "RES-CONS-03", "RES-CONS-04", "RES-CONS-05", "RES-CONS-06", "RES-CONS-07", "RES-CONS-08", "RES-MSG-01",
    "RES-MSG-02", "RES-MSG-03", "RES-BIZ-01", "RES-BIZ-02", "RES-BIZ-03", "RES-LIFE-01", "RES-LIFE-02",
    "RES-DB-01", "RES-DB-02", "RES-DB-03", "RES-CACHE-01", "RES-KAFKA-01", "RES-JOB-01",
    "RES-MONGO-01", "RES-MONGO-02", "RES-MONGO-03",
    "RES-REDIS-01", "RES-REDIS-02", "RES-REDIS-03",
    "RES-ES-01", "RES-ES-02", "RES-ES-03", "RES-ES-04",
}


def read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run(main: Callable[[List[str]], int], argv: List[str]) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


# =========================================================================== scan_risks


class TestFlatten(unittest.TestCase):
    def test_relaxed_binding_and_nesting(self):
        flat = scan_risks.flatten({"spring": {"data.redis": {"connect-timeout": "1s"},
                                              "cloud": {"openfeign": {"client": {"config": {
                                                  "Shipping_Api": {"readTimeout": 800}}}}}},
                                   "management": {"endpoint": {"health": {"group": {"liveness": {
                                       "include": ["livenessState", "db"]}}}}}})
        self.assertEqual(flat["spring.data.redis.connecttimeout"], "1s")
        self.assertEqual(flat["spring.cloud.openfeign.client.config.shipping_api.readtimeout".replace("_", "")], 800)
        self.assertEqual(flat["management.endpoint.health.group.liveness.include.1"], "db")

    def test_bracket_keys(self):
        flat = scan_risks.flatten({"spring": {"kafka": {"producer": {"properties": {"[max.block.ms]": 2000}}}}})
        self.assertIn("spring.kafka.producer.properties.max.block.ms", flat)

    def test_properties_and_yaml_lines(self):
        cfg = scan_risks.Config()
        scan_risks.parse_config_text("# c\nserver.shutdown=graceful\nspring.data.redis.connect_timeout: 2s\n",
                                     "application.properties", cfg)
        self.assertEqual(cfg.get("server.shutdown").value, "graceful")
        self.assertEqual(cfg.get("server.shutdown").line, 2)
        self.assertTrue(cfg.has("spring.data.redis.connecttimeout"))
        cfg2 = scan_risks.Config()
        scan_risks.parse_config_text("spring:\n  kafka:\n    producer:\n      acks: 1\n", "application.yml", cfg2)
        self.assertEqual(cfg2.get("spring.kafka.producer.acks").line, 4)

    def test_multi_document_yaml(self):
        cfg = scan_risks.Config()
        scan_risks.parse_config_text("a: 1\n---\nspring:\n  config:\n    activate:\n      on-profile: prod\nb: 2\n",
                                     "application.yml", cfg)
        self.assertTrue(cfg.has("a") and cfg.has("b"))


class TestMethodExtraction(unittest.TestCase):
    def test_java_methods_with_annotations_and_generics(self):
        src = '''class A {
    @PostMapping(value = "/x", consumes = {"application/json"})
    public ResponseEntity<List<String>> create(@RequestBody Map<String, Object> b) throws IOException {
        if (b.isEmpty()) { return null; }
        String s = "brace { does not count }";
        return ok();
    }
    void other() { new Thread(new Runnable() { public void run() {} }).start(); }
}'''
        ms = scan_risks.extract_methods(src)
        self.assertEqual([m.name for m in ms], ["create", "other"])
        self.assertIn("@PostMapping", ms[0].header)
        self.assertIn("return ok();", ms[0].body)
        self.assertEqual(ms[0].line, 3)

    def test_kotlin_fun(self):
        src = '''class A(private val repo: Repo) {
    @KafkaListener(topics = ["x"])
    fun on(e: Event) {
        repo.save(e)
    }

    fun sum(a: Int, b: Int): Int = a + b
}'''
        ms = scan_risks.extract_methods(src, kotlin=True)
        self.assertEqual([m.name for m in ms], ["on", "sum"])
        self.assertIn("@KafkaListener", ms[0].header)


class TestScanSampleRepo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.findings, _ = scan_risks.scan(os.path.join(ASSETS, "sample_repo"))
        cls.by_id: Dict[str, List[scan_risks.Finding]] = {}
        for f in cls.findings:
            cls.by_id.setdefault(f.id, []).append(f)

    def assertRule(self, rule: str, file_part: str, severity: Optional[str] = None):
        hits = [f for f in self.by_id.get(rule, []) if file_part in f.file]
        self.assertTrue(hits, f"{rule} not found in {file_part}: {[(f.id, f.file) for f in self.findings]}")
        if severity:
            self.assertTrue(any(f.severity == severity for f in hits), f"{rule} without severity {severity}")
        for f in hits:
            self.assertTrue(f.fix and f.line >= 1 and f.confidence in ("high", "medium", "low"))
        return hits

    def test_every_rule_fires(self):
        self.assertEqual(set(self.by_id), ALL_RULES)

    def test_http(self):
        self.assertRule("RES-HTTP-01", "HttpConfig.java", "high")
        self.assertRule("RES-HTTP-02", "ShippingClient.java", "high")

    def test_retry_and_cb(self):
        self.assertRule("RES-RETRY-01", "PaymentGateway.java", "high")
        r2 = self.by_id["RES-RETRY-02"]
        self.assertTrue(any("application.yml" in f.file for f in r2))        # instance without exponential backoff
        self.assertTrue(any("PaymentGateway" in f.file for f in r2))         # @Retryable without backoff
        self.assertRule("RES-CB-01", "PaymentGateway.java", "low")

    def test_consistency_and_messaging(self):
        self.assertRule("RES-CONS-01", "OrderService.java", "high")
        self.assertRule("RES-MSG-01", "PaymentListener.java", "high")
        self.assertRule("RES-MSG-02", "PaymentListener.java", "medium")
        self.assertRule("RES-MSG-03", "PaymentListener.java", "high")
        self.assertRule("RES-MSG-03", "application.yml", "medium")
        self.assertRule("RES-KAFKA-01", "application.yml", "medium")

    def test_partial_flow(self):
        hit = self.assertRule("RES-CONS-02", "CheckoutService.java", "high")[0]
        self.assertIn("4 external effects", hit.message)
        self.assertRule("RES-CONS-03", "CheckoutService.java", "medium")
        self.assertRule("RES-CONS-04", "CheckoutService.java", "medium")
        self.assertRule("RES-CONS-05", "CheckoutService.java", "high")
        self.assertRule("RES-CONS-06", "ShipmentListener.java", "high")

    def test_scheduled_job(self):
        self.assertRule("RES-JOB-01", "BillingJob.java", "medium")

    def test_business_rules(self):
        self.assertRule("RES-BIZ-01", "OrderController.java", "medium")
        self.assertRule("RES-BIZ-02", "OrderService.java", "medium")
        hit = self.assertRule("RES-BIZ-03", "OrderService.java", "medium")[0]
        self.assertEqual(hit.confidence, "high")
        self.assertIn("Stock", hit.message)

    def test_lifecycle_and_infra(self):
        self.assertRule("RES-LIFE-01", "StoreApplication.java", "medium")
        self.assertRule("RES-LIFE-02", "application.yml", "high")
        self.assertRule("RES-DB-01", "application.yml", "low")
        self.assertRule("RES-DB-02", "application.yml", "low")
        self.assertRule("RES-DB-03", "CustomerRepository.java", "medium")
        self.assertRule("RES-DB-03", "V1__store.sql", "low")
        self.assertRule("RES-CACHE-01", "application.yml", "medium")
        self.assertRule("RES-REDIS-01", "ProductCache.java", "high")
        self.assertRule("RES-REDIS-02", "application.yml", "medium")
        self.assertRule("RES-REDIS-02", "ProductCache.java", "low")
        self.assertRule("RES-REDIS-03", "ProductCache.java", "medium")
        self.assertRule("RES-ES-01", "CatalogRepository.java", "medium")
        self.assertRule("RES-ES-02", "CatalogSearch.java", "medium")
        self.assertRule("RES-ES-03", "CatalogSearch.java", "medium")
        self.assertRule("RES-ES-04", "CatalogSearch.java", "high")

    def test_src_test_is_ignored_by_default(self):
        self.assertFalse(any("src/test" in f.file for f in self.findings))
        withtests, _ = scan_risks.scan(os.path.join(ASSETS, "sample_repo"), include_tests=True)
        self.assertTrue(any("src/test" in f.file and f.id == "RES-HTTP-01" for f in withtests))

    def test_clean_repo_has_no_medium_or_high(self):
        findings, warnings = scan_risks.scan(os.path.join(ASSETS, "clean_repo"))
        self.assertEqual([(f.id, f.file) for f in findings if f.severity in ("high", "medium")], [])
        self.assertEqual(warnings, [])

    def test_cli_exit_codes_and_formats(self):
        repo = os.path.join(ASSETS, "sample_repo")
        code, out, _ = run(scan_risks.main, [repo, "--format", "markdown"])
        self.assertEqual(code, 1)
        self.assertIn("## High severity", out)
        self.assertIn("| ID | Location | Finding | Fix | Confidence |", out)
        code, out, _ = run(scan_risks.main, [repo, "--format", "json"])
        data = json.loads(out)
        self.assertEqual(set(f["id"] for f in data["findings"]), ALL_RULES)
        self.assertEqual(set(data["findings"][0]),
                         {"id", "severity", "file", "line", "message", "fix", "confidence"})
        code, _, _ = run(scan_risks.main, [os.path.join(ASSETS, "clean_repo")])
        self.assertEqual(code, 0)
        code, _, err = run(scan_risks.main, ["/does/not/exist/repo"])
        self.assertEqual(code, 2)
        self.assertIn("not found", err)

    def test_output_file(self):
        tmp = tempfile.mkdtemp()
        try:
            out = os.path.join(tmp, "audit.md")
            code, stdout, _ = run(scan_risks.main, [os.path.join(ASSETS, "sample_repo"), "--format", "markdown",
                                                    "--output", out])
            self.assertEqual(code, 1)
            self.assertIn("# Resilience risks", read(out))
        finally:
            shutil.rmtree(tmp)


class TestMissedFailureEvals(unittest.TestCase):
    """What the scan says on the code of the evals about failures that reached production. If the first one starts to
    fail, the scan learned to follow the key into another class: good, but the eval needs another failure it misses."""

    def codes(self, case: str) -> Set[str]:
        path = os.path.join(os.path.dirname(os.path.dirname(HERE)), "evals", case, "files")
        self.assertTrue(os.path.isdir(path), path)
        return {f["id"] for f in json.loads(run(scan_risks.main, [path, "--format", "json"])[1])["findings"]}

    def test_scan_is_silent_about_a_new_key_made_in_another_class(self):
        self.assertNotIn("RES-RETRY-01", self.codes("java-missed-duplicate-charge"))

    def test_scan_reports_the_failure_when_somebody_runs_it(self):
        self.assertIn("RES-RETRY-01", self.codes("java-missed-audit-never-ran"))


class TestSkillPages(unittest.TestCase):
    ROOT = os.path.dirname(SCRIPTS)
    # What makes the skill load. A shorter description may change the wording around them, never drop one.
    TRIGGERS = (
        "failures", "Java/Spring", "Toxiproxy", "WireMock", "Chaos Monkey", "Docker", "Testcontainers", "microservice pattern", "timeout",
        "retry with backoff", "circuit breaker", "bulkhead", "fallback", "idempotency key", "inbox", "outbox", "saga", "optimistic lock",
        "graceful shutdown", "load shedding", "proven before/after", "what if", "API", "database", "Kafka", "Redis", "goes down or gets slow",
        "endpoint/consumer", "fails midway", "resilience", "chaos engineering", "gameday", "cascading failure", "Resilience4j", "Hystrix",
        "rate limit", "idempotency,", "double click", "duplicate charge or message", "out of order", "DLQ/DLT", "consumer lag", "dual write",
        "partial flow", "compensation", "race condition", "oversell", "scheduled job on several replicas", "distributed lock", "ShedLock",
        "liveness/readiness", "reproduce an incident", "why its audit missed one", "logic bugs without failure/concurrency",
        "telemetry", "postmortems", "(use observability)", "load testing",
        "MySQL", "Oracle", "MongoDB", "Elasticsearch")

    def test_skill_description_fits(self):
        with open(os.path.join(self.ROOT, "SKILL.md"), encoding="utf-8") as fh:
            description = re.search(r"^description: (.*)$", fh.read(), re.M).group(1)
        self.assertLessEqual(len(description), 1024)
        self.assertNotIn(": ", description)          # without quotes, it would not be valid YAML
        for term in self.TRIGGERS:
            with self.subTest(term=term):
                self.assertIn(term, description)

    def test_fixes_point_to_pages_that_exist(self):
        for key, text in scan_risks.FIX.items():
            for path in re.findall(r"(?:references|templates)/[\w./-]+[\w/]", text):
                with self.subTest(fix=key, path=path):
                    self.assertTrue(os.path.exists(os.path.join(self.ROOT, path)))


class TestScanFixtures(unittest.TestCase):
    """Inline fixtures per rule (positive and negative cases)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def java(self, name: str, text: str) -> None:
        write(os.path.join(self.tmp, "src/main/java/x", name), text)

    def conf(self, text: str, name: str = "application.yml") -> None:
        write(os.path.join(self.tmp, "src/main/resources", name), text)

    def ids(self) -> List[str]:
        return [f.id for f in scan_risks.scan(self.tmp)[0]]

    def found(self) -> List[scan_risks.Finding]:
        return scan_risks.scan(self.tmp)[0]

    def warnings(self) -> List[str]:
        return scan_risks.scan(self.tmp)[1]

    def retried(self, body: str, extra: str = "") -> List[str]:
        self.java("G.java", """class G {
            @Retry(name = "g")
            public String charge(Req r) {
                HttpHeaders h = new HttpHeaders();
                """ + body + """
                return http.postForObject("/v1/charges", new HttpEntity<>(r, h), String.class);
            }
            """ + extra + """
        }""")
        return [i for i in self.ids() if i == "RES-RETRY-01"]

    def test_retry_with_a_key_that_changes_on_each_attempt(self):
        for body, extra in (
                ('h.set("Idempotency-Key", UUID.randomUUID().toString());', ""),
                ('h.add(IDEMPOTENCY_HEADER, UUID.randomUUID().toString());', ""),
                ('String key = UUID.randomUUID().toString();\n h.set("Idempotency-Key", key);', ""),
                ('h.set("Idempotency-Key", "pay-" + System.currentTimeMillis());', ""),
                ('h.set("Idempotency-Key", newKey());', "String newKey() { return UUID.randomUUID().toString(); }"),
                ('sign(h);', 'void sign(HttpHeaders h) { h.set("Idempotency-Key", UUID.randomUUID().toString()); }'),
                ('var options = RequestOptions.builder().setIdempotencyKey(UUID.randomUUID().toString()).build();', ""),
                ('String idempotencyKey = Instant.now().toString();\n h.set("X-Key", idempotencyKey);', "")):
            with self.subTest(body=body, extra=extra):
                self.assertEqual(["RES-RETRY-01"], self.retried(body, extra))
                self.assertIn("each attempt", next(f.message for f in self.found() if f.id == "RES-RETRY-01"))

    def test_retry_with_a_key_that_stays_the_same(self):
        for body, extra in (
                ('h.set("Idempotency-Key", r.idempotencyKey());', ""),
                ('h.set("Idempotency-Key", "order-" + r.orderId());', ""),
                ('h.set("Idempotency-Key", UUID.nameUUIDFromBytes(r.orderId().getBytes()).toString());', ""),
                ('h.set("Idempotency-Key", keys.computeIfAbsent(r.orderId(), id -> UUID.randomUUID().toString()));', ""),
                ('String key = store.find(r.orderId()).orElseGet(() -> UUID.randomUUID().toString());\n'
                 'h.set("Idempotency-Key", key);', ""),
                ('h.set("X-Request-Id", UUID.randomUUID().toString());\n h.set("Idempotency-Key", r.key());', ""),
                ('// never UUID.randomUUID() for the Idempotency-Key\n h.set("Idempotency-Key", r.key());', ""),
                ('String id = UUID.randomUUID().toString();\n h.set("X-Trace", id);\n h.set("Idempotency-Key", r.id());', ""),
                ('var order = UUID.randomUUID();\n h.set("Idempotency-Key", "order-" + r.key());', ""),
                ('h.set("Idempotency-Key", r.key());\n log.info("idempotencyKey=" + r.key() + UUID.randomUUID());', ""),
                ('h.set("Idempotency-Key", r.key());', "String key() { return UUID.randomUUID().toString(); }")):
            with self.subTest(body=body, extra=extra):
                self.assertEqual([], self.retried(body, extra))

    def test_a_comment_is_not_an_idempotency_key(self):
        self.assertEqual(["RES-RETRY-01"], self.retried("// TODO: send an Idempotency-Key"))
        self.assertEqual(["RES-RETRY-01"], self.retried('/* idempotent? */ h.set("X-Doc", "http://docs");'))

    def test_http_clients_with_and_without_timeout(self):
        self.java("A.java", "class A { WebClient w() { return WebClient.builder().build(); } }")
        self.assertIn("RES-HTTP-01", self.ids())
        self.java("A.java", """class A { WebClient w() {
            var http = HttpClient.create().responseTimeout(Duration.ofMillis(800));
            return WebClient.builder().clientConnector(new ReactorClientHttpConnector(http)).build(); } }""")
        self.assertNotIn("RES-HTTP-01", self.ids())

    def test_http_global_timeout_in_config(self):
        self.java("A.java", "class A { RestClient c() { return RestClient.create(); } }")
        self.assertIn("RES-HTTP-01", self.ids())
        self.conf("spring.http.client.connect-timeout=1s\nspring.http.client.read-timeout=2s\n",
                  "application.properties")
        self.assertNotIn("RES-HTTP-01", self.ids())

    def test_kotlin_rest_template(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/A.kt"), "class A { fun r() = RestTemplate() }")
        self.assertIn("RES-HTTP-01", self.ids())

    def test_feign_default_config_and_legacy_prefix(self):
        self.java("F.java", '@FeignClient("stock")\ninterface F {}')
        self.assertIn("RES-HTTP-02", self.ids())
        self.conf("feign:\n  client:\n    config:\n      default:\n        connectTimeout: 500\n"
                  "        readTimeout: 800\n")
        self.assertNotIn("RES-HTTP-02", self.ids())

    def test_retry_idempotency_mention_suppresses(self):
        body = """class G {
    @Retryable(backoff = @Backoff(delay = 100, multiplier = 2))
    Receipt charge(C c) { return rest.exchange("/c", HttpMethod.POST, new HttpEntity<>(c, h), Receipt.class).getBody(); }
}"""
        self.java("G.java", body)
        self.assertEqual(self.ids(), ["RES-RETRY-01"])
        self.java("G.java", body.replace("new HttpEntity<>(c, h)", 'new HttpEntity<>(c, headers("Idempotency-Key", c.id()))'))
        self.assertEqual(self.ids(), [])

    def test_resilience4j_default_config_inheritance(self):
        self.conf("""resilience4j:
  retry:
    configs:
      default:
        enable-exponential-backoff: true
    instances:
      shipping:
        max-attempts: 3
      payment:
        base-config: default
""")
        ids = self.ids()
        self.assertNotIn("RES-RETRY-02", ids)

    def test_retry_annotation_without_instance(self):
        self.java("G.java", 'class G { @Retry(name = "shipping") Quote quote() { return rest.getForObject("/c", Quote.class); } }')
        self.assertIn("RES-RETRY-02", self.ids())

    def test_circuit_breaker_with_fallback_is_clean(self):
        self.java("G.java", 'class G { @CircuitBreaker(name = "x", fallbackMethod = "fb") Quote c() { return null; } }')
        self.assertEqual(self.ids(), [])

    def test_fallback_on_the_retry_covers_the_circuit_breaker(self):
        """The retry is the outer layer: its fallback also answers for the open circuit."""
        self.java("G.java", """class G {
            @Retry(name = "x", fallbackMethod = "fb") @CircuitBreaker(name = "x") Quote c() { return null; } }""")
        self.assertNotIn("RES-CB-01", self.ids())

    def test_missing_fallback_is_asked_for_on_the_retry(self):
        """A fallback on the @CircuitBreaker answers before the @Retry sees the failure: the scan must not ask for it."""
        self.java("G.java", 'class G { @Retry(name = "x") @CircuitBreaker(name = "x") Quote c() { return null; } }')
        found = [f for f in self.found() if f.id == "RES-CB-01"]
        self.assertEqual(len(found), 1)
        self.assertIn("declare it on the @Retry", found[0].message)
        self.java("G.java", 'class G { @CircuitBreaker(name = "x") Quote c() { return null; } }')
        self.assertNotIn("@Retry", next(f for f in self.found() if f.id == "RES-CB-01").message)

    def test_dual_write_variants(self):
        self.java("S.java", """class S { void f(P p) { jdbcTemplate.update("insert", p.id());
            streamBridge.send("out", p); } }""")
        self.assertEqual(self.ids(), ["RES-CONS-01"])

    # ---- partial flow (RES-CONS-02..05)
    FEIGN = """@FeignClient(name = "x")
interface %s {
    @PostMapping("/a") void %s(@RequestParam("id") Long id);
    @GetMapping("/b/{id}") Info getStatus(@PathVariable("id") Long id);
}"""

    def clients(self) -> None:
        self.java("StockClient.java", self.FEIGN % ("StockClient", "reserve"))
        self.java("PaymentClient.java", self.FEIGN % ("PaymentClient", "charge"))

    def cons(self) -> List[scan_risks.Finding]:
        return [f for f in self.found() if f.id in ("RES-CONS-02", "RES-CONS-03", "RES-CONS-04", "RES-CONS-05")]

    def flow(self, body: str, header: str = "", extra: str = "") -> List[scan_risks.Finding]:
        self.clients()
        self.java("S.java", """class S {
    private final StockClient stock;
    private final PaymentClient payment;
    private final InboxRepository inbox;
    %s
    %s
    void f(Event e) { %s }
}""" % (extra, header, body))
        return self.cons()

    def test_partial_flow_endpoint_vs_listener_with_inbox(self):
        body = "stock.reserve(e.id()); payment.charge(e.id());"
        hits = self.flow(body)
        self.assertEqual([(f.id, f.severity) for f in hits], [("RES-CONS-02", "medium")])
        # the inbox silences RES-MSG-01, but does not protect the remote calls
        hits = self.flow("if (inbox.register(e.eventId()) == 0) return; " + body,
                         '@KafkaListener(topics = "t") @Transactional')
        self.assertEqual([(f.id, f.severity) for f in hits], [("RES-CONS-02", "high")])
        self.assertIn("inbox alone does not prevent", hits[0].message)
        self.assertIn("@Transactional rollback", hits[0].message)

    def test_partial_flow_ignores_reads_and_single_write(self):
        self.assertEqual(self.flow("stock.getStatus(e.id()); payment.getStatus(e.id()); payment.charge(e.id());"),
                         [])

    def test_partial_flow_exclusive_branches(self):
        self.assertEqual(self.flow("if (e.a()) { stock.reserve(e.id()); } else { payment.charge(e.id()); }"), [])

    def test_partial_flow_through_private_methods_reports_once(self):
        hits = self.flow("a(e); b(e);", extra="""void entry(Event e) { f(e); }
    private void a(Event e) { stock.reserve(e.id()); }
    private void b(Event e) { this.payment.charge(e.id()); }""")
        self.assertEqual([f.id for f in hits], ["RES-CONS-02"])
        self.assertIn("f():", hits[0].message)

    def test_partial_flow_listener_delegates_to_service_and_port(self):
        self.java("L.java", """class L { private final S s;
            @KafkaListener(topics = "t") void on(Event e) { s.process(e); } }""")
        self.java("Port.java", "interface Charge { void charge(Long id); }")
        self.java("Adapter.java", """class HttpCharge implements Charge { private final RestClient http;
            public void charge(Long id) { http.post().uri("/c").retrieve(); } }""")
        self.java("S.java", """class S { private final Charge charge; private final InvoiceGateway invoice;
            void process(Event e) { charge.charge(e.id()); invoice.emit(e.id()); } }""")
        hits = self.cons()
        self.assertEqual([(f.id, f.severity, f.confidence) for f in hits], [("RES-CONS-02", "high", "medium")])

    def test_partial_flow_http_plus_message(self):
        hits = self.flow('payment.charge(e.id()); kafkaTemplate.send("paid", e);')
        self.assertEqual([f.id for f in hits], ["RES-CONS-02"])
        self.assertIn("message publication", hits[0].message)

    def test_partial_flow_compensation_without_state_still_reported(self):
        hits = self.flow("""stock.reserve(e.id());
            try { payment.charge(e.id()); } catch (Exception x) { compensate(e); throw x; }""")
        self.assertEqual([f.id for f in hits], ["RES-CONS-02"])
        self.assertIn("lost in a crash", hits[0].message)

    def test_partial_flow_durable_saga_is_clean(self):
        body = "stock.reserve(e.id()); payment.charge(e.id());"
        self.assertEqual(self.flow(body, extra="private final SagaRepository sagas;"), [])
        self.clients()
        self.java("S.java", """package x;
import io.temporal.workflow.Workflow;
class S { StockClient stock; PaymentClient payment; void f(Event e) { %s } }""" % body)
        self.assertEqual(self.cons(), [])

    def test_remote_write_in_transaction(self):
        self.assertEqual([f.id for f in self.flow("payment.charge(e.id());", "@Transactional")], ["RES-CONS-03"])
        self.assertEqual(self.flow("payment.charge(e.id());"), [])
        self.assertEqual(self.flow("payment.getStatus(e.id());", "@Transactional"), [])

    def test_remote_write_in_loop(self):
        for body in ("for (Long id : e.ids()) { payment.charge(id); }", "for (Long id : e.ids()) payment.charge(id);",
                     "e.ids().forEach(id -> payment.charge(id));"):
            self.assertEqual([f.id for f in self.flow(body)], ["RES-CONS-04"], body)
        self.assertEqual(self.flow("for (Long id : e.ids()) { log.info(id); } payment.charge(e.id());"), [])

    def test_swallowed_remote_error(self):
        self.assertEqual([f.id for f in self.flow(
            'try { payment.charge(e.id()); } catch (Exception x) { log.error("failed", x); }')], ["RES-CONS-05"])
        for handled in ("throw new Failure(x);", "order.setStatus(PAYMENT_PENDING);", "return;"):
            self.assertEqual(self.flow("try { payment.charge(e.id()); } catch (Exception x) { %s }" % handled), [],
                             handled)

    def test_partial_flow_kotlin(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/S.kt"), """class S(private val stock: StockClient, private val payment: PaymentClient) {
    @KafkaListener(topics = ["t"])
    fun on(e: Event) {
        stock.reserve(e.id)
        payment.charge(e.id)
    }
}""")
        self.clients()
        self.assertIn(("RES-CONS-02", "high"), [(f.id, f.severity) for f in self.cons()])

    # ---- long flow with several stores (RES-CONS-06, --flows)
    LISTENER = """class L { private final Flow flow;
    @KafkaListener(topics = "orders") public void on(OrderEvent e) { flow.process(e); } }"""

    def flows(self) -> List[scan_risks.Flow]:
        s = scan_risks.Scanner(self.tmp)
        s.scan()
        return s.flows()

    def multi(self) -> List[scan_risks.Finding]:
        return [f for f in self.found() if f.id == "RES-CONS-06"]

    def test_synchronous_flow_with_every_store_in_order(self):
        self.java("L.java", self.LISTENER)
        self.java("StockService.java", """class StockService { private final StockRepository repo;
            public void decrease(OrderEvent e) { repo.save(x(e)); } }""")
        self.java("Flow.java", """class Flow {
    private final OrderRepository orders; private final StockService stock; private final MongoTemplate mongo;
    private final JdbcClient legacy; private final StringRedisTemplate redis; private final S3Client s3;
    private final KafkaTemplate<String, String> kafka; private final JavaMailSender mail; private final RestClient rest;
    @Transactional public void process(OrderEvent e) {
        if (orders.existsById(e.id())) return;
        orders.save(a(e));
        stock.decrease(e);
        mongo.insert(c(e));
        legacy.sql("insert into x values (?)").param(e.id()).update();
        redis.opsForValue().set(e.id(), "x");
        rest.post().uri("/charges").retrieve();
        s3.putObject(r(e), body(e));
        kafka.send("done", e.id());
        mail.send(msg(e));
        legacy.sql("select 1").query(Integer.class).single();
        redis.opsForValue().get(e.id());
    } }""")
        (flow,) = self.flows()
        self.assertEqual((flow.entry, flow.trigger), ("L.on", "KafkaListener"))
        self.assertEqual([st.store for st in flow.steps], ["database", "database", "mongo", "database", "redis", "http", "s3",
                                                           "messaging", "mail"])
        self.assertEqual(flow.steps[1].via, "Flow.process → StockService.decrease")
        self.assertEqual(flow.steps[1].transaction, flow.steps[0].transaction)      # propagates to the called bean
        self.assertEqual(flow.units(), 7)                                           # the 3 database writes are one commit
        (hit,) = self.multi()
        self.assertEqual(hit.severity, "high")
        self.assertIn("9 writes in 7 separate commits", hit.message)

    def test_two_databases_in_one_transactional_method(self):
        self.java("Cfg.java", """package x;
@EnableJpaRepositories(basePackages = "x.orders", transactionManagerRef = "ordersTm")
class A {}
@EnableJpaRepositories(basePackages = "x.ledger", transactionManagerRef = "ledgerTm")
class B {}""")
        self.java("O.java", "package x.orders;\ninterface OrderRepository extends JpaRepository<Order, Long> {}")
        self.java("G.java", "package x.ledger;\ninterface EntryRepository extends JpaRepository<Entry, Long> {}")
        self.java("L.java", """class L { private final OrderRepository orders; private final EntryRepository entries;
            @KafkaListener(topics = "t") @Transactional void on(Event e) { orders.save(a(e)); entries.save(b(e)); } }""")
        (flow,) = self.flows()
        self.assertEqual([st.store for st in flow.steps], ["database:ordersTm", "database:ledgerTm"])
        self.assertIn("@Transactional covers only one database", self.multi()[0].message)

    def test_two_databases_in_handwritten_repositories(self):
        self.java("Cfg.java", """class Cfg { @Bean @Primary DataSource ordersDataSource(DataSourceProperties p) { return x(p); }
            @Bean DataSource ledgerDataSource(@Qualifier("ledger") DataSourceProperties p) { return x(p); } }""")
        for name, field in (("Orders", "ordersJdbc"), ("Ledger", "ledgerJdbc")):
            self.java(name + "Repository.java", """class %sRepository { private final JdbcTemplate %s;
                void store(Event e) { %s.update("insert into t values (?)", e.id()); } }""" % (name, field, field))
        self.java("L.java", """class L { private final OrdersRepository orders; private final LedgerRepository ledger;
            @KafkaListener(topics = "t") @Transactional void on(Event e) { orders.store(e); ledger.store(e); } }""")
        self.assertEqual([st.store for st in self.flows()[0].steps], ["database:ordersJdbc", "database:ledgerJdbc"])
        self.assertEqual(len(self.multi()), 1)

    def test_same_database_with_and_without_transaction(self):
        code = """class L { private final ARepository a; private final BRepository b;
            @KafkaListener(topics = "t") %s void on(Event e) { a.save(x(e)); b.save(y(e)); } }"""
        self.java("L.java", code % "@Transactional")
        self.assertEqual(self.multi(), [])
        self.assertEqual(self.flows()[0].units(), 1)            # still in the inventory
        self.java("L.java", code % "")
        self.assertEqual([f.severity for f in self.multi()], ["high"])

    def test_reads_and_single_write_are_not_a_flow(self):
        self.java("L.java", """class L { private final ARepository a; private final MongoTemplate mongo;
            @KafkaListener(topics = "t") void on(Event e) { a.findById(e.id()); mongo.findOne(q(e), X.class); a.save(x(e)); } }""")
        self.assertEqual((self.flows(), self.multi()), ([], []))

    def test_flow_through_spring_event_handler_list_and_method_reference(self):
        step = """@Service class S%d implements Step { private final A%dRepository repo;
            %s public void run(OrderEvent e) { repo.save(x(e)); } }"""
        self.java("Step.java", "interface Step { void run(OrderEvent e); }")
        for body, header in (("steps.forEach(s -> s.run(e));", ""), ("for (Step s : steps) { s.run(e); }", ""),
                             ("publisher.publishEvent(e);", "@EventListener"),
                             ("run(s0::run); run(s1::run);", "")):
            with self.subTest(body=body):
                for i in range(2):
                    self.java("S%d.java" % i, step % (i, i, header))
                self.java("L.java", """class L { private final List<Step> steps; private final ApplicationEventPublisher publisher;
                    private final S0 s0; private final S1 s1;
                    @KafkaListener(topics = "t") public void on(OrderEvent e) { %s } }""" % body)
                (flow,) = self.flows()
                self.assertEqual([st.label for st in flow.steps], ["A0Repository.save", "A1Repository.save"])

    def test_mapper_is_a_store_only_in_mybatis(self):
        self.java("L.java", """class L { private final JsonMapper json; private final StockMapper stock; private final ARepository a;
            @KafkaListener(topics = "t") void on(Event e) { json.writeValueAsString(e); stock.decrease(e.id()); a.save(x(e)); } }""")
        self.assertEqual(self.flows(), [])
        self.java("StockMapper.java", "import org.apache.ibatis.annotations.Mapper;\n@Mapper interface StockMapper { int decrease(Long id); }")
        self.assertEqual([st.label for st in self.flows()[0].steps], ["StockMapper.decrease", "ARepository.save"])

    def test_dual_write_across_classes(self):
        self.java("C.java", """class C { private final ARepository a; private final ObjectProvider<Publisher> publisher;
            @PostMapping("/x") void f(E e) { a.save(x(e)); publisher.ifAvailable(p -> p.created(e)); } }""")
        self.java("Publisher.java", """class Publisher { private final KafkaTemplate<String, String> t;
            void created(E e) { t.send("out", e.id()); } }""")
        self.assertEqual([f.severity for f in self.multi()], ["medium"])

    def test_flow_marks_saga_loop_and_exclusive_branches(self):
        code = """class L { private final ARepository a; private final MongoTemplate mongo; %s
            @KafkaListener(topics = "t") void on(Event e) { %s } }"""
        self.java("L.java", code % ("SagaRepository sagas;", "a.save(x(e)); mongo.insert(y(e));"))
        self.assertTrue(self.flows()[0].durable)
        self.assertEqual(self.multi(), [])
        self.java("L.java", code % ("", "a.save(x(e)); for (Item i : e.items()) { mongo.insert(i); }"))
        self.assertEqual([st.loop for st in self.flows()[0].steps], [False, True])
        self.java("L.java", code % ("", "if (e.ok()) { a.save(x(e)); } else { mongo.insert(y(e)); }"))
        self.assertEqual(self.flows(), [])

    def test_swallowed_error_in_any_store(self):
        code = """class S { private final %s dep; void f(Event e) {
            try { dep.%s; } catch (%s x) { log.error("failed", x); } } }"""
        for typ, call, exc, expected in (
                ("LedgerRepository", "save(x(e))", "Exception", ["high"]), ("MongoTemplate", "insert(e)", "Exception", ["high"]),
                ("JavaMailSender", "send(m(e))", "Exception", ["low"]), ("LedgerRepository", "findById(e.id())", "Exception", []),
                ("InboxRepository", "save(x(e))", "DataIntegrityViolationException", [])):
            with self.subTest(typ=typ, exc=exc):
                self.java("S.java", code % (typ, call, exc))
                self.assertEqual([f.severity for f in self.found() if f.id == "RES-CONS-05"], expected)

    def test_fallback_that_pretends_success(self):
        code = """class S { private final RestClient rest;
            @CircuitBreaker(name = "p", fallbackMethod = "fb") Receipt pay(Order o) { rest.post().uri("/c").retrieve(); return r; }
            Receipt fb(Order o, Exception x) { %s } }"""
        self.java("S.java", code % "return new Receipt(o.id());")
        self.assertEqual([f.id for f in self.found() if f.id.startswith("RES-CONS")], ["RES-CONS-05"])
        self.java("S.java", code % "return Receipt.pending(o.id());")
        self.assertEqual([f for f in self.found() if f.id.startswith("RES-CONS")], [])

    # ---- scheduled jobs (RES-JOB-01)
    JOB = """class J { private final PaymentClient payment; private final InvoiceRepository invoices;
        private final JdbcTemplate jdbc; private final JavaMailSender mail; private final LockingTaskExecutor executor;
        @Scheduled(cron = "0 0 2 * * *") %s void run() { %s } }"""

    def jobs(self, body: str, header: str = "") -> List[str]:
        self.clients()
        self.java("J.java", self.JOB % (header, body))
        return [f.severity for f in self.found() if f.id == "RES-JOB-01"]

    def test_job_without_protection(self):
        for body, expected in (
                ("payment.charge(1L);", ["medium"]), ("mail.send(m);", ["medium"]),
                ('kafkaTemplate.send("t", e);', ["medium"]), ("payment.charge(1L); // ShedLock would help", ["medium"]),
                ("invoices.save(i);", ["low"]), ('jdbc.update("insert into report values (1)");', ["low"]),
                ('jdbc.update("""\n    insert into report values (1)""");', ["low"]),
                ('jdbc.update("delete from token where expired");', []), ('jdbc.update("update t set x = 1");', []),
                ("invoices.deleteExpired();", []), ("invoices.findAll();", [])):
            with self.subTest(body=body):
                self.assertEqual(self.jobs(body), expected)

    def test_job_protections(self):
        for header, body in (
                ('@SchedulerLock(name = "j")', ""),
                ("", 'jdbc.query("select id from invoice for update skip locked", m);'),
                ("", 'jdbc.query("select pg_try_advisory_xact_lock(1)", m);'),
                ("", "executor.executeWithLock(r, c);"),
                ("", 'jdbc.update("update job_lease set lease_until = now() where token = ?", t);')):
            with self.subTest(header=header, body=body):
                self.assertEqual(self.jobs(body + " payment.charge(1L);", header), [])

    def test_lock_on_one_job_does_not_cover_the_other(self):
        self.clients()
        self.java("J.java", """class J { private final PaymentClient payment;
            @Scheduled(fixedDelay = 1) @SchedulerLock(name = "a") void a() { payment.charge(1L); }
            @Scheduled(fixedDelay = 1) void b() { payment.charge(2L); } }""")
        self.assertEqual([f.message.split("(")[0] for f in self.found() if f.id == "RES-JOB-01"], ["b"])

    def test_job_protection_outside_the_job(self):
        head = "class J { private final PaymentClient payment; %s @Scheduled(fixedDelay = 1) void run() { %s } }"
        query = '@Query(value = "select * from invoice for update skip locked", nativeQuery = true)'
        for field, body, files in (
                ("private final InvoiceRepository repo;", "for (var i : repo.claimDue()) payment.charge(1L);",
                 {"InvoiceRepository.java": "interface InvoiceRepository extends JpaRepository<Invoice, Long> { %s "
                                            "List<Invoice> claimDue(); }" % query}),
                ("private final ClaimDao dao;", "dao.claim().forEach(i -> payment.charge(1L));",
                 {"ClaimDao.java": 'class ClaimDao { static final String SQL = "select 1 for update skip locked"; '
                                   "List<Long> claim() { return jdbc.query(SQL, m); } }"}),
                ("private final B b;", "b.bill();",
                 {"B.java": 'class B { private final PaymentClient payment; @SchedulerLock(name = "b") '
                            "void bill() { payment.charge(1L); } }"}),
                ("private final RedisLockRegistry locks;", 'if (locks.obtain("x").tryLock()) payment.charge(1L);', {}),
                ("private final RedissonClient redisson;", 'if (redisson.getLock("x").tryLock()) payment.charge(1L);', {}),
                ("", 'q.setHint("x", LockOptions.SKIP_LOCKED); payment.charge(1L);', {})):
            with self.subTest(body=body):
                self.clients()
                for name, text in files.items():
                    self.java(name, text)
                self.java("J.java", head % (field, body))
                self.assertEqual([f.file for f in self.found() if f.id == "RES-JOB-01"], [])

    def test_job_protection_that_is_not_one(self):
        self.assertEqual(self.jobs("payment.charge(1L); auth.releaseToken();"), ["medium"])
        self.clients()
        self.java("J.java", """class J { private final PaymentClient payment; private final JdbcTemplate jdbc;
            @Scheduled(fixedDelay = 1) void a() { jdbc.query("select 1 for update skip locked", m); payment.charge(1L); }
            @Scheduled(fixedDelay = 1) void b() { payment.charge(2L); }
            // @Scheduled(fixedDelay = 1)
            void c() { payment.charge(3L); } }""")
        self.assertEqual([f.message.split("(")[0] for f in self.found() if f.id == "RES-JOB-01"], ["b"])

    def test_job_insert_in_a_constant_and_kotlin_statement(self):
        self.java("J.java", """class J { private final JdbcTemplate jdbc;
            static final String ADD = "insert into report values (1)"; static final String DROP = "delete from report";
            @Scheduled(fixedDelay = 1) void a() { jdbc.update(ADD); }
            @Scheduled(fixedDelay = 1) void b() { jdbc.update(DROP); } }""")
        self.java("K.kt", """class K(private val invoices: InvoiceRepository, private val jdbc: JdbcTemplate) {
            @Scheduled(fixedDelay = 1)
            fun k() {
                invoices.save(Invoice())
                jdbc.update("delete from t")
            }
        }""")
        self.assertEqual(sorted((f.message.split("(")[0], f.severity) for f in self.found() if f.id == "RES-JOB-01"),
                         [("a", "low"), ("k", "low")])

    def test_job_reaches_the_effect_through_a_service(self):
        self.clients()
        self.java("B.java", "class B { private final PaymentClient payment; void bill() { payment.charge(1L); } }")
        self.java("J.java", "class J { private final B b; @Scheduled(fixedDelay = 1) void run() { b.bill(); } }")
        self.assertEqual([f.file.split("/")[-1] for f in self.found() if f.id == "RES-JOB-01"], ["J.java"])

    def test_kotlin_job(self):
        self.clients()
        self.java("J.kt", """class J(private val payment: PaymentClient) {
            @Scheduled(fixedDelay = 1) fun run() { payment.charge(1L) } }""")
        self.assertEqual([f.severity for f in self.found() if f.id == "RES-JOB-01"], ["medium"])

    def test_pattern_templates_have_no_unprotected_job(self):
        found, _ = scan_risks.scan(os.path.join(TEMPLATES, "patterns"))
        self.assertEqual([(f.file, f.line) for f in found if f.id == "RES-JOB-01"], [])

    def test_flows_cli(self):
        self.java("L.java", """class L { private final ARepository a; private final MongoTemplate mongo;
            @KafkaListener(topics = "t") void on(Event e) { a.save(x(e)); mongo.insert(y(e)); } }""")
        for fmt, expected in (("text", "2 steps, 2 separate commits"), ("markdown", "| 2 | MongoTemplate.insert | mongo |")):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(scan_risks.main([self.tmp, "--flows", "--format", fmt]), 0)
            self.assertIn(expected, out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            scan_risks.main([self.tmp, "--flows", "--format", "json"])
        self.assertEqual(json.loads(out.getvalue())["flows"][0]["separate_commits"], 2)

    def test_saga_template_is_clean(self):
        folder = os.path.join(TEMPLATES, "patterns", "saga")
        found, _ = scan_risks.scan(folder)
        self.assertEqual([(f.id, f.file, f.line) for f in found if f.id.startswith("RES-CONS")], [])

    def test_listener_with_dedupe_is_clean(self):
        self.java("L.java", """class L {
    @RabbitListener(queues = "q")
    void on(Event e) {
        if (inbox.register(e.eventId()) == 0) return;
        balance.save(e);
    }
}""")
        self.assertEqual(self.ids(), [])
        # existsBy...Event + save counts as dedupe (no RES-MSG-01), but it is check-then-act (RES-BIZ-02)
        self.java("L.java", """class L {
    @RabbitListener(queues = "q")
    void on(Event e) {
        if (repo.existsByEventId(e.eventId())) return;
        balance.save(e);
    }
}""")
        self.assertEqual(self.ids(), ["RES-BIZ-02"])

    def test_listener_kotlin_increment_without_dedupe(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/L.kt"), """class L(private val accounts: Accounts) {
    @SqsListener("payments")
    fun on(e: Payment) {
        val c = accounts.get(e.account)
        c.balance += e.amount
    }
}""")
        self.assertIn("RES-MSG-01", self.ids())

    def test_kafka_error_handler_suppresses_msg02(self):
        self.java("L.java", '''class L { @KafkaListener(topics = "t") void on(String s) { log.info(s); } }''')
        self.assertEqual(self.ids(), ["RES-MSG-02"])
        self.java("K.java", "class K { @Bean CommonErrorHandler eh() { return new DefaultErrorHandler(); } }")
        self.assertEqual(self.ids(), [])

    def test_commit_sync_after_effect_is_fine(self):
        self.java("L.java", """class L { @KafkaListener(topics = "t") void on(Event e, Acknowledgment ack) {
            inbox.register(e.eventId()); repo.save(e); ack.acknowledge(); } }
            class K { DefaultErrorHandler h; }""")
        self.assertEqual(self.ids(), [])

    def test_listener_delegating_effect_to_service(self):
        self.java("L.java", """class L { @KafkaListener(topics = "t") void on(Event e, Acknowledgment ack) {
            ack.acknowledge(); accountService.apply(e); } }
            class K { DefaultErrorHandler h; }""")
        self.java("S.java", """class S { @Transactional public void apply(Event e) {
            Account c = repo.findById(e.accountId()).orElseThrow();
            c.setBalance(c.getBalance().add(e.amount())); repo.save(c); } }""")
        ids = self.ids()
        self.assertIn("RES-MSG-01", ids)
        self.assertIn("RES-MSG-03", ids)
        self.assertIn("RES-BIZ-03", ids)

    def test_listener_delegating_to_idempotent_service(self):
        self.java("L.java", """class L { @KafkaListener(topics = "t") void on(Event e) { accountService.apply(e); } }
            class K { DefaultErrorHandler h; }""")
        self.java("S.java", """class S { public void apply(Event e) {
            if (inbox.register(e.eventId()) == 0) return; repo.save(e); } }""")
        self.assertNotIn("RES-MSG-01", self.ids())

    def test_request_mapping_post(self):
        self.java("C.java", """class C {
    @RequestMapping(value = "/p", method = RequestMethod.POST)
    R create(@RequestBody P p) { return s.create(p); }
}""")
        self.assertEqual(self.ids(), ["RES-BIZ-01"])

    def test_check_then_act_find_is_present(self):
        self.java("S.java", """class S { void f(P p) {
            if (repo.findByOrderId(p.orderId()).isPresent()) return;
            repo.save(p); } }""")
        self.assertEqual(self.ids(), ["RES-BIZ-02"])

    def test_rmw_version_lock_and_unknown_type(self):
        self.java("E.java", "@Entity\nclass Account { @Id Long id; long balance; }")
        self.java("R.java", "interface AccountRepo extends JpaRepository<Account, Long> {}")
        self.java("S.java", """class S { private final AccountRepo accounts;
    void debit(long id, long v) { var c = accounts.findById(id).orElseThrow(); c.setBalance(c.getBalance() - v); }
}""")
        hits = [f for f in self.found() if f.id == "RES-BIZ-03"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].confidence, "high")
        self.java("E.java", "@Entity\nclass Account { @Id Long id; long balance; @Version long version; }")
        self.assertNotIn("RES-BIZ-03", self.ids())
        # entity without @Version, but method with @Lock
        self.java("E.java", "@Entity\nclass Account { @Id Long id; long balance; }")
        self.java("S.java", """class S { private final AccountRepo accounts;
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    void debit(long id, long v) { var c = accounts.findById(id).orElseThrow(); c.setBalance(c.getBalance() - v); }
}""")
        self.assertNotIn("RES-BIZ-03", self.ids())
        # unknown type → low confidence
        self.java("S.java", """class S {
    void debit(long id, long v) { var c = wallets.findById(id).orElseThrow(); c.setBalance(c.getBalance() - v); }
}""")
        hits = [f for f in self.found() if f.id == "RES-BIZ-03"]
        self.assertEqual([h.confidence for h in hits], ["low"])

    def test_rmw_kotlin_entity_with_version_in_constructor(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/E.kt"),
              "@Entity\nclass Stock(@Id val id: Long, var quantity: Int, @Version var version: Long = 0)\n")
        write(os.path.join(self.tmp, "src/main/kotlin/x/S.kt"), """class S(private val repo: StockRepository) {
    fun reserve(id: Long, n: Int) {
        val e: Stock = repo.findById(id).orElseThrow()
        e.quantity -= n
    }
}""")
        self.assertNotIn("RES-BIZ-03", self.ids())

    def test_lifecycle_and_liveness_list(self):
        self.java("App.java", "@SpringBootApplication\nclass App {}")
        self.conf("management:\n  endpoint:\n    health:\n      group:\n        liveness:\n"
                  "          include:\n            - livenessState\n            - redis\n")
        self.assertEqual(sorted(self.ids()), ["RES-LIFE-01", "RES-LIFE-02"])
        self.conf("server:\n  shutdown: graceful\nmanagement.endpoint.health.group.liveness.include: livenessState\n")
        self.assertEqual(self.ids(), [])

    def test_db_timeouts(self):
        self.conf("spring:\n  datasource:\n    url: jdbc:postgresql://db/app\n")
        self.assertEqual(sorted(self.ids()), ["RES-DB-01", "RES-DB-02"])
        self.conf("spring:\n  datasource:\n    url: jdbc:postgresql://db/app\n    hikari:\n      connectionTimeout: 2000\n"
                  "  jpa:\n    properties:\n      jakarta.persistence.query.timeout: 5000\n")
        self.assertEqual(self.ids(), [])

    # ---- missing index (RES-DB-03)
    DDL = """create table orders (id bigint primary key, customer_id bigint not null, email text, status text,
        created_at timestamptz, code text unique);
        """
    ENTITY = """@Entity @Table(name = "orders"%s) class Order { @Id private Long id; private String email; private String status;
        @ManyToOne @JoinColumn(name = "customer_id") private Customer customer; private Instant createdAt; private String code; }"""

    def filters(self, ddl: str, *queries: str, table: str = "") -> List[Tuple[str, str]]:
        """(table and columns, severity) reported for these repository methods."""
        write(os.path.join(self.tmp, "src/main/resources/db/migration/V1__a.sql"), ddl)
        self.java("Order.java", self.ENTITY % table)
        self.java("OrderRepository.java", "interface OrderRepository extends JpaRepository<Order, Long> { %s }" % " ".join(queries))
        return self.indexes()

    def indexes(self) -> List[Tuple[str, str]]:
        return [(re.search(r"\w+ \([^—]*?\)(?= and| —)", f.message).group(0), f.severity) for f in self.found() if f.id == "RES-DB-03"]

    def test_index_missing_for_a_query(self):
        native = '@Query(value = "%s", nativeQuery = true) List<Order> q();'
        jpql = '@Query("%s") List<Order> q(Long id);'
        for query, expected in (
                ("List<Order> findByEmail(String e);", "orders (email)"),
                ("boolean existsByCustomerId(Long id);", "orders (customer_id)"),
                ("List<Order> findByCustomer(Customer c);", "orders (customer_id)"),
                ("List<Order> findByCustomerIdAndStatusOrderByCodeDesc(Long id, String s);", "orders (customer_id, status)"),
                ("List<Order> findByCodeOrEmail(String c, String e);", "orders (email)"),
                ("List<Order> findByCodeIgnoreCase(String c);", "orders (upper(code))"),
                ("List<Order> findByCreatedAtBefore(Instant i);", "orders (created_at)"),
                (jpql % "select o from Order o where o.customer.id = :id and o.createdAt > :d", "orders (customer_id, created_at)"),
                (native % "select * from orders where email = ? order by code", "orders (email)"),
                (native % "select 1 from item i join orders o on o.id = i.order_id where o.email = ?", "orders (email)"),
                (native % "delete from orders where id in (select id from orders where created_at < now() limit 10)", "orders (created_at)"),
                (native % "update orders set status = 'X', code = null where created_at between ? and ? and status = 'A'",
                 "orders (created_at, status)")):
            with self.subTest(query=query):
                self.assertEqual(self.filters(self.DDL, query), [(expected, "medium")])

    def test_index_that_serves_the_query(self):
        for ddl, query in (
                ("", "Order findByCode(String c);"), ("", "Order findByIdAndEmail(Long id, String e);"),
                ("create index i on orders (email, status);", "Order findByEmail(String e);"),
                ("create index concurrently if not exists i on public.orders using btree (email);", "Order findByEmail(String e);"),
                ("create index on orders (email);", "Order findByEmail(String e);"),
                ("create index i on orders (upper(email));", "Order findByEmailIgnoreCase(String e);"),
                ("create index i on orders (created_at) where status = 'DUE';", "List<Order> findByStatus(String s);"),
                ("alter table orders add constraint u unique (email);", "Order findByEmail(String e);"),
                # no index would serve these
                ("", "List<Order> findByEmailContaining(String e);"), ("", "List<Order> findByEmailNot(String e);"),
                ("", '@Query(value = "select * from orders where email like \'%x\'") List<Order> q();'),
                ("", '@Query("select o from Order o where o.id = :id") Order findByEmail(Long id);'),
                # not a column of this table: nothing can be said
                ("", "List<Order> findByCustomerEmail(String e);")):
            with self.subTest(ddl=ddl, query=query):
                self.assertEqual(self.filters(self.DDL + ddl, query), [])

    JOINS = DDL + """create index o on orders (customer_id);
        create table order_items (id bigint primary key, order_id bigint references orders(id), sku text, quantity int);
        create index i1 on order_items (order_id); create index i2 on order_items (sku);
        create table customers (id bigint primary key, email text unique, tier text);
        """

    def joined(self, query: str, native: bool = False) -> List[Tuple[str, str]]:
        self.java("OrderItem.java", """@Entity @Table(name = "order_items") class OrderItem { @Id private Long id; @ManyToOne private Order order;
            private String sku; private int quantity; }""")
        self.java("Customer.java", '@Entity @Table(name = "customers") class Customer { @Id private Long id; private String email; private String tier; }')
        with mock.patch.object(type(self), "ENTITY", self.ENTITY.replace(
                "private Instant", '@OneToMany(mappedBy = "order") private List<OrderItem> items; private Instant')):
            return self.filters(self.JOINS, '@Query(value = "%s", nativeQuery = %s) List<Order> q(String a);' % (query, str(native).lower()))

    def test_index_of_another_table_serves_the_join(self):
        """The query enters by one indexed column and reaches the other tables by their keys."""
        for query in (
                "select o.* from orders o join order_items i on i.order_id = o.id where i.sku = ? and o.email = ?",
                "select o.* from orders o, order_items i where i.order_id = o.id and i.sku = ? and o.email = ?",
                "select o.* from orders o join order_items i on i.order_id = o.id and i.sku = ? where o.email = ?",
                "select o.* from orders o join order_items i on i.order_id = o.id where sku = ? and o.email = ?",
                "select o.* from customers c left join orders o on o.customer_id = c.id where c.email = ? and o.email = 'X'",
                "select o.* from orders o where o.customer_id = ? and exists (select 1 from order_items i where i.order_id = o.id and i.quantity > 5)",
                "select o.* from orders o where o.customer_id = ? and exists (select 1 from order_items i where o.id = i.order_id and i.quantity > 5)",
                "select o.* from orders o where o.customer_id = ? and exists (select 1 from order_items where order_id = o.id and quantity > 5)",
                "with t as (select id from orders where code = ?) select o.* from t join orders o on o.id = t.id where o.email = ?",
                "with recursive t(id) as (select id from orders where code = ?) select o.* from orders o join t on t.id = o.id where o.email = ?",
                "select o.* from (select id from orders where code = ?) t join orders o on o.id = t.id where o.email = ?",
                "select o.* from unnest(?) as t(id) join orders o on o.id = t.id where o.email = ?",
                "select * from search_orders(?) where email = ?",
                "select o.* from orders o join customers c on c.id = o.customer_id where (c.email = ? or c.id = 3) and o.email = ?",
                "select o.* from orders o join customers c on (c.id = o.customer_id and c.email = ?) where o.email = ?",
                "select o.* from orders o where (o.code = ? or o.customer_id = 3) and o.email = ?",
                "select o.* from orders o join customers c on c.id = o.customer_id where ? = c.email and o.email = ?",
                "update order_items i set quantity = 0 from orders o join customers c on c.id = o.customer_id where o.id = i.order_id and i.sku = ? and c.tier = 'X'",
                "delete from orders o using customers c, order_items i where c.id = o.customer_id and i.order_id = o.id and c.email = ? and o.email = ?"):
            with self.subTest(query=query):
                self.assertEqual(self.joined(query, native=True), [])
        for query in ("select o from Order o where o.customer.id = :a and not exists (select 1 from OrderItem i where i.order.id = o.id and i.quantity > 5)",
                      "select o from Order o join o.items i where i.sku = :a and o.email = :b",
                      "select o from Order o join fetch o.customer c where c.email = :a and o.email = :b",
                      "select o from Order o join o.customer c where c = :a and o.email = :b",
                      "select o from Order o where o.code = :a and exists (select 1 from o.items i where i.sku = :b)",
                      "select o from #{#entityName} o join o.items i where i.sku = :a",
                      "select o from Order o where o.customer.email = :a and o.email = :b"):
            with self.subTest(query=query):
                self.assertEqual(self.joined(query), [])
                self.assertEqual(self.warnings(), [])

    def test_index_missing_in_a_join(self):
        for query, native, expected in (
                ("select o.* from orders o join order_items i on i.order_id = o.id where i.quantity > 5 and o.email = ?", True,
                 ["order_items (quantity)", "orders (email)"]),
                ("select o.* from orders o join order_items i on i.order_id = o.id where o.email = ?", True, ["orders (email)"]),
                ("select o.* from orders o where o.code = ? and exists (select 1 from order_items i where i.quantity > 5)", True, ["order_items (quantity)"]),
                # an optional table is not where the query enters
                ("select o.* from orders o left join order_items i on i.order_id = o.id where i.id is null and o.email = ?", True, ["orders (email)"]),
                ("select o.* from orders o left join order_items i on i.order_id = o.id and i.sku = 'X' where o.email = ?", True, ["orders (email)"]),
                ("select o.* from orders o left outer join customers c on c.id = o.customer_id where o.email = ? and c.email is null", True, ["orders (email)"]),
                ("select o.* from orders o left join order_items i on i.order_id = o.id and i.id = (select max(x.id) from order_items x "
                 "where x.order_id = o.id) where o.email = ?", True, ["orders (email)"]),
                # both sides of the `or` need an index
                ("select o.* from orders o where (o.code = ? or o.status = 'A') and o.email = ?", True, ["orders (email)"]),
                ("select o from Order o left join o.items i where i.id is null and o.email = :a", False, ["orders (email)"]),
                ("select o from Order o where o.customer.tier = :a and o.email = :b", False, ["customers (tier)", "orders (email)"]),
                ("select o from Order o where o.code = :a and exists (select 1 from o.items i where i.quantity > 5)", False, ["order_items (quantity)"]),
                ("select o from Order o join fetch o.items where o.email = :a", False, ["orders (email)"]),
                ("select o from Order o left join fetch o.items i where o.email = :a", False, ["orders (email)"]),
                ("select o from Order o join o.items i where i.quantity > 5", False, ["order_items (quantity)"]),
                ("select o from Order o join o.customer c where c.tier = :a", False, ["customers (tier)"])):
            with self.subTest(query=query):
                self.assertEqual(sorted(f[0] for f in self.joined(query, native)), expected)
                self.assertEqual(self.warnings(), [])

    def test_index_message_does_not_depend_on_the_order_of_the_methods(self):
        names = [self.filters(self.DDL, *queries)[0][0] for queries in (
            ("Order findByEmailAndCreatedAt(String e, Instant i);", "Order findByCreatedAtAndEmail(Instant i, String e);"),
            ("Order findByCreatedAtAndEmail(Instant i, String e);", "Order findByEmailAndCreatedAt(String e, Instant i);"))]
        self.assertEqual(names[0], names[1])

    def test_index_second_column_and_unrelated_partial_do_not_serve(self):
        for ddl in ("create index i on orders (status, email);", "create index i on orders (code) where status = 'DUE';",
                    "-- create index i on orders (email);", "create index i on orders (email); drop index i;"):
            with self.subTest(ddl=ddl):
                self.assertEqual(self.filters(self.DDL + ddl, "Order findByEmail(String e);"), [("orders (email)", "medium")])

    def test_index_migrations_apply_in_version_order(self):
        write(os.path.join(self.tmp, "src/main/resources/db/migration/V10__b.sql"), "drop index i;")
        write(os.path.join(self.tmp, "src/main/resources/db/migration/V2__b.sql"), "create index i on orders (email);")
        self.assertEqual(self.filters(self.DDL, "Order findByEmail(String e);"), [("orders (email)", "medium")])

    def test_index_few_values_is_low_and_repeated_filter_is_one_finding(self):
        self.assertEqual(self.filters(self.DDL, "List<Order> findByStatus(String s);", "long countByStatus(String s);"),
                         [("orders (status)", "low")])
        self.assertIn("1 more with the same filter", [f.message for f in self.found() if f.id == "RES-DB-03"][0])

    def test_index_only_in_the_entity(self):
        declared = ', indexes = @Index(name = "i", columnList = "email")'
        query = "Order findByEmail(String e);"
        self.assertEqual(self.filters(self.DDL, query, table=declared), [("orders (email)", "medium")])
        self.assertIn("migrations do not create it", [f.message for f in self.found() if f.id == "RES-DB-03"][0])
        self.conf("spring.jpa.hibernate.ddl-auto: update\n")
        self.assertEqual(self.filters("", query, table=declared), [])
        self.assertEqual(self.filters("", query), [("orders (email)", "medium")])

    def test_index_foreign_key(self):
        ddl = "create table item (id bigint primary key, order_id bigint references orders (id));"
        self.assertEqual(self.filters(ddl), [("item (order_id)", "low")])
        self.assertEqual(self.filters(ddl + "create index i on item (order_id);"), [])
        self.assertEqual(self.filters("create table item (order_id bigint, foreign key (order_id) references orders (id));"),
                         [("item (order_id)", "low")])
        self.conf("spring.datasource.url: jdbc:mysql://db/app\n")   # InnoDB creates the index of the foreign key
        self.assertEqual(self.filters(ddl), [])

    def test_index_in_jdbc_and_kotlin(self):
        write(os.path.join(self.tmp, "schema.sql"), self.DDL)
        self.java("D.java", '''class D { void a() { jdbc.query("""
            select * from orders
             where email = ?""", m, e); }
            void b() { jdbc.query("select * from orders " + "where customer_id = ?", m, 1); }
            void c(String extra) { jdbc.query("select * from orders where created_at = ?" + extra, m); } }''')
        self.assertEqual(self.indexes(), [("orders (email)", "medium"), ("orders (customer_id)", "medium")])
        self.java("D.java", "class D {}")
        self.java("O.kt", """@Entity @Table(name = "orders") class Order(@Id val id: Long, val email: String, val code: String)
            interface ORepository : JpaRepository<Order, Long> {
                @Query("select o from Order o where o.id = :id")
                fun findByCustomerId(id: Long): Order?
                fun findByEmail(email: String): Order?
                fun findByCode(code: String): Order? }""")
        self.assertEqual(self.indexes(), [("orders (email)", "medium")])

    def test_index_schema_that_cannot_be_read_is_a_warning(self):
        self.java("D.java", 'class D { void a() { jdbc.query("select * from ghost where a = ?", m); } }')
        findings, warnings = scan_risks.scan(self.tmp)
        self.assertEqual([f.id for f in findings], [])
        self.assertIn("ghost", warnings[0])
        write(os.path.join(self.tmp, "V1.sql"), "create table ghost (a int);")
        write(os.path.join(self.tmp, "changelog.xml"), '<databaseChangeLog><createIndex tableName="ghost"/></databaseChangeLog>')
        findings, warnings = scan_risks.scan(self.tmp)
        self.assertEqual(([f.id for f in findings], len(warnings)), ([], 1))

    def test_pattern_templates_have_no_missing_index(self):
        found, _ = scan_risks.scan(os.path.join(TEMPLATES, "patterns"))
        self.assertEqual([(f.file, f.line) for f in found if f.id == "RES-DB-03"], [])

    def test_type_of_a_variable_is_searched_once_per_file(self):
        self.java("S.java", "class S { private final ARepository a; %s }" %
                  " ".join("void m%d() { a.save(x); }" % i for i in range(50)))
        scanner = scan_risks.Scanner(self.tmp)
        with mock.patch.object(scan_risks.re, "escape", wraps=re.escape) as escape:
            scanner.scan()
        self.assertLess(sum(1 for c in escape.call_args_list if c.args == ("a",)), 5)

    def test_redis_from_code(self):
        self.java("C.java", "class C { StringRedisTemplate t; }")
        self.assertEqual(self.ids(), ["RES-CACHE-01"])
        self.conf("spring.data.redis.timeout=200ms\n", "application-prod.properties")
        self.assertEqual(self.ids(), [])

    def test_kafka_acks(self):
        self.conf("spring.kafka.producer.acks=0\n", "application.properties")
        self.assertEqual(self.ids(), ["RES-KAFKA-01"])
        self.conf("spring.kafka.producer.acks=all\n", "application.properties")
        self.assertEqual(self.ids(), [])

    def test_fail_on(self):
        self.conf("spring:\n  datasource:\n    url: jdbc:postgresql://db/app\n")
        self.assertEqual(run(scan_risks.main, [self.tmp])[0], 0)
        self.assertEqual(run(scan_risks.main, [self.tmp, "--fail-on", "low"])[0], 1)
        self.java("App.java", "@SpringBootApplication\nclass App {}")
        self.assertEqual(run(scan_risks.main, [self.tmp, "--fail-on", "high"])[0], 0)
        self.assertEqual(run(scan_risks.main, [self.tmp])[0], 1)


# =========================================================================== fakes HTTP


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128                             # 5 in Python 3.9: fewer than the calls the tests open at once

    def handle_error(self, request, client_address):  # connections cut by the client do not matter
        pass


class FakeServer:
    """Local HTTP server; subclasses implement handle(method, path, query, headers, body)."""

    def __init__(self) -> None:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _do(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    body = raw.decode("utf-8", "replace")
                u = urlparse(self.path)
                status, payload = owner.handle(self.command, u.path, parse_qs(u.query), self.headers, body)
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = do_PUT = _do

        self.server = QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                                       daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def handle(self, method, path, query, headers, body):  # pragma: no cover - overridden
        return 404, {}


class FakeToxiproxy(FakeServer):
    """Records toxics created/removed, /reset and the proxies' enabled state."""

    def __init__(self, fail_delete: bool = False) -> None:
        self.lock = threading.Lock()
        self.proxies: Dict[str, Dict[str, Any]] = {
            "shipping": {"name": "shipping", "listen": "0.0.0.0:28080", "upstream": "shipping:8080", "enabled": True,
                      "toxics": []}}
        self.created: List[Dict[str, Any]] = []
        self.removed: List[str] = []
        self.enabled_log: List[bool] = []
        self.resets = 0
        self.fail_delete = fail_delete
        super().__init__()

    def active(self, proxy: str = "shipping") -> List[Dict[str, Any]]:
        with self.lock:
            return list(self.proxies[proxy]["toxics"])

    def latency_ms(self, proxy: str = "shipping") -> float:
        return sum(float(t["attributes"].get("latency", 0)) for t in self.active(proxy) if t["type"] == "latency")

    def handle(self, method, path, query, headers, body):
        parts = [p for p in path.split("/") if p]
        with self.lock:
            if method == "GET" and parts == ["proxies"]:
                return 200, self.proxies
            if method == "POST" and parts == ["reset"]:
                self.resets += 1
                for px in self.proxies.values():
                    px["toxics"], px["enabled"] = [], True
                return 204, b""
            if len(parts) >= 2 and parts[0] == "proxies" and parts[1] in self.proxies:
                px = self.proxies[parts[1]]
                if method == "POST" and len(parts) == 2:
                    px["enabled"] = bool(body.get("enabled", True))
                    self.enabled_log.append(px["enabled"])
                    return 200, px
                if method == "POST" and parts[2:] == ["toxics"]:
                    px["toxics"].append(body)
                    self.created.append(body)
                    return 200, body
                if method == "DELETE" and len(parts) == 4 and parts[2] == "toxics":
                    if self.fail_delete:
                        return 500, {"error": "boom"}
                    before = len(px["toxics"])
                    px["toxics"] = [t for t in px["toxics"] if t["name"] != parts[3]]
                    if len(px["toxics"]) == before:
                        return 404, {"error": "toxic not found"}
                    self.removed.append(parts[3])
                    return 204, b""
        return 404, {"error": "not found"}


class FakeService(FakeServer):
    """Service under test: slow/unstable when the toxic is active; /charge counts charges."""

    def __init__(self, toxiproxy: FakeToxiproxy) -> None:
        self.tp = toxiproxy
        self.lock = threading.Lock()
        self.charges = 0
        self.keys: Dict[str, int] = {}
        self.flaky_keys: List[str] = []
        super().__init__()

    def handle(self, method, path, query, headers, body):
        if path == "/shipping":
            time.sleep(self.tp.latency_ms() / 1000.0)
            return 200, {"shipping": 10}
        if path == "/flaky" and method == "POST":
            key = headers.get("Idempotency-Key", "")
            with self.lock:
                self.flaky_keys.append(key)
                first = self.flaky_keys.count(key) == 1
            return (503, {}) if first else (201, {})
        if path == "/slow":
            time.sleep(0.03 + self.tp.latency_ms() / 1000.0)
            return 200, {}
        if path == "/unstable":
            time.sleep(0.005)
            return (500, {"error": "shipping down"}) if self.tp.active() else (200, {})
        if path == "/dies":                          # answers once, before the fault, and never again
            self.died, was = True, getattr(self, "died", False)
            return (500, {}) if was else (200, {})
        if path == "/always500":
            return 500, {}
        if path in ("/charge", "/charge-idem") and method == "POST":
            key = headers.get("Idempotency-Key")
            with self.lock:
                if path == "/charge-idem" and key:
                    if key in self.keys:
                        return 200, {"charge": self.keys[key], "repeated": True}
                    self.charges += 1
                    self.keys[key] = self.charges
                else:
                    self.charges += 1
                n = self.charges
            time.sleep(0.002)
            return 201, {"charge": n}
        if path == "/charges":
            with self.lock:
                return 200, {"order": {"p-1": {"total": self.charges}}, "items": [{"total": self.charges}]}
        return 404, {}


class FakeRecorder(FakeServer):
    """Fake of WireMock (/__admin/mappings) and of the Chaos Monkey Actuator: records everything it receives."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, str, Any]] = []
        self.mappings: Dict[str, Any] = {}
        self.journal: Any = []
        self.answer_with_new_stub = False            # as if the app called right after the stub went in
        super().__init__()

    def handle(self, method, path, query, headers, body):
        self.calls.append((method, path, body))
        if path == "/__admin/mappings" and method == "POST":
            mid = body.get("id") or str(uuid.uuid4())
            self.mappings[mid] = body
            if self.answer_with_new_stub:
                self.journal.append({"id": str(uuid.uuid4()), "stubMapping": {"id": mid}})
            return 201, dict(body, id=mid)
        if path == "/__admin/requests" and method == "GET":
            return (500, {}) if self.journal is None else (200, {"requests": self.journal})
        if path.startswith("/__admin/mappings/") and method == "DELETE":
            mid = path.rsplit("/", 1)[1]
            if self.mappings.pop(mid, None) is None:
                return 404, {}
            return 200, {}
        return 200, {"status": "ok"}


# =========================================================================== chaos.py


def opts(**kw) -> Any:
    base = dict(dry_run=False, allow_remote=False, no_load=False, skip_baseline=False)
    base.update(kw)
    return type("Opts", (), base)()


class TestValidate(unittest.TestCase):
    def test_assets(self):
        code, out, _ = run(chaos.main, ["scenario", "validate", os.path.join(ASSETS, "sample_scenario.yaml")])
        self.assertEqual(code, 0, out)
        code, out, _ = run(chaos.main, ["scenario", "validate", os.path.join(ASSETS, "flawed_scenario.yaml")])
        self.assertEqual(code, 1)
        self.assertIn("hypothesis without a number", out)
        self.assertIn("abort", out)
        self.assertIn("without invariants", out)
        self.assertIn("unknown fault type", out)
        code, _, err = run(chaos.main, ["scenario", "validate", os.path.join(ASSETS, "malformed_scenario.yaml")])
        self.assertEqual(code, 2)
        self.assertIn("invalid YAML", err)
        code, _, _ = run(chaos.main, ["scenario", "validate", "/does/not/exist.yaml"])
        self.assertEqual(code, 2)

    def test_all_template_scenarios_are_valid(self):
        folder = os.path.join(TEMPLATES, "scenarios")
        if not os.path.isdir(folder):
            self.skipTest("templates/scenarios does not exist yet")
        files = sorted(f for f in os.listdir(folder) if f.endswith((".yaml", ".yml")))
        self.assertTrue(files)
        for fn in files:
            code, out, err = run(chaos.main, ["scenario", "validate", os.path.join(folder, fn)])
            self.assertEqual(code, 0, f"{fn}: {out}{err}")

    def test_command_undo_true_is_valid(self):
        scn = {"name": "x", "maturity": "L1", "target": "http://localhost:1", "hypothesis": "error < 1%",
               "abort": {"max_error_rate": 0.5}, "assertions": {"max_error_rate": 0.01},
               "faults": [{"type": "command", "run": "echo setup", "undo": "true"}]}
        self.assertEqual(chaos.validate(scn), [])

    def test_fault_that_may_not_reach_the_app_needs_proof(self):
        base = {"name": "x", "maturity": "L2", "target": "http://localhost:1", "hypothesis": "p99 < 10 ms",
                "abort": {"max_error_rate": 0.5}, "assertions": {"max_p99_ms": 10}}
        toxic = {"type": "toxic", "proxy": "p", "toxic": "latency"}
        for f in (toxic, {"type": "proxy-down", "proxy": "p"}, {"type": "chaos-monkey", "actuator": "http://localhost:1"}):
            with self.subTest(f=f["type"]):
                scn = dict(base, faults=[f])
                self.assertTrue(any("without fault_check" in p for p in chaos.validate(scn)))
                self.assertEqual(chaos.validate(dict(scn, fault_check=[{"name": "c", "command": "echo 1", "expect": 1}])), [])
                self.assertEqual(chaos.validate(dict(scn, no_fault_check="the load goes through the proxy")), [])
                for bad in ("", " ", True):
                    self.assertTrue(any("must be the reason" in p for p in chaos.validate(dict(scn, no_fault_check=bad))))
        for f in ({"type": "docker", "action": "stop", "container": "c"}, {"type": "command", "run": "true"},
                  {"type": "wiremock", "url": "http://localhost:1", "mapping": {"request": {}}}):
            self.assertEqual(chaos.validate(dict(base, faults=[f])), [])

    def test_recovery_shapes(self):
        base = {"name": "x", "maturity": "L2", "target": "http://localhost:1", "hypothesis": "p99 < 10 ms",
                "abort": {"max_error_rate": 0.5}, "assertions": {"max_p99_ms": 10}, "steady_state": {"max_p99_ms": 5},
                "load": {"method": "GET", "path": "/a"}}
        check = {"name": "closed", "command": "echo 1", "expect": 1}

        def problems(rec, **extra):
            return "\n".join(chaos.validate(dict(base, recovery=rec, **extra)))
        self.assertEqual(problems({"within_s": 30}), "")
        self.assertEqual(problems({"within_s": 30, "checks": [check]}, load=None), "")
        self.assertIn("within_s must be", problems({}))
        self.assertIn("within_s must be", problems({"within_s": 0}))
        self.assertIn("without a limit", problems({"within_s": 1}, steady_state=None))
        self.assertIn("nothing to measure", problems({"within_s": 1}, load=None))
        self.assertIn("checks[0]", problems({"within_s": 1, "checks": [{"name": "x"}]}))
        self.assertIn("recovery must be a map", problems([1]))
        self.assertIn("load.requests", problems({"within_s": 1, "load": {"requests": 0}}))
        post = {"load": {"method": "POST", "path": "/a"}, "invariants": [check]}
        self.assertIn("define recovery.load", problems({"within_s": 1}, **post))
        self.assertEqual(problems({"within_s": 1, "load": {"method": "GET", "path": "/b"}}, **post), "")

    def test_json_format(self):
        code, out, _ = run(chaos.main, ["scenario", "validate", os.path.join(ASSETS, "flawed_scenario.yaml"),
                                        "--format", "json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["ok"])

    def test_maturity_rules(self):
        base = {"name": "x", "target": "http://localhost:1", "hypothesis": "p99 < 10 ms",
                "abort": {"max_error_rate": 0.5}, "assertions": {"max_p99_ms": 10}}
        self.assertEqual(chaos.validate(dict(base, maturity="L2")), [])
        self.assertTrue(any("blast_radius" in p for p in chaos.validate(dict(base, maturity="L3"))))
        self.assertTrue(any("invalid maturity" in p for p in chaos.validate(dict(base, maturity="L9"))))
        remote = dict(base, maturity="L2", target="https://api.example.com")
        self.assertTrue(any("outside localhost" in p for p in chaos.validate(remote)))
        self.assertEqual(chaos.validate(dict(remote, maturity="L3", blast_radius="staging, 50 req")), [])

    def test_instances_field(self):
        base = {"name": "x", "maturity": "L2", "target": "http://localhost:1", "hypothesis": "p99 < 10 ms",
                "abort": {"max_error_rate": 0.5}, "assertions": {"max_p99_ms": 10}}
        self.assertEqual(chaos.validate(dict(base, instances=2)), [])
        for bad in (0, 3, "2", True):
            with self.subTest(bad=bad):
                self.assertIn("instances must be 1 or 2", chaos.validate(dict(base, instances=bad)))

    def test_second_instance_must_be_healthy(self):
        with mock.patch.object(chaos, "run_cmd", side_effect=AssertionError("docker was called")):
            self.assertIsNone(chaos.missing_instance({}))
        with mock.patch.object(chaos, "run_cmd", return_value="healthy\n"):
            self.assertIsNone(chaos.missing_instance({"instances": 2}))
        with mock.patch.object(chaos, "run_cmd", return_value="starting\n"):
            self.assertIn("up.sh --two", chaos.missing_instance({"instances": 2}))
        with mock.patch.object(chaos, "run_cmd", side_effect=RuntimeError("No such object")):
            self.assertIn("up.sh --two", chaos.missing_instance({"instances": 2}))

    def test_fault_and_invariant_shapes(self):
        scn = {"name": "x", "maturity": "L1", "target": "http://localhost:1", "hypothesis": "error < 1%",
               "abort": {"max_error_rate": 0.5},
               "faults": [{"type": "docker", "action": "explode", "container": "c"},
                          {"type": "kafka-publish", "topic": "t", "messages": [], "via": "ssh"}],
               "invariants": [{"name": "i", "sql": "select 1", "expect": "one"}]}
        probs = "\n".join(chaos.validate(scn))
        self.assertIn("unknown docker action", probs)
        self.assertIn("via must be", probs)
        self.assertIn("without dsn", probs)
        self.assertIn("must be numeric", probs)


class TestGuard(unittest.TestCase):
    def test_local_hosts(self):
        for u in ("http://localhost:8080", "http://127.0.0.1", "http://[::1]:80", "http://0.0.0.0:1",
                  "http://host.docker.internal:8474", "http://app.localhost"):
            self.assertTrue(chaos.is_local(u), u)
        for u in ("http://10.0.0.5", "https://api.example.com", "http://localhost.example.com"):
            self.assertFalse(chaos.is_local(u), u)

    def test_guard_matrix(self):
        scn = {"maturity": "L2", "target": "http://localhost:8080",
               "faults": [{"type": "wiremock", "url": "http://wiremock.internal:8080"}],
               "invariants": [{"http": "GET http://localhost:8080/x"}]}
        self.assertTrue(any("wiremock.internal" in r for r in chaos.guard(scn, True)))
        scn3 = dict(scn, maturity="L3")
        self.assertTrue(chaos.guard(scn3, False))
        self.assertEqual(chaos.guard(scn3, True), [])
        self.assertTrue(any("--allow-remote" in r for r in chaos.guard(dict(scn3, faults=[]), False)))


    def test_addresses_outside_the_urls_of_the_scenario(self):
        base = {"maturity": "L2", "target": "http://localhost:8080"}
        db = {"name": "i", "sql": "select 1", "expect": 1}
        remote = {
            "db.prod.example.com": dict(base, invariants=[dict(db, dsn="postgresql://app:s3cret@db.prod.example.com:5432/app")]),
            "b.example.com": dict(base, effects=[dict(db, dsn="postgresql://localhost:5432,b.example.com:5432/app")]),
            "c.example.com": dict(base, invariants=[dict(db, dsn="host=c.example.com password=s3cret dbname=app")]),
            "d.example.com": dict(base, invariants=[dict(db, dsn="postgresql:///app?host=d.example.com")]),
            "service=prod": dict(base, invariants=[dict(db, dsn="service=prod")]),
            "e.example.com": dict(base, success={"name": "s", "http": "GET https://e.example.com/x", "expect": 1}),
            "f.example.com": dict(base, recovery={"checks": [{"http": "GET http://f.example.com/x"}]}),
            "g.example.com": dict(base, faults=[{"type": "command", "run": "curl -s https://g.example.com/x"}]),
            "h.example.com": dict(base, faults=[{"type": "command", "run": "true", "undo": "psql -U a -h h.example.com -c x"}]),
            "i.example.com": dict(base, faults=[{"type": "kafka-publish", "topic": "t", "broker": "localhost:9092,i.example.com:9092"}]),
            "j.example.com": dict(base, invariants=[{"command": "docker exec k kafka-topics.sh --bootstrap-server j.example.com:9092"}]),
            "10.0.0.5": dict(base, fault_check=[{"command": "redis-cli -h 10.0.0.5 ping"}]),
            "$DB": dict(base, invariants=[{"command": "psql postgresql://$DB/app -tAc 'select 1'"}]),
        }
        for host, scn in remote.items():
            with self.subTest(host=host):
                reasons = chaos.guard(scn, True)
                self.assertTrue(any(f"({host}" in r or host in r for r in reasons), reasons)
                self.assertNotIn("s3cret", "".join(reasons))
                self.assertEqual(chaos.guard(dict(scn, maturity="L3"), True), [])
        local = ["psql postgresql://app:app@localhost:5432/app -tAc 'select 1'", "psql -h localhost -U app", "psql -h /tmp x",
                 "docker exec chaos-kafka kafka-topics.sh --bootstrap-server kafka:19092 --list",
                 "docker exec app curl http://wiremock:8080/x", "kcat -b localhost:9092 -t a -C | wc -l",
                 "curl -s 'http://[::1]:8080/x'", "echo a -h b"]
        for cmd in local:
            self.assertEqual(chaos.command_hosts(cmd), [], cmd)
        with mock.patch.dict(os.environ, {"PGHOST": "k.example.com"}):
            self.assertTrue(chaos.guard(dict(base, invariants=[dict(db, dsn="dbname=app")]), False))
            self.assertEqual(chaos.guard(dict(base, invariants=[dict(db, dsn="postgresql://localhost/app")]), False), [])

    def test_commands_that_name_a_remote_host_without_a_url(self):
        h = "prod.example.com"
        for cmd in (f"psql 'host={h} dbname=a' -c 'delete from t'", f"psql -U a \"dbname=a host={h}\"", f"PGHOST={h} psql -c x",
                    f"curl {h}/x", f"curl -sfX POST -d a=b {h}:8080/x", f"curl -o out.json --max-time 5 https://localhost/x {h}/y",
                    f"wget -qO- {h}/x", f"nc -z -w 2 {h} 5432", f"ssh -p 22 user@{h} reboot", f"sh -c 'sleep 1; curl {h}/x'",
                    f"n=\"$(curl -s {h}/x)\"", f"n=`curl {h}/x`", f"true && curl {h}/x 2>/dev/null", f"docker exec app curl {h}/x",
                    f"docker compose -f a.yaml exec app psql -h {h}",
                    f"curl -s \\\n  -X POST \\\n  {h}/x", f"ssh \\\n {h} reboot", f"psql -U a \\\n -h {h}", f"echo ok && curl {h}/x", f"echo a\ncurl {h}/x",
                    f"echo \"n: $(curl -s {h}/x)\"", f"echo \"`curl {h}/x`\"", f"bash -lc \"echo a; curl {h}/x\"", f"eval \"curl {h}/x\"",
                    f"ssh localhost 'curl {h}/x'", f"timeout 5 curl {h}/x", f"cat a | xargs curl {h}/x", f"docker exec test curl {h}/x",
                    f"curl -x {h}:3128 localhost/x", f"curl --proxy {h}:3128 localhost/x", f"curl --url {h} -o a.json", f"curl -x{h}:3128 localhost",
                    f"curl --socks5 {h} localhost/x", f"command curl {h}/x", f"nc -w 2 {h} 5432", f"PGHOST=${{DB:-{h}}} psql", f"PGHOST=$DB,{h} psql"):
            self.assertEqual(chaos.command_hosts(cmd), [h], cmd)
        for cmd in ("curl -s localhost:8080/x", "curl -s -o out.json -w '%{http_code}' localhost:8080/a.b", "curl -sf localhost/x 2>/dev/null > out.txt",
                    "curl -H 'Host: a.example.com' 127.0.0.1:80/x", "curl \"$BASE/x\"", "nc -z localhost 5432", "apk add curl jq",
                    "docker compose -f resilience/docker-compose.yaml exec -T kafka kafka-topics --bootstrap-server kafka:9092 --list",
                    "docker-compose exec app curl wiremock:8080/x", "docker compose --project-directory r exec redis redis-cli -h redis ping",
                    "psql -h localhost -c \"select 1 from t where host='a.example.com'\"", "curl -s localhost:1/x | grep -c a.b", "echo 'it",
                    "curl -sf localhost:8080/x || echo \"curl failed: app not ready\"", "psql -h localhost -c \"insert into log values ('ssh tunnel down')\"",
                    "curl -s --dump-header h.txt localhost:8080/x", "curl --trace-ascii dump.txt localhost/x", "curl localhost/x --stderr err.txt",
                    "curl --noproxy a.example.com localhost/x", "nc -l 9999", "nc -lk 8099 > out.txt", "ncat --listen 9999", "command -v nc curl >/dev/null",
                    "for t in nc psql; do command -v $t; done", "which nc ssh", "sudo apt-get install -y curl jq", "echo run curl first",
                    "PGHOST=$DB psql -c x", "PGHOST=${PGHOST:-localhost} psql", "PGHOST=\"$H\" psql", "psql \"host=$DB dbname=a\"",
                    "curl -s https://localhost/a \\\n -o a.json", "echo $((1+2))"):
            self.assertEqual(chaos.command_hosts(cmd), [], cmd)
        self.assertEqual(chaos.command_hosts("curl prod-db"), ["prod-db"])

    def test_remote_hosts_in_less_common_places_of_a_command(self):
        h = "prod.example.com"
        for cmd in (
                f"parallel \"curl {h}/{{}}\" ::: 1 2", f"python3 -c \"import os; os.system('curl {h}/x')\"",       # quoted commands
                f"psql -h localhost -c \"copy t from program 'curl {h}/x'\"", f"CMD=\"curl {h}/x\"; $CMD", f"echo 'curl {h}/x' | sh",
                f"docker compose run --rm --entrypoint \"curl {h}/x\" app", f"docker compose run --entrypoint=\"curl {h}/x\" app",
                f"# the app's warm-up\necho start\ncurl -s {h}/x", f"cat <<EOF\nit's\nEOF\ncurl {h}/x", f"echo it's; curl {h}/x",   # apostrophes
                f"bash <<EOF\necho it's\ncurl {h}/x\nEOF", f"cat <<-'EOF' | sh\n\tcurl {h}/x\n\tEOF", f"bash <<< 'curl {h}/x'",
                f"docker run --rm -v /a:/cat alpine curl {h}", f"docker exec man curl {h}/x", f"find . -name cat -exec curl {h}/x \\;",  # names of tools
                f"sudo -u man curl {h}/x", f"find . -exec ssh {h} ls \\;",
                f"PGHOST=${{A:-${{B:-{h}}}}} psql", f"docker exec -e PGHOST={h} app psql", f"sh -c 'PGHOST={h} psql'", f"psql -d 'dbname=a host = {h}'",         # variables
                f"psql --dbname='host={h}'", f"curl ${{H:-{h}}}/x", f"curl \"${{H:-{h}}}/x\"", f"curl $'{h}'",
                f"echo \"$(curl -d ')' {h}/x)\"", f"echo \"$(curl -d '{{\"a\": \"(\"}}' {h}/x)\"",                                # parentheses
                f"curl --connect-to ::{h}:443 https://localhost/x", f"curl --connect-to a:1:{h}:2 localhost",                        # options
                f"cat <(curl {h}/x)", f"tee >(ssh {h} cat)", f"ssh localhost curl {h}/x", f"timeout 5 ssh {h} ls",
                f"if ! curl -sf {h}/x; then exit 1; fi", f"case $x in a) curl {h}/x;; esac", f"docker logs app 2>&1 | nc {h} 80"):
            self.assertEqual(chaos.command_hosts(cmd), [h], cmd)
        self.assertEqual(chaos.command_hosts("curl --resolve a.localhost:80:203.0.113.5 http://a.localhost/x"), ["203.0.113.5"])
        self.assertEqual(chaos.command_hosts(f"PGHOST=$A.{h} psql"), [f"$A.{h}"])
        for cmd in ("curl prod-db", "timeout 5 curl prod-db/x", "sh -c 'curl prod-db'", "xargs -n1 nc prod-db 80", "ssh prod-db ls", "echo \"$(curl prod-db)\""):
            self.assertEqual(chaos.command_hosts(cmd), ["prod-db"], cmd)

    def test_local_commands_that_only_look_remote(self):
        for cmd in ("# waits with curl until ready\ncurl -s localhost:8080/x", "curl localhost/x  # then curl again.now a.b/c",
                    "if [ -x /usr/bin/curl ]; then curl localhost/x; fi", "docker stop curl app", "docker compose up -d nc ssh", "seq 3 | xargs -I{} curl {}",
                    "bash run.sh \"curl is slow\"", "sh -c 'echo x' 'ssh tunnel up'", "trap 'echo ssh failed' EXIT", "touch curl out.txt", "grep curl access.log",
                    "psql \"host=localhost dbname=a\"", "psql -h localhost -c \"update t set host='a.example.com' where id=1\"", "PGHOST=$DB:5432 psql", "sh -c 'PGHOST=localhost psql'",
                    "PGHOST=$(cat host) psql", "curl --connect-to ::localhost:443 https://localhost/x", "curl --resolve a.localhost:80:127.0.0.1 http://a.localhost/x",
                    "curl --help; curl localhost/x", "curl -s localhost/x -d '{\"text\": \"curl failed, see a.log\"}'", "cat <(curl localhost/x)", "echo $((1+2)) ${A:-b}",
                    "docker exec app sh -c \"nc -l 80\"", "curl ${H:-localhost}/x", "curl -s \"localhost:8080/orders/{key}\"", "", "$(", "\"", "${", "<<", "cat <<EOF"):
            self.assertEqual(chaos.command_hosts(cmd), [], cmd)

    def test_reading_a_command_is_fast_with_any_text(self):
        began = time.monotonic()
        for piece in ("$(", "\"$(", "${A:-", "`", "'", "\"", "<(", "a=b ", "'a b' ", "\"$(a \"", "<<E\n", "(", "\\", "curl \"", "sh -c '"):
            chaos.command_hosts("psql " + piece * 1500)
        self.assertLess(time.monotonic() - began, 20)

    def test_templates_name_no_remote_host(self):
        folder = os.path.join(os.path.dirname(SCRIPTS), "templates", "scenarios")
        for name in sorted(n for n in os.listdir(folder) if n.endswith(".yaml")):
            self.assertEqual(chaos.guard(chaos.load_scenario(os.path.join(folder, name)), False), [], name)

    def test_host_that_is_only_text_in_a_command(self):
        scn = {"maturity": "L2", "target": "http://localhost:8080", "command_hosts_ok": ["partner.example.com"],
               "faults": [{"type": "command", "run": "curl http://localhost:1 -d 'https://partner.example.com/cb'"}]}
        self.assertEqual(chaos.guard(scn, False), [])
        self.assertTrue(chaos.guard(dict(scn, target="http://partner.example.com"), False))    # commands only


class TestPureCommands(unittest.TestCase):
    def test_docker_commands(self):
        dc = chaos.docker_commands
        self.assertEqual(dc({"action": "stop", "container": "w"}), ([["docker", "stop", "w"]], [["docker", "start", "w"]]))
        self.assertEqual(dc({"action": "kill", "container": "w"})[0], [["docker", "kill", "--signal", "KILL", "w"]])
        self.assertEqual(dc({"action": "kill", "container": "w", "signal": "TERM"})[0][0][3], "TERM")
        self.assertEqual(dc({"action": "pause", "container": "w"})[1], [["docker", "unpause", "w"]])
        self.assertEqual(dc({"action": "restart", "container": "w"}), ([["docker", "restart", "w"]], []))
        self.assertEqual(dc({"action": "signal", "container": "w"})[0], [["docker", "kill", "--signal", "TERM", "w"]])
        do, undo = dc({"action": "limit", "container": "w", "memory": "256m", "cpus": "0.5",
                       "restore_memory": "1g", "restore_cpus": "2"})
        self.assertEqual(do, [["docker", "update", "--memory", "256m", "--memory-swap", "256m", "--cpus", "0.5", "w"]])
        self.assertEqual(undo, [["docker", "update", "--memory", "1g", "--memory-swap", "1g", "--cpus", "2", "w"]])
        self.assertEqual(dc({"action": "limit", "container": "w", "cpus": "1"})[1], [])
        self.assertEqual(dc({"action": "stop", "container": "w", "undo": False})[1], [])

    def test_kafka_command(self):
        f = {"topic": "payments", "broker": "localhost:9092", "via": "kcat", "repeat": 2,
             "messages": [{"key": "c-1", "value": '{"eventId":"e-1"}'}, {"key": "c-2", "value": {"eventId": "e-2"}}]}
        cmd, stdin = chaos.kafka_command(f)
        self.assertEqual(cmd, ["kcat", "-P", "-b", "localhost:9092", "-t", "payments", "-K", ":"])
        self.assertEqual(stdin.splitlines(), ['c-1:{"eventId":"e-1"}', 'c-2:{"eventId": "e-2"}'] * 2)
        cmd, stdin = chaos.kafka_command(dict(f, via="docker:kafka", order="reverse", repeat=1))
        self.assertEqual(cmd[:4], ["docker", "exec", "-i", "kafka"])
        self.assertIn("kafka-console-producer", cmd)
        self.assertIn("parse.key=true", cmd)
        self.assertTrue(stdin.startswith("c-2:"))
        cmd, _ = chaos.kafka_command(dict(f, via="docker:kafka",
                                          producer_cmd="/opt/kafka/bin/kafka-console-producer.sh"))
        self.assertEqual(cmd[4], "/opt/kafka/bin/kafka-console-producer.sh")
        cmd, stdin = chaos.kafka_command({"topic": "t", "messages": [{"value": "x"}]})
        self.assertNotIn("-K", cmd)
        self.assertEqual(stdin, "x\n")

    def test_percentile_and_json_path(self):
        vals = [float(i) for i in range(1, 101)]
        self.assertEqual(chaos.percentile(vals, 50), 50)
        self.assertEqual(chaos.percentile(vals, 99), 99)
        self.assertEqual(chaos.percentile([], 99), 0)
        self.assertEqual(chaos.json_path({"a": {"b": [{"c": 3}]}}, "a.b.0.c"), 3)


class ChaosRunBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state")
        env = mock.patch.dict(os.environ, {"CHAOS_STATE_DIR": self.state})
        env.start()
        self.addCleanup(env.stop)
        self.tp = FakeToxiproxy()
        self.svc = FakeService(self.tp)
        self.wm = FakeRecorder()

    def tearDown(self):
        for s in (self.tp, self.svc, self.wm):
            s.stop()
        shutil.rmtree(self.tmp)

    def scenario(self, body: str, name: str = "scenario.yaml", proof: bool = False) -> str:
        """proof=False: tests of something else, whose faults do not have to be proven."""
        if not proof:
            body = 'no_fault_check: "not the point of this test"\n' + body
        text = (f"name: test\nmaturity: L2\ntarget: {self.svc.url}\ntoxiproxy: {self.tp.url}\n"
                + body.replace("{SVC}", self.svc.url).replace("{WM}", self.wm.url))
        path = os.path.join(self.tmp, name)
        write(path, text)
        return path

    def run_scn(self, path: str, *extra: str) -> Tuple[int, str]:
        code, out, err = run(chaos.main, ["scenario", "run", path, *extra])
        return code, out + err


LATENCY_FAULT = """faults:
  - type: toxic
    proxy: shipping
    toxic: latency
    attributes: {latency: 150}
"""


class TestChaosRun(ChaosRunBase):
    def test_no_go_without_the_second_instance(self):
        path = self.scenario("""hypothesis: "error < 1%"
instances: 2
abort: {max_error_rate: 0.5}
invariants:
  - {name: i, command: "echo 1", expect: 1}
""")
        with mock.patch.object(chaos, "missing_instance", return_value="needs two instances"):
            code, out = self.run_scn(path)
            self.assertEqual(code, 2, out)
            self.assertIn("needs two instances", out)
            self.assertEqual(self.run_scn(path, "--dry-run")[0], 0)

    def test_confirmed(self):
        path = self.scenario('hypothesis: "With shipping at +150 ms, GET /shipping responds p99 < 2000 ms"\n'
                             "steady_state: {max_error_rate: 0.01, max_p99_ms: 120}\n"
                             "abort: {max_error_rate: 0.5, max_p99_ms: 10000, min_requests: 5}\n"
                             + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 20, concurrency: 10}\n"
                             "assertions: {max_error_rate: 0.01, max_p99_ms: 2000}\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 0, out)
        rep = json.loads(out)
        self.assertEqual(rep["verdict"], "confirmed")
        self.assertLess(rep["baseline"]["p99_ms"], 120)
        self.assertGreaterEqual(rep["with_fault"]["p50_ms"], 140)
        self.assertEqual(rep["with_fault"]["status_counts"], {"200": 20})
        self.assertEqual(len(self.tp.created), 1)
        self.assertEqual(self.tp.removed, ["chaos-test-0"])
        self.assertEqual(self.tp.active(), [])
        self.assertTrue(rep["faults"][0]["undo_ok"])

    def test_refuted_by_assertion(self):
        path = self.scenario('hypothesis: "p99 < 50 ms even with slow shipping"\n'
                             "abort: {max_error_rate: 0.5, max_p99_ms: 10000}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 10, concurrency: 10}\n"
                             "assertions: {max_p99_ms: 50}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 1, out)
        self.assertIn("HYPOTHESIS REFUTED", out)
        self.assertIn("assertion violated: p99", out)
        self.assertEqual(self.tp.active(), [])

    def test_abort_stops_sending(self):
        path = self.scenario('hypothesis: "error < 1% with shipping down"\n'
                             "abort: {max_error_rate: 0.5, min_requests: 5}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /unstable, requests: 300, concurrency: 4}\n"
                             "assertions: {max_error_rate: 0.01}\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 1, out)
        rep = json.loads(out)
        self.assertTrue(rep["with_fault"]["aborted"])
        self.assertLess(rep["with_fault"]["requests"], 300)
        self.assertTrue(any(r.startswith("aborted") for r in rep["reasons"]))
        self.assertEqual(self.tp.active(), [])

    def test_baseline_no_go(self):
        path = self.scenario('hypothesis: "error < 1%"\nsteady_state: {max_error_rate: 0.01}\n'
                             "abort: {max_error_rate: 0.9}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /always500, requests: 5, concurrency: 5}\n"
                             "assertions: {max_error_rate: 0.01}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("NO-GO", out)
        self.assertIn("baseline outside the steady state", out)
        self.assertEqual(self.tp.created, [])
        code, out = self.run_scn(path, "--skip-baseline")
        self.assertEqual(code, 1, out)            # no baseline: injects and the assertion fails

    def test_remote_guard(self):
        path = os.path.join(self.tmp, "remote.yaml")
        write(path, 'name: remote\nmaturity: L2\ntarget: https://api.example.com\nhypothesis: "p99 < 1 ms"\n'
                    "abort: {max_error_rate: 0.5}\nassertions: {max_p99_ms: 1}\n"
                    "load: {method: GET, path: /, requests: 1, concurrency: 1}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("outside localhost", out)
        write(path, 'name: remote\nmaturity: L3\nblast_radius: "staging, 1 req"\ntarget: https://api.example.com\n'
                    'hypothesis: "p99 < 1 ms"\nabort: {max_error_rate: 0.5}\nassertions: {max_p99_ms: 1}\n')
        code, out = self.run_scn(path)                   # L3 without --allow-remote
        self.assertEqual(code, 2, out)
        self.assertIn("--allow-remote", out)
        code, out = self.run_scn(path, "--allow-remote", "--dry-run")
        self.assertEqual(code, 0, out)

    def test_http_invariant_duplicate_charges(self):
        body = ('hypothesis: "20 identical POSTs with the same Idempotency-Key produce 1 charge"\n'
                "abort: {max_error_rate: 0.5}\nfaults: []\n"
                "load:\n  method: POST\n  path: {PATH}\n  body: {orderId: p-1, amount: 100}\n"
                "  requests: 20\n  concurrency: 10\n  idempotency_key: same\n"
                "assertions: {max_error_rate: 0.0, expect_status: [200, 201]}\n"
                "invariants:\n  - name: one charge per order\n    http: GET {SVC}/charges\n"
                "    json_path: order.p-1.total\n    expect: 1\n")
        code, out = self.run_scn(self.scenario(body.replace("{PATH}", "/charge")), "--format", "markdown")
        self.assertEqual(code, 1, out)
        self.assertIn("invariant violated", out)
        self.assertIn("**VIOLATED**", out)
        self.svc.charges = 0
        code, out = self.run_scn(self.scenario(body.replace("{PATH}", "/charge-idem")), "--format", "markdown")
        self.assertEqual(code, 0, out)
        self.assertIn("| one charge per order | 1 | = 1 | ok |", out)

    def test_unique_keys_with_client_retries(self):
        path = self.scenario('hypothesis: "10 POSTs with distinct keys = 10 charges"\n'
                             "abort: {max_error_rate: 0.5}\n"
                             "load: {method: POST, path: /charge-idem, body: '{\"orderId\": \"p\"}', requests: 10,"
                             " concurrency: 5, idempotency_key: unique, retries: 2}\n"
                             "invariants:\n  - name: ten charges\n    http: GET {SVC}/charges\n"
                             "    json_path: items.0.total\n    expect_min: 10\n    expect_max: 10\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 0, out)

    def test_command_invariant_and_wiremock(self):
        py = shlex.quote(sys.executable)
        path = self.scenario('hypothesis: "with quotes at 503 the order stays at 1 charge"\n'
                             "abort: {max_error_rate: 0.5}\nhold_s: 0\n"
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping: {request: {method: POST, urlPath: /quotes}, response: {status: 503}}\n"
                             "invariants:\n  - name: command\n"
                             f"    command: \"{py} -c 'print(1)'\"\n    expect: 1\n"
                             "  - name: false command\n"
                             f"    command: \"{py} -c 'print(7)'\"\n    expect_max: 5\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 1, out)
        rep = json.loads(out)
        self.assertEqual([(i["value"], i["ok"]) for i in rep["invariants"]], [(1, True), (7, False)])
        methods = [(m, p.split("/")[-1] if m == "DELETE" else p) for m, p, _ in self.wm.calls]
        self.assertEqual(methods[0], ("POST", "/__admin/mappings"))
        self.assertEqual(methods[1][0], "DELETE")
        self.assertEqual(self.wm.mappings, {})

    def test_hold_after_load_and_invariant_timeout(self):
        py = shlex.quote(sys.executable)
        path = self.scenario('hypothesis: "fault stays active 0.6 s after the load"\nabort: {max_error_rate: 0.9}\n'
                             "hold_after_load_s: 0.6\n"
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping: {request: {method: POST, urlPath: /x}, response: {status: 503}}\n"
                             "load: {method: POST, path: /charges, body: {a: 1}, requests: 1, concurrency: 1}\n"
                             "invariants:\n  - name: takes too long\n"
                             f"    command: \"{py} -c 'import time; time.sleep(5); print(1)'\"\n"
                             "    timeout_s: 0.5\n    expect: 1\n")
        start = time.perf_counter()
        code, out = self.run_scn(path, "--format", "json", "--skip-baseline")
        self.assertEqual(code, 1, out)
        self.assertGreaterEqual(time.perf_counter() - start, 1.1)      # 0.6 s holding + 0.5 s of timeout
        self.assertIn("TimeoutExpired", json.loads(out)["invariants"][0]["error"])
        self.assertEqual(self.wm.mappings, {})
        bad = {"name": "x", "maturity": "L1", "target": "http://localhost:1", "hypothesis": "error < 1%",
               "abort": {"max_error_rate": 0.5}, "hold_after_load_s": "a lot",
               "invariants": [{"name": "i", "command": "x", "expect": 1, "timeout_s": "x"}]}
        probs = "\n".join(chaos.validate(bad))
        self.assertIn("hold_after_load_s must be numeric", probs)
        self.assertIn("timeout_s must be numeric", probs)

    def test_mapping_file_relative_to_scenario(self):
        write(os.path.join(self.tmp, "wiremock", "m.json"),
              json.dumps({"request": {"method": "GET", "url": "/x"}, "response": {"status": 500}}))
        path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: wiremock\n    url: {WM}\n    mapping_file: wiremock/m.json\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.wm.calls[0][2]["response"]["status"], 500)

    def test_unique_key_is_reused_on_client_retry(self):
        path = self.scenario('hypothesis: "5 POSTs with retry = 5 charges"\nabort: {max_error_rate: 0.9}\n'
                             "load: {method: POST, path: /flaky, body: {a: 1}, requests: 5, concurrency: 5,"
                             " idempotency_key: unique, retries: 1}\n"
                             "assertions: {max_error_rate: 0.0}\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 0, out)
        rep = json.loads(out)
        self.assertEqual(rep["with_fault"]["attempts"], 10)
        keys = self.svc.flaky_keys
        self.assertEqual(len(set(keys)), 5)                       # one key per logical request
        self.assertTrue(all(keys.count(k) == 2 for k in keys))    # resent unchanged on retry

    def test_wiremock_multi_mapping_file_with_ids(self):
        write(os.path.join(self.tmp, "wiremock", "mappings", "two.json"), json.dumps({"mappings": [
            {"id": "aaaaaaaa-0000-0000-0000-000000000001", "request": {"method": "POST", "urlPath": "/c"},
             "response": {"status": 503}},
            {"request": {"method": "POST", "urlPath": "/c"}, "response": {"status": 200}}]}))
        path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping_file: wiremock/mappings/two.json\n"
                             "  - type: command\n    run: \"true\"\n    undo: \"true\"\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 0, out)
        posts = [b for m, p, b in self.wm.calls if m == "POST" and p == "/__admin/mappings"]
        deletes = [p.rsplit("/", 1)[1] for m, p, _ in self.wm.calls if m == "DELETE"]
        self.assertEqual(len(posts), 2)
        self.assertEqual(len(deletes), 2)
        self.assertIn("aaaaaaaa-0000-0000-0000-000000000001", deletes)
        self.assertEqual(self.wm.mappings, {})
        self.assertEqual(self.wm.calls[-1][:2], ("POST", "/__admin/scenarios/reset"))

    def test_toxic_removed_when_load_raises(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 5, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        with mock.patch.object(chaos, "run_load", side_effect=RuntimeError("generator blew up")):
            code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("generator blew up", out)
        self.assertEqual(len(self.tp.created), 1)
        self.assertEqual(self.tp.removed, ["chaos-test-0"])
        self.assertEqual(self.tp.active(), [])

    def test_toxic_removed_on_keyboard_interrupt(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 5, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        with mock.patch.object(chaos, "run_load", side_effect=KeyboardInterrupt()):
            code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("Ctrl+C", out)
        self.assertEqual(self.tp.active(), [])

    def test_undo_in_reverse_order_and_injection_failure(self):
        path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: toxic\n    proxy: shipping\n    toxic: latency\n"
                             "    attributes: {latency: 1}\n  - type: proxy-down\n    proxy: shipping\n"
                             "  - type: toxic\n    proxy: nonexistent\n    toxic: latency\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 2, out)               # the 3rd toxic fails to inject → error, but undoes the other two
        self.assertEqual(self.tp.enabled_log, [False, True])
        self.assertEqual(self.tp.removed, ["chaos-test-0"])
        self.assertTrue(self.tp.proxies["shipping"]["enabled"])

    def test_undo_failure_is_reported(self):
        self.tp.fail_delete = True
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 3, concurrency: 3}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        code, out = self.run_scn(path, "--format", "markdown")
        self.assertEqual(code, 2, out)
        self.assertIn("FAILED TO UNDO", out)
        self.assertIn("**NO**", out)

    def test_during_fault_with_delay(self):
        path = self.scenario('hypothesis: "p99 < 5000 ms"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: toxic\n    proxy: shipping\n    toxic: latency\n"
                             "    attributes: {latency: 100}\n    when: during\n    delay_s: 0.05\n"
                             "load: {method: GET, path: /slow, requests: 12, concurrency: 2}\n"
                             "assertions: {max_p99_ms: 5000}\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 0, out)
        rep = json.loads(out)
        self.assertEqual(len(self.tp.created), 1)
        self.assertEqual(self.tp.active(), [])
        self.assertGreater(rep["with_fault"]["max_ms"], 90)

    def test_chaos_monkey_enable_and_disable(self):
        path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: chaos-monkey\n    actuator: {WM}/actuator/chaosmonkey\n"
                             "    assaults: {level: 3, latencyActive: true}\n    watchers: {service: true}\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 0, out)
        self.assertEqual([p.rsplit("/", 1)[1] for _, p, _ in self.wm.calls],
                         ["enable", "assaults", "watchers", "disable"])
        self.assertEqual(self.wm.calls[1][2], {"level": 3, "latencyActive": True})

    def test_docker_and_kafka_use_runner(self):
        path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: docker\n    action: stop\n    container: worker\n"
                             "  - type: kafka-publish\n    broker: localhost:9092\n    topic: t\n"
                             "    messages:\n      - {key: k, value: v}\n    repeat: 2\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        calls = []
        real = chaos.run_cmd

        def fake(cmd, stdin=None, timeout=120.0, shell=False):
            if shell:
                return real(cmd, stdin, timeout, shell)
            calls.append((cmd, stdin))
            return ""
        with mock.patch.object(chaos, "run_cmd", side_effect=fake):
            code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [(["docker", "stop", "worker"], None),
                                 (["kcat", "-P", "-b", "localhost:9092", "-t", "t", "-K", ":"], "k:v\nk:v\n"),
                                 (["docker", "start", "worker"], None)])

    def test_dry_run_touches_nothing(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nsteady_state: {max_p99_ms: 100}\n'
                             "abort: {max_error_rate: 0.5}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 5, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        code, out = self.run_scn(path, "--dry-run", "--format", "markdown")
        self.assertEqual(code, 0, out)
        self.assertIn("## Plan", out)
        self.assertIn("/proxies/shipping/toxics", out)
        self.assertIn("undo fault 1", out)
        self.assertEqual(self.tp.created, [])

    def test_markdown_report_and_output_file(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nsteady_state: {max_p99_ms: 120}\n'
                             "abort: {max_error_rate: 0.5}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 5, concurrency: 5}\n"
                             "assertions: {max_p99_ms: 2000, max_error_rate: 0.01}\n")
        out_file = os.path.join(self.tmp, "report.md")
        code, out = self.run_scn(path, "--format", "markdown", "--output", out_file)
        self.assertEqual(code, 0, out)
        md = read(out_file)
        for s in ("| Metric | Before (baseline) | After (with fault) | Limit (assertion) |", "## Injected faults",
                  "## Verdict", "HYPOTHESIS CONFIRMED", "| p99 |"):
            self.assertIn(s, md)

    def test_invalid_scenario_run_is_exit_2(self):
        code, _ = self.run_scn(os.path.join(ASSETS, "flawed_scenario.yaml"))
        self.assertEqual(code, 2)
        code, _ = self.run_scn(os.path.join(ASSETS, "malformed_scenario.yaml"))
        self.assertEqual(code, 2)


class TestProofOfFault(ChaosRunBase):
    STUB = "aaaaaaaa-0000-0000-0000-000000000001"

    def wiremock(self) -> Tuple[int, Dict[str, Any]]:
        path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping: {id: " + self.STUB + ", request: {method: POST}, response: {status: 503}}\n"
                             "load: {method: GET, path: /shipping, requests: 2, concurrency: 1}\n"
                             "assertions: {max_error_rate: 0.01}\n", proof=True)
        code, out = self.run_scn(path, "--format", "json")
        return code, json.loads(out)

    def test_stub_nobody_called_is_inconclusive(self):
        self.wm.journal = [{"id": "1", "stubMapping": {"id": self.STUB}}, {"id": "2", "stubMapping": {"id": "other"}}, {"id": "3"}]   # from an earlier run
        code, rep = self.wiremock()
        self.assertEqual((code, rep["verdict"]), (2, "inconclusive"))
        self.assertEqual(rep["fault_checks"][0]["value"], 0)

    def test_journal_cleared_between_the_readings_does_not_hide_the_calls(self):
        fault, step = {"url": self.wm.url}, chaos.Step("d", [{"http": ["DELETE", f"{self.wm.url}/__admin/mappings/{self.STUB}"]}])
        self.wm.journal = [{"id": f"old{i}", "stubMapping": {"id": self.STUB}} for i in range(3)]
        before = chaos.call_ids(chaos.wiremock_journal(self.wm.url))
        self.assertEqual(chaos.check_stub_hits(fault, step, before, 0)["value"], 0)
        self.wm.journal = [{"id": f"new{i}", "stubMapping": {"id": self.STUB}} for i in range(3)]       # cleared, and as many again
        self.assertEqual(chaos.check_stub_hits(fault, step, before, 0)["value"], 3)

    def test_stub_that_answered_is_proven(self):
        self.wm.answer_with_new_stub = True
        code, rep = self.wiremock()
        self.assertEqual((code, rep["verdict"]), (0, "confirmed"))
        self.assertEqual(rep["fault_checks"][0]["value"], 1)

    def symptom(self, values: List[int], extra: str = "") -> Tuple[int, Dict[str, Any]]:
        """values: what the check gives before the fault and with it on."""
        out = os.path.join(self.tmp, "values")
        write(out, "".join(f"{v}\n" for v in values))
        cmd = f"head -n 1 {shlex.quote(out)}; tail -n +2 {shlex.quote(out)} > {shlex.quote(out)}.x; mv {shlex.quote(out)}.x {shlex.quote(out)}"
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 2, concurrency: 2}\n"
                             f"fault_check:\n  - name: symptom\n    command: {json.dumps(cmd)}\n    expect_min: 3\n{extra}"
                             "assertions: {max_p99_ms: 2000}\n", proof=True)
        code, text = self.run_scn(path, "--format", "json")
        return code, json.loads(text)

    def test_symptom_of_an_earlier_run_is_not_proof(self):
        self.assertEqual(self.symptom([0, 5])[0], 0)
        code, rep = self.symptom([4, 5])
        self.assertEqual((code, rep["verdict"]), (2, "inconclusive"))
        self.assertIn("already 4 before the fault", rep["reasons"][0])

    def test_counter_only_counts_what_it_grew(self):
        since = "    since_fault: true\n"
        self.assertEqual(self.symptom([4, 5], since)[0], 2)
        self.assertEqual(self.symptom([4, 7], since)[0], 0)
        self.assertEqual(self.symptom([9, 3], since)[0], 0)                          # restarted
        self.assertEqual(self.symptom([5], "    holds_before: true\n")[0], 0)       # not read before

    def test_timer_averages_only_the_calls_since_the_fault(self):
        check = {"name": "slow", "timer": "http://localhost:1/t", "expect_min": 0.5}

        def value(before, now):
            with mock.patch.object(chaos, "read_timer", side_effect=[before, now]):
                res = chaos.check_symptom(check, chaos.read_symptom(check))
            return res["value"], res["ok"]
        self.assertEqual(value((100, 90.0), (110, 96.0)), (0.6, True))
        self.assertEqual(value((100, 90.0), (300, 106.0)), (0.08, False))            # slow before, fast during: not the fault
        self.assertEqual(value((100, 90.0), (100, 90.0)), (0, False))                # nobody called
        self.assertEqual(value((100, 90.0), (2, 1.2)), (0.6, True))                  # restarted
        with mock.patch.object(chaos, "read_timer", side_effect=OSError("down")):
            self.assertIn("down", chaos.check_symptom(check, chaos.read_symptom(check))["error"])
        reply = json.dumps({"measurements": [{"statistic": "COUNT", "value": 2}, {"statistic": "TOTAL_TIME", "value": 3},
                                             {"statistic": "MAX", "value": 9}]}).encode()
        with mock.patch.object(chaos, "http_call", side_effect=[(200, reply), (404, b"")]):
            self.assertEqual([chaos.read_timer("x"), chaos.read_timer("x")], [(2.0, 3.0), (0.0, 0.0)])
        self.assertIn("timer only makes sense in fault_check", chaos._validate_invariant(check))
        self.assertTrue(chaos.guard({"maturity": "L2", "target": "http://localhost:1",
                                     "fault_check": [dict(check, timer="http://a.example.com/t")]}, False))

    def test_journal_that_cannot_be_read_proves_nothing(self):
        self.wm.journal = None
        code, rep = self.wiremock()
        self.assertEqual((code, rep["verdict"]), (2, "inconclusive"))

    def test_reading_that_failed_before_the_fault_proves_nothing(self):
        def result(error, **extra):
            check = dict({"name": "c", "expect_min": 1}, **extra)
            readings = [{"value": None, "ok": False, "error": error}, {"value": 500, "ok": True, "error": ""}]
            with mock.patch.object(chaos, "check_invariant", side_effect=readings):
                return chaos.check_symptom(check, chaos.read_symptom(check))
        http = {"http": "GET http://localhost:1/m"}
        with mock.patch.object(chaos, "http_call", return_value=(404, b"")):         # the real text, of a metric that does not exist
            missing = chaos.check_invariant(dict(http, name="c", expect_min=1))["error"]
        for extra in ({}, {"since_fault": True}):
            self.assertFalse(result("TimeoutError: timed out", **http, **extra)["ok"])
            self.assertIn("could not be read before", result("RuntimeError: x → HTTP 500", **http, **extra)["error"])
            self.assertFalse(result("RuntimeError: command failed (1): x", command="x", **extra)["ok"])
            self.assertTrue(result(missing, **http, **extra)["ok"])

    def test_stub_is_proven_even_with_a_fault_check_of_another_fault(self):
        def go(extra=""):
            path = self.scenario('hypothesis: "error < 1%"\nabort: {max_error_rate: 0.5}\n'
                                 "faults:\n  - type: wiremock\n    url: {WM}\n    mapping: {request: {method: POST}, response: {status: 503}}\n" + extra +
                                 "fault_check: [{name: other, command: echo 1, expect: 1, holds_before: true}]\n"
                                 "load: {method: GET, path: /shipping, requests: 2, concurrency: 1}\nassertions: {max_error_rate: 0.01}\n", proof=True)
            code, out = self.run_scn(path, "--format", "json")
            return code, json.loads(out)
        self.assertEqual(go()[0], 2)
        code, rep = go('    no_fault_check: "the circuit may be open"\n')
        self.assertEqual(code, 0, rep["reasons"])
        self.assertIn("fault 1 not proven, on purpose: the circuit may be open", rep["reasons"])
        self.wm.answer_with_new_stub = True
        self.assertEqual(go()[0], 0)

    def test_reason_goes_to_the_report(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 2, concurrency: 2}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 0, out)
        self.assertIn("fault not proven, on purpose: not the point of this test", out)


class TestRecovery(ChaosRunBase):
    def recover(self, recovery: str, fmt: str = "json") -> Tuple[int, Any]:
        path = self.scenario('hypothesis: "error < 100% and back to normal"\nabort: {max_error_rate: 1.0}\n'
                             "steady_state: {max_error_rate: 0.01, expect_status: [200]}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /unstable, requests: 4, concurrency: 2}\n"
                             "assertions: {expect_status: [500], max_error_rate: 0}\n"
                             f"recovery: {recovery}\n")
        code, out = self.run_scn(path, "--format", fmt)
        return code, json.loads(out) if fmt == "json" else out

    def test_recovers_and_healthy_status_is_not_the_one_under_fault(self):
        code, rep = self.recover("{within_s: 5}")
        self.assertEqual((code, rep["verdict"]), (0, "confirmed"), rep["reasons"])
        self.assertEqual(rep["recovery"]["load"]["status_counts"], {"200": 20})
        self.assertLess(rep["recovery"]["after_s"], 1)

    def test_service_that_stays_broken_is_refuted(self):
        code, rep = self.recover("{within_s: 0.1, load: {path: /always500}}")
        self.assertEqual((code, rep["verdict"]), (1, "refuted"))
        self.assertTrue(any("did not recover within 0.1 s" in r for r in rep["reasons"]))
        code, out = self.recover("{within_s: 0.1, load: {path: /always500}}", "markdown")
        self.assertIn("Did not recover", out)

    def test_waits_for_the_check_even_with_good_answers(self):
        """A fallback answers 200 with the circuit still open: only the check sees it."""
        flag = os.path.join(self.tmp, "rounds")
        cmd = f"echo x >> {shlex.quote(flag)}; test $(wc -l < {shlex.quote(flag)}) -ge 2 && echo 1 || echo 0"
        code, rep = self.recover("{within_s: 10, checks: [{name: circuit closed, command: " + json.dumps(cmd) + ", expect: 1}]}")
        self.assertEqual(code, 0, rep["reasons"])
        self.assertEqual(rep["recovery"]["rounds"], 2)
        self.assertGreaterEqual(rep["recovery"]["after_s"], 1)

    def test_check_that_cannot_run_is_not_verified(self):
        code, rep = self.recover("{within_s: 0.1, checks: [{name: c, command: \"exit 3\", expect: 1}]}")
        self.assertEqual(code, 1)
        self.assertTrue(any("not verified:" in r for r in rep["reasons"]))          # test.sh turns it into INCONCLUSIVE

    def test_service_that_stays_down_is_not_a_mistake_in_the_check(self):
        for check, down in (("http: \"GET {SVC}/dies\"", True), ("http: \"GET {SVC}/nothing-here\"", False),
                            ("http: \"GET http://127.0.0.1:1/health\"", False), ("http: \"GET {SVC}/always500\"", True)):
            _, rep = self.recover("{within_s: 0.1, checks: [{name: c, " + check + ", expect: 1}]}")
            text = "; ".join(rep["recovery"]["problems"])
            self.assertEqual(("the service did not answer" in text, "not verified:" in text), (down, not down), text)
            self.assertEqual("check its address" in text, not down and "nothing-here" not in check, text)

    def test_check_that_changes_something_is_not_read_before_the_fault(self):
        checks = [{"name": "a", "http": "POST http://localhost:1/x"}, {"name": "b", "command": "x"}, {"name": "c", "http": "GET http://localhost:1/x"}]
        refused = urllib.error.URLError(ConnectionRefusedError())
        for answers, silent in (([refused, refused], True), ([refused, (200, b"")], False), ([(503, b"")], False), ([TimeoutError()], False),
                                ([urllib.error.URLError(TimeoutError())], False), ([urllib.error.URLError(socket.gaierror())] * 2, True)):
            with mock.patch.object(chaos, "http_call", side_effect=answers) as call, mock.patch.object(chaos.time, "sleep"):
                self.assertEqual(chaos.silent_checks({"recovery": {"checks": checks}}), [False, False, silent])
            self.assertEqual(call.call_count, len(answers))
        self.assertEqual(chaos.silent_checks({}), [])

    def test_early_reading_of_the_recovery_is_no_proof_of_the_fault(self):
        """The check goes through the route with the fault; the load does not."""
        order = []
        with mock.patch.object(chaos, "silent_checks", side_effect=lambda s: order.append("recovery") or [False]), \
                mock.patch.object(chaos, "read_symptom", side_effect=lambda c: order.append("symptom")):
            path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.9}\nsteady_state: {max_error_rate: 0.5}\nfault_check: [{name: s, command: echo 1, expect: 1}]\n'
                                 "load: {method: GET, path: /shipping, requests: 1, concurrency: 1}\nassertions: {max_p99_ms: 2000}\n"
                                 "recovery: {within_s: 1, checks: [{name: c, http: \"GET {SVC}/shipping\", expect: 1}]}\n", proof=True)
            self.run_scn(path)
        self.assertEqual(order, ["recovery", "symptom"])

    def test_load_of_the_recovery(self):
        scn = {"load": {"method": "POST", "path": "/a", "body": {"x": 1}, "requests": 500, "headers": {"A": "b"}},
               "recovery": {"load": {"method": "GET", "path": "/b"}}}
        load = chaos.recovery_load(scn)
        self.assertEqual((load["path"], load["requests"], load["headers"]), ("/b", 20, {"A": "b"}))
        self.assertNotIn("body", load)
        self.assertIsNone(chaos.recovery_load(scn, no_load=True))


class TestInterruption(ChaosRunBase):
    CHAOS = os.path.join(SCRIPTS, "chaos.py")

    def start(self) -> "subprocess.Popen[str]":
        """A real run, stopped with the toxic on and the load going (it would take over a minute)."""
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.9}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 1000, concurrency: 2}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        proc = subprocess.Popen([sys.executable, self.CHAOS, "scenario", "run", path], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                # a shell ignores SIGINT in what it runs with "&", and the runner respects it
                                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.wait_for(lambda: self.tp.active())
        return proc

    def wait_for(self, cond: Callable[[], Any]) -> None:
        limit = time.monotonic() + 15
        while not cond():
            self.assertLess(time.monotonic(), limit, "took too long")
            time.sleep(0.02)

    def pending(self) -> List[str]:
        return os.listdir(self.state) if os.path.isdir(self.state) else []

    def test_signals_undo_the_fault_without_waiting_for_the_load(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(sig=sig.name):
                proc = self.start()
                proc.send_signal(sig)
                out, _ = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 2, out)
                self.assertIn("interrupted", out)
                self.assertEqual(self.tp.active(), [])
                self.assertEqual(self.pending(), [])

    def test_kill_9_is_undone_by_cleanup(self):
        proc = self.start()
        self.assertEqual(run(chaos.main, ["cleanup"])[0], 0)             # still running: does not touch it
        self.assertEqual(len(self.tp.active()), 1)
        proc.kill()
        proc.wait()
        self.assertEqual(len(self.tp.active()), 1)
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.9}\n'
                             "load: {method: GET, path: /shipping, requests: 1, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n", name="next.yaml")
        code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("was killed and left 1 fault(s) on", out)
        self.assertIn("1 fault(s) to undo", run(chaos.main, ["cleanup", "--list"])[1])
        self.assertEqual(len(self.tp.active()), 1)
        code, out, _ = run(chaos.main, ["cleanup"])
        self.assertEqual(code, 0, out)
        self.assertEqual((self.tp.active(), self.pending()), ([], []))
        self.assertEqual(self.run_scn(path)[0], 0)
        self.assertIn("nothing to undo", run(chaos.main, ["cleanup"])[1])

    def leave(self, **data: Any) -> str:
        path = os.path.join(self.state, "a.json")
        chaos.write_pending(path, dict({"scenario": "s", "pid": 2 ** 22 + 1, "cwd": self.tmp, "started_at": "2020"}, **data))
        return path

    def test_pid_taken_by_another_process_does_not_hide_the_faults(self):
        step = {"undo": [{"shell": "true"}], "description": "d"}
        me = chaos.process_start(os.getpid())
        self.assertTrue(me)
        self.assertEqual(me, chaos.process_start(os.getpid()))
        for process, alive in ((me, True), ("another start", False), (None, True)):
            self.leave(pid=os.getpid(), process=process, steps=[step])
            self.assertEqual(chaos.pending_runs()[0][1]["alive"], alive)
        self.leave(pid=os.getpid(), process="another start", steps=[step])
        self.assertEqual(run(chaos.main, ["cleanup"])[0], 0)
        self.assertEqual(self.pending(), [])

    def test_another_run_in_progress_gives_a_warning(self):
        self.leave(pid=os.getpid(), steps=[{"undo": [{"shell": "true"}], "description": "d"}])
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.9}\n'
                             "load: {method: GET, path: /shipping, requests: 1, concurrency: 1}\nassertions: {max_p99_ms: 2000}\n")
        code, _, err = run(chaos.main, ["scenario", "run", path])
        self.assertEqual(code, 0)
        self.assertIn("'s' (2020", err)

    def test_docker_undo_with_nothing_left_to_undo(self):
        def answer(text):
            return mock.patch.object(chaos, "run_cmd", side_effect=RuntimeError(f"command failed (1): docker unpause c: {text}"))
        step = {"undo": [{"cmd": ["docker", "unpause", "c"]}], "description": "d"}
        for text, code in (("Error response from daemon: Container abc is not paused", 0), ("Error response from daemon: No such container: c", 0),
                           ("Cannot connect to the Docker daemon", 2)):
            self.leave(steps=[step])
            with answer(text):
                self.assertEqual(run(chaos.main, ["cleanup"])[0], code, text)
            self.assertEqual(len(self.pending()), 1 if code else 0)

    def test_container_that_vanished_is_undone_only_for_an_earlier_run(self):
        """`docker run --rm`: a kill deletes the container, and the app does not come back."""
        gone = RuntimeError("command failed (1): docker: Error response from daemon: No such container: c")
        with mock.patch.object(chaos, "run_cmd", side_effect=gone):
            with self.assertRaisesRegex(RuntimeError, "No such container"):
                chaos.run_undo([{"cmd": ["docker", "start", "c"]}])
            chaos.run_undo([{"cmd": ["docker", "unpause", "c"]}])
            self.leave(steps=[{"undo": [{"cmd": ["docker", "start", "c"]}], "description": "d"}])
            self.assertEqual(run(chaos.main, ["cleanup"])[0], 0)
        self.assertEqual(self.pending(), [])

    def test_command_of_a_deleted_folder_does_not_run_somewhere_else(self):
        flag = os.path.join(self.tmp, "ran")
        steps = [{"undo": [{"shell": f"touch {shlex.quote(flag)}"}], "description": "shell"},
                 {"undo": [{"http": ["DELETE", f"{self.tp.url}/proxies/shipping/toxics/x"]}], "description": "http"}]
        self.leave(cwd=os.path.join(self.tmp, "deleted"), steps=steps)
        code, out, err = run(chaos.main, ["cleanup"])
        self.assertEqual(code, 2)
        self.assertIn("run it by hand", err)
        self.assertIn("undone: http", out)
        self.assertFalse(os.path.exists(flag))
        self.assertEqual([x["description"] for x in chaos.pending_runs()[0][1]["steps"]], ["shell"])

    def test_undo_that_failed_can_be_tried_again(self):
        self.tp.fail_delete = True
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 1, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        self.assertEqual(self.run_scn(path)[0], 2)
        self.assertEqual(os.stat(os.path.join(self.state, self.pending()[0])).st_mode & 0o077, 0)
        self.assertEqual(run(chaos.main, ["cleanup", "--force"])[0], 2)
        self.assertEqual(len(self.pending()), 1)
        self.tp.fail_delete = False
        self.assertEqual(run(chaos.main, ["cleanup", "--force"])[0], 0)
        self.assertEqual((self.tp.active(), self.pending()), ([], []))

    def test_undo_is_on_disk_before_the_fault(self):
        seen = []
        real = chaos.http_ok

        def spy(method, url, body=None, timeout=10.0):
            if method == "POST" and url.endswith("/toxics"):
                seen.append([d["steps"] for _, d in chaos.pending_runs()])
            return real(method, url, body, timeout)
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /shipping, requests: 1, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        with mock.patch.object(chaos, "http_ok", side_effect=spy):
            self.assertEqual(self.run_scn(path)[0], 0)
        self.assertEqual(len(seen[0][0]), 1)
        self.assertEqual(self.pending(), [])

    def test_late_during_fault_undoes_itself(self):
        """Interrupted while a `during` fault is still going in: it must not stay on."""
        flag = os.path.join(self.tmp, "on")
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\nfaults:\n  - type: command\n'
                             f"    run: {json.dumps(f'sleep 2; touch {shlex.quote(flag)}')}\n"
                             f"    undo: {json.dumps(f'rm -f {shlex.quote(flag)}')}\n    when: during\n"
                             "load: {method: GET, path: /shipping, requests: 1, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")

        def interrupted(*a, **k):
            time.sleep(0.3)
            raise KeyboardInterrupt()
        with mock.patch.object(chaos, "run_load", side_effect=interrupted):
            self.assertEqual(self.run_scn(path)[0], 2)
        self.assertEqual(len(self.pending()), 1)                          # still recorded: the process could end now
        self.wait_for(lambda: not self.pending())
        self.assertFalse(os.path.exists(flag))

    def test_injector_that_is_down_leaves_nothing_to_undo(self):
        port = self.tp.url
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "assertions: {max_p99_ms: 2000}\n")
        write(path, read(path).replace(port, "http://127.0.0.1:1"))
        code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertNotIn("FAILED TO UNDO", out)
        self.assertEqual(self.pending(), [])


class TestToxicCli(unittest.TestCase):
    def setUp(self):
        self.tp = FakeToxiproxy()

    def tearDown(self):
        self.tp.stop()

    def test_add_list_remove_reset(self):
        base = ["--toxiproxy", self.tp.url]
        code, out, _ = run(chaos.main, ["toxic", "add", *base, "--proxy", "shipping", "--type", "latency",
                                        "--attr", "latency=500", "--name", "slow"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.tp.created[0]["attributes"], {"latency": 500})
        code, out, _ = run(chaos.main, ["toxic", "list", *base])
        self.assertIn("toxic slow: latency", out)
        code, _, _ = run(chaos.main, ["toxic", "remove", *base, "--proxy", "shipping", "--name", "slow"])
        self.assertEqual(code, 0)
        self.assertEqual(self.tp.removed, ["slow"])
        code, _, _ = run(chaos.main, ["toxic", "reset", *base])
        self.assertEqual((code, self.tp.resets), (0, 1))
        code, _, err = run(chaos.main, ["toxic", "remove", *base, "--proxy", "shipping", "--name", "nothing"])
        self.assertEqual(code, 2)
        code, _, err = run(chaos.main, ["toxic", "list", "--toxiproxy", "http://toxi.example.com:8474"])
        self.assertEqual(code, 2)
        self.assertIn("--allow-remote", err)


if __name__ == "__main__":
    unittest.main()
