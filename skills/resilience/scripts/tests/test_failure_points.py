"""Tests for the inventory of external calls (--failure-points) and for the rules about hidden errors."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import failure_points  # noqa: E402
import scan_risks  # noqa: E402

ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
STOCK = """@Component class StockClient { private final RestTemplate rest;
    void reserve(String id) { rest.postForObject("/reserve", id, String.class); } }"""
PAYMENT = """@Component class PaymentClient { private final RestTemplate rest;
    boolean charge(String id) {
        try { rest.postForObject("/charge", id, String.class); return true; }
        catch (Exception e) { log.error("will retry later, pending", e); return false; } } }"""
ORDERS = "interface OrderRepository extends JpaRepository<Order, String> {}"
FIELDS = "private final StockClient stock; private final PaymentClient payment; private final OrderRepository orders;"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def src(self, name, text, folder="java"):
        path = os.path.join(self.tmp, "src/main", folder, "x", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def conf(self, text):
        path = os.path.join(self.tmp, "src/main/resources/application.yml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def shop(self):
        self.src("StockClient.java", STOCK)
        self.src("PaymentClient.java", PAYMENT)
        self.src("OrderRepository.java", ORDERS)

    def inventory(self):
        scanner = scan_risks.Scanner(self.tmp)
        scanner.scan()
        return failure_points.collect(scanner)

    def points(self, body, entry='@PostMapping("/x")', fields=FIELDS):
        """Calls reached from one entry point with this body."""
        self.src("Entry.java", "class Entry { %s %s void go(String id) { %s } }" % (fields, entry, body))
        flows = [f for f in self.inventory().flows if f.entry == "Entry.go"]
        return flows[0].points if flows else []

    def rules(self, *prefix):
        return [(f.id, f.severity) for f in scan_risks.scan(self.tmp)[0] if f.id in prefix]


class TestRecognition(Base):
    CALLS = [
        ("RestTemplate", "getForObject(\"/a\", A.class)", "http", "read"),
        ("RestTemplate", "exchange(\"/a\", HttpMethod.DELETE, e, A.class)", "http", "write"),
        ("RestClient", "get().uri(\"/a\").retrieve().body(A.class)", "http", "read"),
        ("WebClient", "post().uri(\"/a\").retrieve().bodyToMono(A.class).block()", "http", "write"),
        ("HttpClient", "send(req, BodyHandlers.ofString())", "http", "unknown"),
        ("OrderRepository", "findById(id)", "database", "read"),
        ("OrderRepository", "save(o)", "database", "write"),
        ("JdbcTemplate", "queryForObject(\"select 1\", Integer.class)", "database", "read"),
        ("JdbcTemplate", "update(\"delete\")", "database", "write"),
        ("EntityManager", "createQuery(\"update x\").executeUpdate()", "database", "write"),
        ("StringRedisTemplate", "opsForValue().get(id)", "redis", "read"),
        ("StringRedisTemplate", "opsForValue().set(id, id)", "redis", "write"),
        ("S3Client", "getObject(r)", "s3", "read"),
        ("StockGrpc.StockBlockingStub", "available(id)", "grpc", "unknown"),
        ("ElasticsearchClient", "search(q, A.class)", "elasticsearch", "read"),
        ("KafkaTemplate<String, String>", "send(\"t\", id)", "messaging", "write"),
        ("JmsTemplate", "convertAndSend(\"q\", id)", "messaging", "write"),
        ("JavaMailSender", "send(m)", "mail", "write"),
        ("LdapTemplate", "search(a, b, c)", "ldap", "read"),
        ("SecretsManagerClient", "getSecretValue(r)", "secrets", "read"),
        ("PartnerGateway", "lookup(id)", "possible", "unknown"),
        ("InvoiceGateway", "issue(id)", "possible", "write"),
        ("StoreGateway", "isOpen(id)", "possible", "read"),
        ("AcmeApi", "sendIt(id)", "possible", "write"),
    ]

    def test_each_kind_of_call(self):
        self.src("OrderRepository.java", ORDERS)
        for typ, call, kind, op in self.CALLS:
            with self.subTest(typ=typ, call=call):
                got = self.points(f"dep.{call};", fields=f"private final {typ} dep;")
                self.assertEqual([(p.kind, p.operation) for p in got], [(kind, op)])

    def test_what_is_not_an_external_call(self):
        for typ, call in (("TransactionTemplate", "execute(s -> null)"), ("RetryTemplate", "execute(c -> 1)"),
                          ("ObjectMapper", "readValue(id, A.class)"), ("RestTemplate", "setInterceptors(x)"),
                          ("OrderMapper", "map(id)"), ("WebClient", "mutate()")):
            with self.subTest(typ=typ):
                self.assertEqual(self.points(f"dep.{call};", fields=f"private final {typ} dep;"), [])

    def test_files_and_cache_annotation(self):
        self.assertEqual([(p.kind, p.operation) for p in self.points('Files.writeString(Path.of("/a"), id);')], [("file", "write")])
        self.src("Catalog.java", """class Catalog { private final RestTemplate rest;
            @Cacheable("c") Item find(String id) { return rest.getForObject("/i", Item.class); } }""")
        self.conf("spring:\n  data:\n    redis:\n      host: r\n")
        got = self.points("catalog.find(id);", fields="private final Catalog catalog;")
        self.assertEqual([(p.kind, p.operation) for p in got], [("cache", "read"), ("http", "read")])

    def test_feign_reads_and_writes(self):
        self.src("Tax.java", """@FeignClient(name = "tax") interface Tax {
            @GetMapping("/t") T rate(String id); @PostMapping("/t") void declare(String id); }""")
        got = self.points("tax.rate(id); tax.declare(id);", fields="private final Tax tax;")
        self.assertEqual([(p.kind, p.operation) for p in got], [("http", "read"), ("http", "write")])

    def test_field_without_a_visible_type(self):
        self.assertEqual([p.kind for p in self.points("restTemplate.getForObject(u, A.class);", fields="")], ["http"])

    def test_kotlin(self):
        self.src("E.kt", """@RestController
