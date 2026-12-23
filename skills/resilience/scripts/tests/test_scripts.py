"""Testes dos scripts da skill resilience (somente biblioteca padrão).

    cd skills/resilience && python3 -m unittest discover -s scripts/tests -v
"""
from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple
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
    "RES-CONS-03", "RES-CONS-04", "RES-CONS-05", "RES-MSG-01",
    "RES-MSG-02", "RES-MSG-03", "RES-BIZ-01", "RES-BIZ-02", "RES-BIZ-03", "RES-LIFE-01", "RES-LIFE-02",
    "RES-DB-01", "RES-DB-02", "RES-CACHE-01", "RES-KAFKA-01",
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
                                                  "Frete_Api": {"readTimeout": 800}}}}}},
                                   "management": {"endpoint": {"health": {"group": {"liveness": {
                                       "include": ["livenessState", "db"]}}}}}})
        self.assertEqual(flat["spring.data.redis.connecttimeout"], "1s")
        self.assertEqual(flat["spring.cloud.openfeign.client.config.frete_api.readtimeout".replace("_", "")], 800)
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
    public ResponseEntity<List<String>> criar(@RequestBody Map<String, Object> b) throws IOException {
        if (b.isEmpty()) { return null; }
        String s = "chave { não conta }";
        return ok();
    }
    void outro() { new Thread(new Runnable() { public void run() {} }).start(); }
}'''
        ms = scan_risks.extract_methods(src)
        self.assertEqual([m.name for m in ms], ["criar", "outro"])
        self.assertIn("@PostMapping", ms[0].header)
        self.assertIn("return ok();", ms[0].body)
        self.assertEqual(ms[0].line, 3)

    def test_kotlin_fun(self):
        src = '''class A(private val repo: Repo) {
    @KafkaListener(topics = ["x"])
    fun on(e: Evento) {
        repo.save(e)
    }

    fun soma(a: Int, b: Int): Int = a + b
}'''
        ms = scan_risks.extract_methods(src, kotlin=True)
        self.assertEqual([m.name for m in ms], ["on", "soma"])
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
        self.assertTrue(hits, f"{rule} não encontrado em {file_part}: {[(f.id, f.file) for f in self.findings]}")
        if severity:
            self.assertTrue(any(f.severity == severity for f in hits), f"{rule} sem severidade {severity}")
        for f in hits:
            self.assertTrue(f.fix and f.line >= 1 and f.confidence in ("high", "medium", "low"))
        return hits

    def test_every_rule_fires(self):
        self.assertEqual(set(self.by_id), ALL_RULES)

    def test_http(self):
        self.assertRule("RES-HTTP-01", "HttpConfig.java", "high")
        self.assertRule("RES-HTTP-02", "FreteClient.java", "high")

    def test_retry_and_cb(self):
        self.assertRule("RES-RETRY-01", "PagamentoGateway.java", "high")
        r2 = self.by_id["RES-RETRY-02"]
        self.assertTrue(any("application.yml" in f.file for f in r2))        # instância sem exponential backoff
        self.assertTrue(any("PagamentoGateway" in f.file for f in r2))       # @Retryable sem backoff
        self.assertRule("RES-CB-01", "PagamentoGateway.java", "low")

    def test_consistency_and_messaging(self):
        self.assertRule("RES-CONS-01", "PedidoService.java", "high")
        self.assertRule("RES-MSG-01", "PagamentoListener.java", "high")
        self.assertRule("RES-MSG-02", "PagamentoListener.java", "medium")
        self.assertRule("RES-MSG-03", "PagamentoListener.java", "high")
        self.assertRule("RES-MSG-03", "application.yml", "medium")
        self.assertRule("RES-KAFKA-01", "application.yml", "medium")

    def test_partial_flow(self):
        hit = self.assertRule("RES-CONS-02", "CheckoutService.java", "high")[0]
        self.assertIn("4 efeitos externos", hit.message)
        self.assertRule("RES-CONS-03", "CheckoutService.java", "medium")
        self.assertRule("RES-CONS-04", "CheckoutService.java", "medium")
        self.assertRule("RES-CONS-05", "CheckoutService.java", "medium")

    def test_business_rules(self):
        self.assertRule("RES-BIZ-01", "PedidoController.java", "medium")
        self.assertRule("RES-BIZ-02", "PedidoService.java", "medium")
        hit = self.assertRule("RES-BIZ-03", "PedidoService.java", "medium")[0]
        self.assertEqual(hit.confidence, "high")
        self.assertIn("Estoque", hit.message)

    def test_lifecycle_and_infra(self):
        self.assertRule("RES-LIFE-01", "LojaApplication.java", "medium")
        self.assertRule("RES-LIFE-02", "application.yml", "high")
        self.assertRule("RES-DB-01", "application.yml", "low")
        self.assertRule("RES-DB-02", "application.yml", "low")
        self.assertRule("RES-CACHE-01", "application.yml", "medium")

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
        self.assertIn("## Severidade Alta (high)", out)
        self.assertIn("| ID | Local | Achado | Correção | Confiança |", out)
        code, out, _ = run(scan_risks.main, [repo, "--format", "json"])
        data = json.loads(out)
        self.assertEqual(set(f["id"] for f in data["findings"]), ALL_RULES)
        self.assertEqual(set(data["findings"][0]),
                         {"id", "severity", "file", "line", "message", "fix", "confidence"})
        code, _, _ = run(scan_risks.main, [os.path.join(ASSETS, "clean_repo")])
        self.assertEqual(code, 0)
        code, _, err = run(scan_risks.main, ["/nao/existe/repo"])
        self.assertEqual(code, 2)
        self.assertIn("não encontrado", err)

    def test_output_file(self):
        tmp = tempfile.mkdtemp()
        try:
            out = os.path.join(tmp, "audit.md")
            code, stdout, _ = run(scan_risks.main, [os.path.join(ASSETS, "sample_repo"), "--format", "markdown",
                                                    "--output", out])
            self.assertEqual(code, 1)
            self.assertIn("# Riscos de resiliência", read(out))
        finally:
            shutil.rmtree(tmp)


class TestScanFixtures(unittest.TestCase):
    """Fixtures inline por regra (casos positivos e negativos)."""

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
        self.java("F.java", '@FeignClient("estoque")\ninterface F {}')
        self.assertIn("RES-HTTP-02", self.ids())
        self.conf("feign:\n  client:\n    config:\n      default:\n        connectTimeout: 500\n"
                  "        readTimeout: 800\n")
        self.assertNotIn("RES-HTTP-02", self.ids())

    def test_retry_idempotency_mention_suppresses(self):
        body = """class G {
    @Retryable(backoff = @Backoff(delay = 100, multiplier = 2))
    Recibo cobrar(C c) { return rest.exchange("/c", HttpMethod.POST, new HttpEntity<>(c, h), Recibo.class).getBody(); }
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
      frete:
        max-attempts: 3
      pagamento:
        base-config: default
""")
        ids = self.ids()
        self.assertNotIn("RES-RETRY-02", ids)

    def test_retry_annotation_without_instance(self):
        self.java("G.java", 'class G { @Retry(name = "frete") Cot cotar() { return rest.getForObject("/c", Cot.class); } }')
        self.assertIn("RES-RETRY-02", self.ids())

    def test_circuit_breaker_with_fallback_is_clean(self):
        self.java("G.java", 'class G { @CircuitBreaker(name = "x", fallbackMethod = "fb") Cot c() { return null; } }')
        self.assertEqual(self.ids(), [])

    def test_dual_write_variants(self):
        self.java("S.java", """class S { void f(P p) { jdbcTemplate.update("insert", p.id());
            streamBridge.send("out", p); } }""")
        self.assertEqual(self.ids(), ["RES-CONS-01"])

    # ---- fluxo parcial (RES-CONS-02..05)
    FEIGN = """@FeignClient(name = "x")
interface %s {
    @PostMapping("/a") void %s(@RequestParam("id") Long id);
    @GetMapping("/b/{id}") Info consultar(@PathVariable("id") Long id);
}"""

    def clients(self) -> None:
        self.java("EstoqueClient.java", self.FEIGN % ("EstoqueClient", "reservar"))
        self.java("PagamentoClient.java", self.FEIGN % ("PagamentoClient", "cobrar"))

    def cons(self) -> List[scan_risks.Finding]:
        return [f for f in self.found() if f.id in ("RES-CONS-02", "RES-CONS-03", "RES-CONS-04", "RES-CONS-05")]

    def flow(self, body: str, header: str = "", extra: str = "") -> List[scan_risks.Finding]:
        self.clients()
        self.java("S.java", """class S {
    private final EstoqueClient estoque;
    private final PagamentoClient pagamento;
    private final InboxRepository inbox;
    %s
    %s
    void f(Evento e) { %s }
}""" % (extra, header, body))
        return self.cons()

    def test_partial_flow_endpoint_vs_listener_with_inbox(self):
        body = "estoque.reservar(e.id()); pagamento.cobrar(e.id());"
        hits = self.flow(body)
        self.assertEqual([(f.id, f.severity) for f in hits], [("RES-CONS-02", "medium")])
        # inbox cala o RES-MSG-01, mas não protege as chamadas remotas
        hits = self.flow("if (inbox.registrar(e.eventId()) == 0) return; " + body,
                         '@KafkaListener(topics = "t") @Transactional')
        self.assertEqual([(f.id, f.severity) for f in hits], [("RES-CONS-02", "high")])
        self.assertIn("inbox sozinha não evita", hits[0].message)
        self.assertIn("rollback do @Transactional", hits[0].message)

    def test_partial_flow_ignores_reads_and_single_write(self):
        self.assertEqual(self.flow("estoque.consultar(e.id()); pagamento.consultar(e.id()); pagamento.cobrar(e.id());"),
                         [])

    def test_partial_flow_exclusive_branches(self):
        self.assertEqual(self.flow("if (e.a()) { estoque.reservar(e.id()); } else { pagamento.cobrar(e.id()); }"), [])

    def test_partial_flow_through_private_methods_reports_once(self):
        hits = self.flow("a(e); b(e);", extra="""void entrada(Evento e) { f(e); }
    private void a(Evento e) { estoque.reservar(e.id()); }
    private void b(Evento e) { this.pagamento.cobrar(e.id()); }""")
        self.assertEqual([f.id for f in hits], ["RES-CONS-02"])
        self.assertIn("f():", hits[0].message)

    def test_partial_flow_listener_delegates_to_service_and_port(self):
        self.java("L.java", """class L { private final S s;
            @KafkaListener(topics = "t") void on(Evento e) { s.processar(e); } }""")
        self.java("Porta.java", "interface Cobranca { void cobrar(Long id); }")
        self.java("Adapter.java", """class HttpCobranca implements Cobranca { private final RestClient http;
            public void cobrar(Long id) { http.post().uri("/c").retrieve(); } }""")
        self.java("S.java", """class S { private final Cobranca cobranca; private final NotaGateway nota;
            void processar(Evento e) { cobranca.cobrar(e.id()); nota.emitir(e.id()); } }""")
        hits = self.cons()
        self.assertEqual([(f.id, f.severity, f.confidence) for f in hits], [("RES-CONS-02", "high", "medium")])

    def test_partial_flow_http_plus_message(self):
        hits = self.flow('pagamento.cobrar(e.id()); kafkaTemplate.send("pago", e);')
        self.assertEqual([f.id for f in hits], ["RES-CONS-02"])
        self.assertIn("publicação de mensagem", hits[0].message)

    def test_partial_flow_compensation_without_state_still_reported(self):
        hits = self.flow("""estoque.reservar(e.id());
            try { pagamento.cobrar(e.id()); } catch (Exception x) { compensar(e); throw x; }""")
        self.assertEqual([f.id for f in hits], ["RES-CONS-02"])
        self.assertIn("se perde num crash", hits[0].message)

    def test_partial_flow_durable_saga_is_clean(self):
        body = "estoque.reservar(e.id()); pagamento.cobrar(e.id());"
        self.assertEqual(self.flow(body, extra="private final SagaRepository sagas;"), [])
        self.clients()
        self.java("S.java", """package x;
import io.temporal.workflow.Workflow;
class S { EstoqueClient estoque; PagamentoClient pagamento; void f(Evento e) { %s } }""" % body)
        self.assertEqual(self.cons(), [])

    def test_remote_write_in_transaction(self):
        self.assertEqual([f.id for f in self.flow("pagamento.cobrar(e.id());", "@Transactional")], ["RES-CONS-03"])
        self.assertEqual(self.flow("pagamento.cobrar(e.id());"), [])
        self.assertEqual(self.flow("pagamento.consultar(e.id());", "@Transactional"), [])

    def test_remote_write_in_loop(self):
        for body in ("for (Long id : e.ids()) { pagamento.cobrar(id); }", "for (Long id : e.ids()) pagamento.cobrar(id);",
                     "e.ids().forEach(id -> pagamento.cobrar(id));"):
            self.assertEqual([f.id for f in self.flow(body)], ["RES-CONS-04"], body)
        self.assertEqual(self.flow("for (Long id : e.ids()) { log.info(id); } pagamento.cobrar(e.id());"), [])

    def test_swallowed_remote_error(self):
        self.assertEqual([f.id for f in self.flow(
            'try { pagamento.cobrar(e.id()); } catch (Exception x) { log.error("falhou", x); }')], ["RES-CONS-05"])
        for handled in ("throw new Falha(x);", "pedido.setStatus(PAGAMENTO_PENDENTE);", "return;"):
            self.assertEqual(self.flow("try { pagamento.cobrar(e.id()); } catch (Exception x) { %s }" % handled), [],
                             handled)

    def test_partial_flow_kotlin(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/S.kt"), """class S(private val estoque: EstoqueClient, private val pagamento: PagamentoClient) {
    @KafkaListener(topics = ["t"])
    fun on(e: Evento) {
        estoque.reservar(e.id)
        pagamento.cobrar(e.id)
    }
}""")
        self.clients()
        self.assertIn(("RES-CONS-02", "high"), [(f.id, f.severity) for f in self.cons()])

    def test_saga_template_is_clean(self):
        folder = os.path.join(TEMPLATES, "patterns", "saga")
        found, _ = scan_risks.scan(folder)
        self.assertEqual([(f.id, f.file, f.line) for f in found if f.id.startswith("RES-CONS")], [])

    def test_listener_with_dedupe_is_clean(self):
        self.java("L.java", """class L {
    @RabbitListener(queues = "q")
    void on(Evento e) {
        if (inbox.registrar(e.eventId()) == 0) return;
        saldo.save(e);
    }
}""")
        self.assertEqual(self.ids(), [])
        # existsBy...Event + save conta como dedupe (sem RES-MSG-01), mas é check-then-act (RES-BIZ-02)
        self.java("L.java", """class L {
    @RabbitListener(queues = "q")
    void on(Evento e) {
        if (repo.existsByEventId(e.eventId())) return;
        saldo.save(e);
    }
}""")
        self.assertEqual(self.ids(), ["RES-BIZ-02"])

    def test_listener_kotlin_increment_without_dedupe(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/L.kt"), """class L(private val contas: Contas) {
    @SqsListener("pagamentos")
    fun on(e: Pagamento) {
        val c = contas.get(e.conta)
        c.saldo += e.valor
    }
}""")
        self.assertIn("RES-MSG-01", self.ids())

    def test_kafka_error_handler_suppresses_msg02(self):
        self.java("L.java", '''class L { @KafkaListener(topics = "t") void on(String s) { log.info(s); } }''')
        self.assertEqual(self.ids(), ["RES-MSG-02"])
        self.java("K.java", "class K { @Bean CommonErrorHandler eh() { return new DefaultErrorHandler(); } }")
        self.assertEqual(self.ids(), [])

    def test_commit_sync_after_effect_is_fine(self):
        self.java("L.java", """class L { @KafkaListener(topics = "t") void on(Evento e, Acknowledgment ack) {
            inbox.registrar(e.eventId()); repo.save(e); ack.acknowledge(); } }
            class K { DefaultErrorHandler h; }""")
        self.assertEqual(self.ids(), [])

    def test_listener_delegating_effect_to_service(self):
        self.java("L.java", """class L { @KafkaListener(topics = "t") void on(Evento e, Acknowledgment ack) {
            ack.acknowledge(); contaService.aplicar(e); } }
            class K { DefaultErrorHandler h; }""")
        self.java("S.java", """class S { @Transactional public void aplicar(Evento e) {
            Conta c = repo.findById(e.contaId()).orElseThrow();
            c.setSaldo(c.getSaldo().add(e.valor())); repo.save(c); } }""")
        ids = self.ids()
        self.assertIn("RES-MSG-01", ids)
        self.assertIn("RES-MSG-03", ids)
        self.assertIn("RES-BIZ-03", ids)

    def test_listener_delegating_to_idempotent_service(self):
        self.java("L.java", """class L { @KafkaListener(topics = "t") void on(Evento e) { contaService.aplicar(e); } }
            class K { DefaultErrorHandler h; }""")
        self.java("S.java", """class S { public void aplicar(Evento e) {
            if (inbox.registrar(e.eventId()) == 0) return; repo.save(e); } }""")
        self.assertNotIn("RES-MSG-01", self.ids())

    def test_request_mapping_post(self):
        self.java("C.java", """class C {
    @RequestMapping(value = "/p", method = RequestMethod.POST)
    R criar(@RequestBody P p) { return s.criar(p); }
}""")
        self.assertEqual(self.ids(), ["RES-BIZ-01"])

    def test_check_then_act_find_is_present(self):
        self.java("S.java", """class S { void f(P p) {
            if (repo.findByPedidoId(p.pedidoId()).isPresent()) return;
            repo.save(p); } }""")
        self.assertEqual(self.ids(), ["RES-BIZ-02"])

    def test_rmw_version_lock_and_unknown_type(self):
        self.java("E.java", "@Entity\nclass Conta { @Id Long id; long saldo; }")
        self.java("R.java", "interface ContaRepo extends JpaRepository<Conta, Long> {}")
        self.java("S.java", """class S { private final ContaRepo contas;
    void debitar(long id, long v) { var c = contas.findById(id).orElseThrow(); c.setSaldo(c.getSaldo() - v); }
}""")
        hits = [f for f in self.found() if f.id == "RES-BIZ-03"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].confidence, "high")
        self.java("E.java", "@Entity\nclass Conta { @Id Long id; long saldo; @Version long version; }")
        self.assertNotIn("RES-BIZ-03", self.ids())
        # entidade sem @Version, mas método com @Lock
        self.java("E.java", "@Entity\nclass Conta { @Id Long id; long saldo; }")
        self.java("S.java", """class S { private final ContaRepo contas;
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    void debitar(long id, long v) { var c = contas.findById(id).orElseThrow(); c.setSaldo(c.getSaldo() - v); }
}""")
        self.assertNotIn("RES-BIZ-03", self.ids())
        # tipo desconhecido → confiança baixa
        self.java("S.java", """class S {
    void debitar(long id, long v) { var c = carteiras.findById(id).orElseThrow(); c.setSaldo(c.getSaldo() - v); }
}""")
        hits = [f for f in self.found() if f.id == "RES-BIZ-03"]
        self.assertEqual([h.confidence for h in hits], ["low"])

    def test_rmw_kotlin_entity_with_version_in_constructor(self):
        write(os.path.join(self.tmp, "src/main/kotlin/x/E.kt"),
              "@Entity\nclass Estoque(@Id val id: Long, var quantidade: Int, @Version var version: Long = 0)\n")
        write(os.path.join(self.tmp, "src/main/kotlin/x/S.kt"), """class S(private val repo: EstoqueRepository) {
    fun reservar(id: Long, n: Int) {
        val e: Estoque = repo.findById(id).orElseThrow()
        e.quantidade -= n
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

    def handle_error(self, request, client_address):  # conexões cortadas pelo cliente não interessam
        pass


class FakeServer:
    """Servidor HTTP local; subclasses implementam handle(method, path, query, headers, body)."""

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

    def handle(self, method, path, query, headers, body):  # pragma: no cover - sobrescrito
        return 404, {}


class FakeToxiproxy(FakeServer):
    """Registra toxics criados/removidos, /reset e enabled dos proxies."""

    def __init__(self, fail_delete: bool = False) -> None:
        self.lock = threading.Lock()
        self.proxies: Dict[str, Dict[str, Any]] = {
            "frete": {"name": "frete", "listen": "0.0.0.0:28080", "upstream": "frete:8080", "enabled": True,
                      "toxics": []}}
        self.created: List[Dict[str, Any]] = []
        self.removed: List[str] = []
        self.enabled_log: List[bool] = []
        self.resets = 0
        self.fail_delete = fail_delete
        super().__init__()

    def active(self, proxy: str = "frete") -> List[Dict[str, Any]]:
        with self.lock:
            return list(self.proxies[proxy]["toxics"])

    def latency_ms(self, proxy: str = "frete") -> float:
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
    """Serviço testado: lento/instável quando o toxic está ativo; /cobrar conta cobranças."""

    def __init__(self, toxiproxy: FakeToxiproxy) -> None:
        self.tp = toxiproxy
        self.lock = threading.Lock()
        self.charges = 0
        self.keys: Dict[str, int] = {}
        self.flaky_keys: List[str] = []
        super().__init__()

    def handle(self, method, path, query, headers, body):
        if path == "/frete":
            time.sleep(self.tp.latency_ms() / 1000.0)
            return 200, {"frete": 10}
        if path == "/flaky" and method == "POST":
            key = headers.get("Idempotency-Key", "")
            with self.lock:
                self.flaky_keys.append(key)
                first = self.flaky_keys.count(key) == 1
            return (503, {}) if first else (201, {})
        if path == "/lento":
            time.sleep(0.03 + self.tp.latency_ms() / 1000.0)
            return 200, {}
        if path == "/instavel":
            time.sleep(0.005)
            return (500, {"erro": "frete fora"}) if self.tp.active() else (200, {})
        if path == "/sempre500":
            return 500, {}
        if path in ("/cobrar", "/cobrar-idem") and method == "POST":
            key = headers.get("Idempotency-Key")
            with self.lock:
                if path == "/cobrar-idem" and key:
                    if key in self.keys:
                        return 200, {"cobranca": self.keys[key], "repetida": True}
                    self.charges += 1
                    self.keys[key] = self.charges
                else:
                    self.charges += 1
                n = self.charges
            time.sleep(0.002)
            return 201, {"cobranca": n}
        if path == "/cobrancas":
            with self.lock:
                return 200, {"pedido": {"p-1": {"total": self.charges}}, "itens": [{"total": self.charges}]}
        return 404, {}


class FakeRecorder(FakeServer):
    """Fake de WireMock (/__admin/mappings) e de Actuator do Chaos Monkey: registra tudo o que recebe."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, str, Any]] = []
        self.mappings: Dict[str, Any] = {}
        super().__init__()

    def handle(self, method, path, query, headers, body):
        self.calls.append((method, path, body))
        if path == "/__admin/mappings" and method == "POST":
            mid = body.get("id") or str(uuid.uuid4())
            self.mappings[mid] = body
            return 201, dict(body, id=mid)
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
        self.assertIn("hipótese sem número", out)
        self.assertIn("abort", out)
        self.assertIn("sem invariants", out)
        self.assertIn("tipo de falha desconhecido", out)
        code, _, err = run(chaos.main, ["scenario", "validate", os.path.join(ASSETS, "malformed_scenario.yaml")])
        self.assertEqual(code, 2)
        self.assertIn("YAML inválido", err)
        code, _, _ = run(chaos.main, ["scenario", "validate", "/nao/existe.yaml"])
        self.assertEqual(code, 2)

    def test_all_template_scenarios_are_valid(self):
        folder = os.path.join(TEMPLATES, "scenarios")
        if not os.path.isdir(folder):
            self.skipTest("templates/scenarios ainda não existe")
        files = sorted(f for f in os.listdir(folder) if f.endswith((".yaml", ".yml")))
        self.assertTrue(files)
        for fn in files:
            code, out, err = run(chaos.main, ["scenario", "validate", os.path.join(folder, fn)])
            self.assertEqual(code, 0, f"{fn}: {out}{err}")

    def test_command_undo_true_is_valid(self):
        scn = {"name": "x", "maturity": "L1", "target": "http://localhost:1", "hypothesis": "erro < 1%",
               "abort": {"max_error_rate": 0.5}, "assertions": {"max_error_rate": 0.01},
               "faults": [{"type": "command", "run": "echo setup", "undo": "true"}]}
        self.assertEqual(chaos.validate(scn), [])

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
        self.assertTrue(any("maturity inválida" in p for p in chaos.validate(dict(base, maturity="L9"))))
        remote = dict(base, maturity="L2", target="https://api.exemplo.com")
        self.assertTrue(any("fora de localhost" in p for p in chaos.validate(remote)))
        self.assertEqual(chaos.validate(dict(remote, maturity="L3", blast_radius="staging, 50 req")), [])

    def test_fault_and_invariant_shapes(self):
        scn = {"name": "x", "maturity": "L1", "target": "http://localhost:1", "hypothesis": "erro < 1%",
               "abort": {"max_error_rate": 0.5},
               "faults": [{"type": "docker", "action": "explode", "container": "c"},
                          {"type": "kafka-publish", "topic": "t", "messages": [], "via": "ssh"}],
               "invariants": [{"name": "i", "sql": "select 1", "expect": "um"}]}
        probs = "\n".join(chaos.validate(scn))
        self.assertIn("ação docker desconhecida", probs)
        self.assertIn("via precisa ser", probs)
        self.assertIn("sem dsn", probs)
        self.assertIn("precisa ser numérico", probs)


class TestGuard(unittest.TestCase):
    def test_local_hosts(self):
        for u in ("http://localhost:8080", "http://127.0.0.1", "http://[::1]:80", "http://0.0.0.0:1",
                  "http://host.docker.internal:8474", "http://app.localhost"):
            self.assertTrue(chaos.is_local(u), u)
        for u in ("http://10.0.0.5", "https://api.exemplo.com", "http://localhost.exemplo.com"):
            self.assertFalse(chaos.is_local(u), u)

    def test_guard_matrix(self):
        scn = {"maturity": "L2", "target": "http://localhost:8080",
               "faults": [{"type": "wiremock", "url": "http://wiremock.interno:8080"}],
               "invariants": [{"http": "GET http://localhost:8080/x"}]}
        self.assertTrue(any("wiremock.interno" in r for r in chaos.guard(scn, True)))
        scn3 = dict(scn, maturity="L3")
        self.assertTrue(chaos.guard(scn3, False))
        self.assertEqual(chaos.guard(scn3, True), [])
        self.assertTrue(any("--allow-remote" in r for r in chaos.guard(dict(scn3, faults=[]), False)))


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
        f = {"topic": "pagamentos", "broker": "localhost:9092", "via": "kcat", "repeat": 2,
             "messages": [{"key": "c-1", "value": '{"eventId":"e-1"}'}, {"key": "c-2", "value": {"eventId": "e-2"}}]}
        cmd, stdin = chaos.kafka_command(f)
        self.assertEqual(cmd, ["kcat", "-P", "-b", "localhost:9092", "-t", "pagamentos", "-K", ":"])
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
        self.tp = FakeToxiproxy()
        self.svc = FakeService(self.tp)
        self.wm = FakeRecorder()

    def tearDown(self):
        for s in (self.tp, self.svc, self.wm):
            s.stop()
        shutil.rmtree(self.tmp)

    def scenario(self, body: str, name: str = "cenario.yaml") -> str:
        text = (f"name: teste\nmaturity: L2\ntarget: {self.svc.url}\ntoxiproxy: {self.tp.url}\n"
                + body.replace("{SVC}", self.svc.url).replace("{WM}", self.wm.url))
        path = os.path.join(self.tmp, name)
        write(path, text)
        return path

    def run_scn(self, path: str, *extra: str) -> Tuple[int, str]:
        code, out, err = run(chaos.main, ["scenario", "run", path, *extra])
        return code, out + err


LATENCY_FAULT = """faults:
  - type: toxic
    proxy: frete
    toxic: latency
    attributes: {latency: 150}
"""


class TestChaosRun(ChaosRunBase):
    def test_confirmed(self):
        path = self.scenario('hypothesis: "Com o frete a +150 ms, GET /frete responde p99 < 2000 ms"\n'
                             "steady_state: {max_error_rate: 0.01, max_p99_ms: 120}\n"
                             "abort: {max_error_rate: 0.5, max_p99_ms: 10000, min_requests: 5}\n"
                             + LATENCY_FAULT +
                             "load: {method: GET, path: /frete, requests: 20, concurrency: 10}\n"
                             "assertions: {max_error_rate: 0.01, max_p99_ms: 2000}\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 0, out)
        rep = json.loads(out)
        self.assertEqual(rep["verdict"], "confirmada")
        self.assertLess(rep["baseline"]["p99_ms"], 120)
        self.assertGreaterEqual(rep["with_fault"]["p50_ms"], 140)
        self.assertEqual(rep["with_fault"]["status_counts"], {"200": 20})
        self.assertEqual(len(self.tp.created), 1)
        self.assertEqual(self.tp.removed, ["chaos-teste-0"])
        self.assertEqual(self.tp.active(), [])
        self.assertTrue(rep["faults"][0]["undo_ok"])

    def test_refuted_by_assertion(self):
        path = self.scenario('hypothesis: "p99 < 50 ms mesmo com frete lento"\n'
                             "abort: {max_error_rate: 0.5, max_p99_ms: 10000}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /frete, requests: 10, concurrency: 10}\n"
                             "assertions: {max_p99_ms: 50}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 1, out)
        self.assertIn("HIPÓTESE REFUTADA", out)
        self.assertIn("asserção violada: p99", out)
        self.assertEqual(self.tp.active(), [])

    def test_abort_stops_sending(self):
        path = self.scenario('hypothesis: "erro < 1% com o frete fora"\n'
                             "abort: {max_error_rate: 0.5, min_requests: 5}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /instavel, requests: 300, concurrency: 4}\n"
                             "assertions: {max_error_rate: 0.01}\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 1, out)
        rep = json.loads(out)
        self.assertTrue(rep["with_fault"]["aborted"])
        self.assertLess(rep["with_fault"]["requests"], 300)
        self.assertTrue(any(r.startswith("abortado") for r in rep["reasons"]))
        self.assertEqual(self.tp.active(), [])

    def test_baseline_no_go(self):
        path = self.scenario('hypothesis: "erro < 1%"\nsteady_state: {max_error_rate: 0.01}\n'
                             "abort: {max_error_rate: 0.9}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /sempre500, requests: 5, concurrency: 5}\n"
                             "assertions: {max_error_rate: 0.01}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("NO-GO", out)
        self.assertIn("baseline fora do steady state", out)
        self.assertEqual(self.tp.created, [])
        code, out = self.run_scn(path, "--skip-baseline")
        self.assertEqual(code, 1, out)            # sem baseline: injeta e a asserção reprova

    def test_remote_guard(self):
        path = os.path.join(self.tmp, "remoto.yaml")
        write(path, 'name: remoto\nmaturity: L2\ntarget: https://api.exemplo.com\nhypothesis: "p99 < 1 ms"\n'
                    "abort: {max_error_rate: 0.5}\nassertions: {max_p99_ms: 1}\n"
                    "load: {method: GET, path: /, requests: 1, concurrency: 1}\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("fora de localhost", out)
        write(path, 'name: remoto\nmaturity: L3\nblast_radius: "staging, 1 req"\ntarget: https://api.exemplo.com\n'
                    'hypothesis: "p99 < 1 ms"\nabort: {max_error_rate: 0.5}\nassertions: {max_p99_ms: 1}\n')
        code, out = self.run_scn(path)                   # L3 sem --allow-remote
        self.assertEqual(code, 2, out)
        self.assertIn("--allow-remote", out)
        code, out = self.run_scn(path, "--allow-remote", "--dry-run")
        self.assertEqual(code, 0, out)

    def test_http_invariant_duplicate_charges(self):
        body = ('hypothesis: "20 POST iguais com a mesma Idempotency-Key geram 1 cobrança"\n'
                "abort: {max_error_rate: 0.5}\nfaults: []\n"
                "load:\n  method: POST\n  path: {PATH}\n  body: {pedidoId: p-1, valor: 100}\n"
                "  requests: 20\n  concurrency: 10\n  idempotency_key: same\n"
                "assertions: {max_error_rate: 0.0, expect_status: [200, 201]}\n"
                "invariants:\n  - name: uma cobrança por pedido\n    http: GET {SVC}/cobrancas\n"
                "    json_path: pedido.p-1.total\n    expect: 1\n")
        code, out = self.run_scn(self.scenario(body.replace("{PATH}", "/cobrar")), "--format", "markdown")
        self.assertEqual(code, 1, out)
        self.assertIn("invariante violada", out)
        self.assertIn("**VIOLADA**", out)
        self.svc.charges = 0
        code, out = self.run_scn(self.scenario(body.replace("{PATH}", "/cobrar-idem")), "--format", "markdown")
        self.assertEqual(code, 0, out)
        self.assertIn("| uma cobrança por pedido | 1 | = 1 | ok |", out)

    def test_unique_keys_with_client_retries(self):
        path = self.scenario('hypothesis: "10 POST com chaves distintas = 10 cobranças"\n'
                             "abort: {max_error_rate: 0.5}\n"
                             "load: {method: POST, path: /cobrar-idem, body: '{\"pedidoId\": \"p\"}', requests: 10,"
                             " concurrency: 5, idempotency_key: unique, retries: 2}\n"
                             "invariants:\n  - name: dez cobranças\n    http: GET {SVC}/cobrancas\n"
                             "    json_path: itens.0.total\n    expect_min: 10\n    expect_max: 10\n")
        code, out = self.run_scn(path)
        self.assertEqual(code, 0, out)

    def test_command_invariant_and_wiremock(self):
        py = shlex.quote(sys.executable)
        path = self.scenario('hypothesis: "com cotações em 503 o pedido fica em 1 cobrança"\n'
                             "abort: {max_error_rate: 0.5}\nhold_s: 0\n"
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping: {request: {method: POST, urlPath: /cotacoes}, response: {status: 503}}\n"
                             "invariants:\n  - name: comando\n"
                             f"    command: \"{py} -c 'print(1)'\"\n    expect: 1\n"
                             "  - name: comando falso\n"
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
        path = self.scenario('hypothesis: "falha segue ativa 0.6 s depois da carga"\nabort: {max_error_rate: 0.9}\n'
                             "hold_after_load_s: 0.6\n"
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping: {request: {method: POST, urlPath: /x}, response: {status: 503}}\n"
                             "load: {method: POST, path: /cobrancas, body: {a: 1}, requests: 1, concurrency: 1}\n"
                             "invariants:\n  - name: demora demais\n"
                             f"    command: \"{py} -c 'import time; time.sleep(5); print(1)'\"\n"
                             "    timeout_s: 0.5\n    expect: 1\n")
        start = time.perf_counter()
        code, out = self.run_scn(path, "--format", "json", "--skip-baseline")
        self.assertEqual(code, 1, out)
        self.assertGreaterEqual(time.perf_counter() - start, 1.1)      # 0.6 s segurando + 0.5 s de timeout
        self.assertIn("TimeoutExpired", json.loads(out)["invariants"][0]["error"])
        self.assertEqual(self.wm.mappings, {})
        bad = {"name": "x", "maturity": "L1", "target": "http://localhost:1", "hypothesis": "erro < 1%",
               "abort": {"max_error_rate": 0.5}, "hold_after_load_s": "muito",
               "invariants": [{"name": "i", "command": "x", "expect": 1, "timeout_s": "x"}]}
        probs = "\n".join(chaos.validate(bad))
        self.assertIn("hold_after_load_s precisa ser numérico", probs)
        self.assertIn("timeout_s precisa ser numérico", probs)

    def test_mapping_file_relative_to_scenario(self):
        write(os.path.join(self.tmp, "wiremock", "m.json"),
              json.dumps({"request": {"method": "GET", "url": "/x"}, "response": {"status": 500}}))
        path = self.scenario('hypothesis: "erro < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: wiremock\n    url: {WM}\n    mapping_file: wiremock/m.json\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.wm.calls[0][2]["response"]["status"], 500)

    def test_unique_key_is_reused_on_client_retry(self):
        path = self.scenario('hypothesis: "5 POST com retry = 5 cobranças"\nabort: {max_error_rate: 0.9}\n'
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
        self.assertEqual(len(set(keys)), 5)                       # uma chave por requisição lógica
        self.assertTrue(all(keys.count(k) == 2 for k in keys))    # reenviada igual no retry

    def test_wiremock_multi_mapping_file_with_ids(self):
        write(os.path.join(self.tmp, "wiremock", "mappings", "dois.json"), json.dumps({"mappings": [
            {"id": "aaaaaaaa-0000-0000-0000-000000000001", "request": {"method": "POST", "urlPath": "/c"},
             "response": {"status": 503}},
            {"request": {"method": "POST", "urlPath": "/c"}, "response": {"status": 200}}]}))
        path = self.scenario('hypothesis: "erro < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: wiremock\n    url: {WM}\n"
                             "    mapping_file: wiremock/mappings/dois.json\n"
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
                             "load: {method: GET, path: /frete, requests: 5, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        with mock.patch.object(chaos, "run_load", side_effect=RuntimeError("gerador explodiu")):
            code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("gerador explodiu", out)
        self.assertEqual(len(self.tp.created), 1)
        self.assertEqual(self.tp.removed, ["chaos-teste-0"])
        self.assertEqual(self.tp.active(), [])

    def test_toxic_removed_on_keyboard_interrupt(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /frete, requests: 5, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        with mock.patch.object(chaos, "run_load", side_effect=KeyboardInterrupt()):
            code, out = self.run_scn(path)
        self.assertEqual(code, 2, out)
        self.assertIn("Ctrl+C", out)
        self.assertEqual(self.tp.active(), [])

    def test_undo_in_reverse_order_and_injection_failure(self):
        path = self.scenario('hypothesis: "erro < 1%"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: toxic\n    proxy: frete\n    toxic: latency\n"
                             "    attributes: {latency: 1}\n  - type: proxy-down\n    proxy: frete\n"
                             "  - type: toxic\n    proxy: inexistente\n    toxic: latency\n"
                             f"invariants:\n  - name: ok\n    command: \"{shlex.quote(sys.executable)} -c 'print(0)'\"\n"
                             "    expect: 0\n")
        code, out = self.run_scn(path, "--no-load")
        self.assertEqual(code, 2, out)               # o 3º toxic falha ao injetar → erro, mas desfaz os dois
        self.assertEqual(self.tp.enabled_log, [False, True])
        self.assertEqual(self.tp.removed, ["chaos-teste-0"])
        self.assertTrue(self.tp.proxies["frete"]["enabled"])

    def test_undo_failure_is_reported(self):
        self.tp.fail_delete = True
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nabort: {max_error_rate: 0.5}\n' + LATENCY_FAULT +
                             "load: {method: GET, path: /frete, requests: 3, concurrency: 3}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        code, out = self.run_scn(path, "--format", "markdown")
        self.assertEqual(code, 2, out)
        self.assertIn("FALHA AO DESFAZER", out)
        self.assertIn("**NÃO**", out)

    def test_during_fault_with_delay(self):
        path = self.scenario('hypothesis: "p99 < 5000 ms"\nabort: {max_error_rate: 0.5}\n'
                             "faults:\n  - type: toxic\n    proxy: frete\n    toxic: latency\n"
                             "    attributes: {latency: 100}\n    when: during\n    delay_s: 0.05\n"
                             "load: {method: GET, path: /lento, requests: 12, concurrency: 2}\n"
                             "assertions: {max_p99_ms: 5000}\n")
        code, out = self.run_scn(path, "--format", "json")
        self.assertEqual(code, 0, out)
        rep = json.loads(out)
        self.assertEqual(len(self.tp.created), 1)
        self.assertEqual(self.tp.active(), [])
        self.assertGreater(rep["with_fault"]["max_ms"], 90)

    def test_chaos_monkey_enable_and_disable(self):
        path = self.scenario('hypothesis: "erro < 1%"\nabort: {max_error_rate: 0.5}\n'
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
        path = self.scenario('hypothesis: "erro < 1%"\nabort: {max_error_rate: 0.5}\n'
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
                             "load: {method: GET, path: /frete, requests: 5, concurrency: 1}\n"
                             "assertions: {max_p99_ms: 2000}\n")
        code, out = self.run_scn(path, "--dry-run", "--format", "markdown")
        self.assertEqual(code, 0, out)
        self.assertIn("## Plano", out)
        self.assertIn("/proxies/frete/toxics", out)
        self.assertIn("desfazer falha 1", out)
        self.assertEqual(self.tp.created, [])

    def test_markdown_report_and_output_file(self):
        path = self.scenario('hypothesis: "p99 < 2000 ms"\nsteady_state: {max_p99_ms: 120}\n'
                             "abort: {max_error_rate: 0.5}\n" + LATENCY_FAULT +
                             "load: {method: GET, path: /frete, requests: 5, concurrency: 5}\n"
                             "assertions: {max_p99_ms: 2000, max_error_rate: 0.01}\n")
        out_file = os.path.join(self.tmp, "rel.md")
        code, out = self.run_scn(path, "--format", "markdown", "--output", out_file)
        self.assertEqual(code, 0, out)
        md = read(out_file)
        for s in ("| Métrica | Antes (baseline) | Depois (com falha) | Limite (asserção) |", "## Falhas injetadas",
                  "## Veredito", "HIPÓTESE CONFIRMADA", "| p99 |"):
            self.assertIn(s, md)

    def test_invalid_scenario_run_is_exit_2(self):
        code, _ = self.run_scn(os.path.join(ASSETS, "flawed_scenario.yaml"))
        self.assertEqual(code, 2)
        code, _ = self.run_scn(os.path.join(ASSETS, "malformed_scenario.yaml"))
        self.assertEqual(code, 2)


class TestToxicCli(unittest.TestCase):
    def setUp(self):
        self.tp = FakeToxiproxy()

    def tearDown(self):
        self.tp.stop()

    def test_add_list_remove_reset(self):
        base = ["--toxiproxy", self.tp.url]
        code, out, _ = run(chaos.main, ["toxic", "add", *base, "--proxy", "frete", "--type", "latency",
                                        "--attr", "latency=500", "--name", "lento"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.tp.created[0]["attributes"], {"latency": 500})
        code, out, _ = run(chaos.main, ["toxic", "list", *base])
        self.assertIn("toxic lento: latency", out)
        code, _, _ = run(chaos.main, ["toxic", "remove", *base, "--proxy", "frete", "--name", "lento"])
        self.assertEqual(code, 0)
        self.assertEqual(self.tp.removed, ["lento"])
        code, _, _ = run(chaos.main, ["toxic", "reset", *base])
        self.assertEqual((code, self.tp.resets), (0, 1))
        code, _, err = run(chaos.main, ["toxic", "remove", *base, "--proxy", "frete", "--name", "nada"])
        self.assertEqual(code, 2)
        code, _, err = run(chaos.main, ["toxic", "list", "--toxiproxy", "http://toxi.exemplo.com:8474"])
        self.assertEqual(code, 2)
        self.assertIn("--allow-remote", err)


if __name__ == "__main__":
    unittest.main()