class E(private val rest: RestTemplate, private val repo: ItemRepository) {
    @GetMapping("/x")
    fun go(id: String): Item {
        val item = rest.getForObject("/i", Item::class.java)
        repo.save(item)
        return item
    }
}""", "kotlin")
        flow = self.inventory().flows[0]
        self.assertEqual([(p.kind, p.operation) for p in flow.points], [("http", "read"), ("database", "write")])


class TestEntryPoints(Base):
    def test_every_kind_of_entry_point(self):
        self.shop()
        for entry in ('@GetMapping("/x")', '@RequestMapping("/x")', '@KafkaListener(topics = "t")', "@Scheduled(fixedDelay = 1)",
                      "@PostConstruct", "@JmsListener(destination = \"q\")", "@EventListener(ApplicationReadyEvent.class)"):
            with self.subTest(entry=entry):
                self.assertEqual(len(self.points("stock.reserve(id);", entry)), 1)

    def test_runner_and_controller_with_mapping_in_the_interface(self):
        self.shop()
        self.src("Boot.java", "class Boot implements CommandLineRunner { private final StockClient stock; public void run(String... a) { stock.reserve(a[0]); } }")
        self.src("Api.java", "@RestController class Api implements OrdersApi { private final StockClient stock; @Override public void create(String a) { stock.reserve(a); } }")
        self.assertEqual(sorted((f.entry, f.trigger) for f in self.inventory().flows),
                         [("Api.create", "endpoint"), ("Boot.run", "startup")])

    def test_call_that_no_entry_point_reaches_is_still_listed(self):
        self.shop()
        self.src("Lost.java", "class Lost { private final StockClient stock; void x(String id) { stock.reserve(id); } }")
        inv = self.inventory()
        self.assertEqual(inv.flows, [])
        self.assertIn("StockClient.java", " ".join(p.file for p in inv.unreached))

    def test_event_listener_is_part_of_the_publisher_flow(self):
        self.shop()
        self.src("H.java", "class H { private final StockClient stock; @EventListener void on(Placed e) { stock.reserve(e.id()); } }")
        got = self.points("orders.save(o); publisher.publishEvent(new Placed(id));")
        self.assertEqual([p.kind for p in got], ["database", "http"])
        self.assertEqual([f.entry for f in self.inventory().flows], ["Entry.go"])


class TestInheritance(Base):
    """Shapes found in real projects."""

    def test_repository_behind_a_getter_in_a_base_class(self):
        self.src("Crud.kt", """abstract class Crud<T> {
    abstract fun getRepository(): JpaRepository<T, Long>
    fun create(t: T): T {
        return getRepository().save(t)
    }
}""", "kotlin")
        self.src("ItemService.kt", "class ItemService(private val r: ItemRepository) : Crud<Item>() {\n    override fun getRepository() = r\n}", "kotlin")
        got = self.points("itemService.create(i);", fields="private final ItemService itemService;")
        self.assertEqual([(p.kind, p.operation) for p in got], [("database", "write")])

    def test_step_implemented_in_a_subclass(self):
        self.shop()
        self.src("Base1.java", "abstract class Base1 { void run(String id) { doRun(id); } abstract void doRun(String id); }")
        self.src("Sub1.java", "class Sub1 extends Base1 { private final StockClient stock; void doRun(String id) { stock.reserve(id); } }")
        self.assertEqual(len(self.points("sub.run(id);", fields="private final Sub1 sub;")), 1)

    def test_helper_that_only_logs_is_not_handling(self):
        self.shop()
        code = """class Pub { private final KafkaTemplate<String, String> kafka;
            void publish(String id) { try { kafka.send("t", id).whenComplete((r, ex) -> { if (ex != null) { publishFailed(id, ex); } }); }
                catch (RuntimeException ex) { publishFailed(id, ex); } }
            void publishFailed(String id, Throwable ex) { %s } }"""
        for helper, end in (('log.atError().setMessage("pending retry").setCause(ex).log();', "background"), ("outbox.save(id);", "recorded")):
            self.src("Pub.java", code % helper)
            got = self.points("pub.publish(id);", fields="private final Pub pub;")
            self.assertEqual(got[0].error, end)

    def test_value_replaced_in_the_catch(self):
        self.shop()
        got = self.points('Object r = null; try { stock.reserve(id); } catch (Exception e) { log.warn("x"); r = Map.of("a", 1); }')
        self.assertEqual(got[0].error, "default")


class TestFacts(Base):
    def setUp(self):
        super().setUp()
        self.shop()

    def ends(self, body, entry='@PostMapping("/x")', **kw):
        return [p.error for p in self.points(body, entry, **kw)]

    def test_where_the_error_ends_by_entry_point(self):
        for entry, end in (('@PostMapping("/x")', "caller"), ('@KafkaListener(topics = "t")', "redelivery"),
                           ("@Scheduled(fixedDelay = 1)", "logged"), ("@PostConstruct", "startup")):
            self.assertEqual(self.ends("stock.reserve(id);", entry), [end])

    def test_ignored_and_checked_results(self):
        self.assertEqual(self.ends("payment.charge(id);"), ["ignored"])
        self.assertEqual(self.ends("boolean ok = payment.charge(id); orders.save(o);"), ["ignored", "caller"])
        self.assertEqual(self.ends("if (!payment.charge(id)) { throw new Declined(); }"), ["default"])
        self.assertEqual(self.ends("boolean ok = payment.charge(id); if (!ok) throw new Declined();"), ["default"])

    def test_catch(self):
        for catch, end in (("log.error(\"x\", e);", "swallowed"), ("return;", "swallowed"), ("throw new X(e);", "caller"),
                           ("order.setStatus(PENDING);", "recorded"), ("// pending (retry)\n", "swallowed"), ("log.warn(\"will retry\");", "swallowed")):
            with self.subTest(catch=catch):
                self.assertEqual(self.ends("try { stock.reserve(id); } catch (Exception e) { %s }" % catch), [end])
        self.assertEqual(self.ends("try { stock.reserve(id); } catch (InterruptedException e) { log.info(e); }"), ["caller"])

    def test_background(self):
        for body in ("CompletableFuture.runAsync(() -> stock.reserve(id));", "executor.submit(() -> stock.reserve(id));",
                     "new Thread(() -> stock.reserve(id)).start();"):
            self.assertEqual(self.ends(body), ["background"], body)
        for body in ("CompletableFuture.runAsync(() -> stock.reserve(id)).join();",
                     "var f = CompletableFuture.runAsync(() -> stock.reserve(id)); f.join();",
                     "CompletableFuture.allOf(CompletableFuture.runAsync(() -> stock.reserve(id))).join();"):
            self.assertEqual(self.ends(body), ["caller"], body)
        self.src("Bg.java", "class Bg { private final StockClient stock; @Async public void go(String id) { stock.reserve(id); } }")
        self.assertEqual(self.ends("bg.go(id);", fields="private final Bg bg;"), ["background"])

    def test_reactive(self):
        web = "private final WebClient web;"
        call = "web.post().uri(u).retrieve().bodyToMono(A.class)"
        self.assertEqual(self.ends(call + ".onErrorResume(e -> Mono.empty()).block();", fields=web), ["swallowed"])
        self.assertEqual(self.ends(call + ".onErrorResume(e -> Mono.error(new X(e))).block();", fields=web), ["caller"])
        self.assertEqual(self.ends(call + ".subscribe();", fields=web), ["background"])
        self.assertEqual(self.ends(call + ".block();", fields=web), ["caller"])

    def test_already_done(self):
        got = self.points("stock.reserve(id); orders.findById(id); payment.charge(id); orders.save(o);")
        self.assertEqual([len(p.done) for p in got], [0, 1, 1, 2])

    def test_argument_runs_before_the_call_and_branches_do_not_mix(self):
        got = self.points("orders.save(convert(stocks.getForObject(u, A.class)));",
                          fields="private final OrderRepository orders; private final RestTemplate stocks;")
        self.assertEqual([p.kind for p in got], ["http", "database"])
        got = self.points("if (a) { stock.reserve(id); } else { orders.save(o); }")
        self.assertEqual([len(p.done) for p in got], [0, 0])

    def test_handlers_accumulate_and_lambda_verbs_do_not_leak(self):
        for n in ("A", "B"):
            self.src(n + ".java", "class %s implements Step { private final StockClient stock; public void run(String id) { stock.reserve(id); } }" % n)
        self.src("Step.java", "interface Step { void run(String id); }")
        got = self.points("for (Step s : steps) { s.run(id); }", fields="private final List<Step> steps;")
        self.assertEqual([len(p.done) for p in got], [0, 1])
        got = self.points("orders.findAll().forEach(o -> { orders.save(o); });")
        self.assertEqual([p.operation for p in got], ["read", "write"])

    def test_rollback_takes_the_write_off_the_done_list(self):
        got = self.points("orders.save(o); stock.reserve(id);", '@Transactional @PostMapping("/x")')
        self.assertEqual((got[1].done, len(got[1].rolled_back)), ([], 1))
        self.assertIn("in a transaction", got[1].notes)

    def test_timeout(self):
        self.src("Cfg.java", "class Cfg { RestTemplate r() { return new RestTemplate(); } }")
        self.assertEqual([p.timeout for p in self.points("stock.reserve(id);")], ["missing"])
        self.conf("spring:\n  http:\n    client:\n      connect-timeout: 1s\n      read-timeout: 2s\n")
        self.assertEqual([p.timeout for p in self.points("stock.reserve(id);")], ["configured"])


class TestRules(Base):
    def setUp(self):
        super().setUp()
        self.shop()

    def entry(self, body, fields=FIELDS, ann=""):
        self.src("Entry.java", "class Entry { %s %s void go(String id) { %s } }" % (fields, ann, body))

    def test_ignored_failure_result(self):
        self.entry("payment.charge(id);")
        self.assertEqual(self.rules("RES-CONS-07"), [("RES-CONS-07", "high")])
        self.entry("if (!payment.charge(id)) throw new Declined();")
        self.assertEqual(self.rules("RES-CONS-07"), [])

    def test_error_lost_in_background(self):
        self.entry("CompletableFuture.runAsync(() -> stock.reserve(id));")
        self.assertEqual(self.rules("RES-CONS-08"), [("RES-CONS-08", "high")])
        self.entry("CompletableFuture.runAsync(() -> stock.reserve(id)).join();")
        self.assertEqual(self.rules("RES-CONS-08"), [])
        self.entry("stock.reserve(id);", ann="@Async public")
        self.assertEqual(self.rules("RES-CONS-08"), [("RES-CONS-08", "high")])
        self.entry("mail.send(m);", fields="private final JavaMailSender mail;", ann="@Async public")
        self.assertEqual(self.rules("RES-CONS-08"), [("RES-CONS-08", "low")])

    def test_reactive_swallow(self):
        web = "private final WebClient web;"
        self.entry("web.post().uri(u).retrieve().bodyToMono(A.class).onErrorResume(e -> Mono.empty()).block();", web)
        self.assertEqual(self.rules("RES-CONS-05"), [("RES-CONS-05", "high")])
        self.entry("web.get().uri(u).retrieve().bodyToMono(A.class).onErrorResume(e -> Mono.empty()).block();", web)
        self.assertEqual(self.rules("RES-CONS-05"), [])

    def test_issue_and_checkout_are_writes(self):
        for call in ("issue(id)", "checkout(id)"):
            self.entry("try { gw.%s; } catch (Exception e) { log.error(e); }" % call, "private final InvoiceGateway gw;")
            self.assertEqual(self.rules("RES-CONS-05"), [("RES-CONS-05", "high")], call)

    def test_a_log_message_does_not_count_as_handling(self):
        self.entry('try { stock.reserve(id); } catch (Exception e) { log.error("failed, pending retry", e); }')
        self.assertEqual(self.rules("RES-CONS-05"), [("RES-CONS-05", "high")])


class TestOutput(Base):
    def test_cli_formats(self):
        self.shop()
        self.points("stock.reserve(id); payment.charge(id); orders.save(o);")
        for fmt in ("text", "markdown", "json"):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(scan_risks.main([self.tmp, "--failure-points", "--format", fmt]), 0)
            if fmt == "json":
                data = json.loads(out.getvalue())
                self.assertEqual([p["error"] for p in data["flows"][0]["points"]], ["caller", "ignored", "caller"])
            else:
                self.assertIn("nobody", out.getvalue())
                self.assertIn("Not followed", out.getvalue())

    def test_clean_repo_has_an_inventory_but_no_silent_write(self):
        scanner = scan_risks.Scanner(os.path.join(ASSETS, "clean_repo"))
        scanner.scan()
        inv = failure_points.collect(scanner)
        self.assertTrue(inv.flows)
        self.assertEqual([(f.entry, p.label, p.error) for f in inv.flows for p in f.points if p.silent and p.operation == "write"], [])


if __name__ == "__main__":
    unittest.main()
