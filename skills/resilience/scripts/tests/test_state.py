"""Tests of the registry (state.py) on copies of assets/sample_repo."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import state  # noqa: E402

SRC = "src/main/java/com/example/store/"
ORDER, PAYMENT, SHIPMENT = "OrderController.create", "PaymentListener.on", "ShipmentListener.on"


class StateTest(unittest.TestCase):
    def setUp(self):
        self.repo = os.path.join(tempfile.mkdtemp(), "repo")
        self.addCleanup(shutil.rmtree, os.path.dirname(self.repo))
        shutil.copytree(os.path.join(HERE, "..", "assets", "sample_repo"), self.repo)
        os.remove(os.path.join(self.repo, SRC, "BillingJob.java"))    # one entry less to account for

    def run_cmd(self, cmd, *args, code=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            got = state.main([cmd, self.repo, *args])
        if code is not None:
            self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def write(self, rel, text=""):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def edit(self, rel, old, new):
        path = os.path.join(self.repo, rel)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(old, text)
        self.write(rel, text.replace(old, new))

    def saved(self):
        """First run: one scenario for the order, one flow for the payment, the shipment left out with a reason."""
        self.write("resilience/scenarios/duplicate.yaml")
        self.write("resilience/flows/payment.yaml")
        self.run_cmd("register", "--test", "resilience/scenarios/duplicate.yaml", "--covers", ORDER, "--finding", "R1", code=0)
        self.run_cmd("register", "--test", "resilience/flows/payment.yaml", "--covers", PAYMENT, code=0)
        self.run_cmd("save", "--skip", "Shipment*=medium: visible and nothing applied", "--skip", ORDER + "=flow later", code=0)

    def state(self):
        with open(os.path.join(self.repo, "resilience", "state.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_first_run_and_project_without_registry(self):
        self.assertIn("FIRST RUN", self.run_cmd("status", code=1))
        self.write("resilience/scenarios/duplicate.yaml")
        self.write("src/test/java/com/example/store/resilience/OrderTest.java", "class OrderTest { @Test void a() {} }")
        text = self.run_cmd("status", code=1)
        self.assertIn("NO REGISTRY", text)
        self.assertIn("resilience/scenarios/duplicate.yaml", text)
        self.assertIn("resilience/OrderTest.java", text)
        self.assertNotIn("IgnoredTest", text)

    def test_nothing_changed_is_short(self):
        self.saved()
        text = self.run_cmd("status", code=0)
        self.assertIn("NO CHANGES", text)
        self.assertLess(len(text), 1024)

    def test_moved_lines_and_comments_are_not_a_change(self):
        self.saved()
        self.edit(SRC + "OrderService.java", "package com.example.store;", "// a comment\n\n\npackage com.example.store;\n\n/* http://x */\n")
        self.run_cmd("status", code=0)
        self.assertNotEqual(state.code_digest('a("x y")'), state.code_digest('a("xy")'))
        self.assertNotEqual(state.code_digest('u = "http://a";'), state.code_digest('u = "http://b";'))
        self.assertEqual(state.code_digest("int  a = 1 ; // b"), state.code_digest("int a=1;"))
        self.assertNotEqual(state.code_digest("return a"), state.code_digest("returna"))

    def test_new_call_changes_the_entry(self):
        self.saved()
        self.edit(SRC + "OrderService.java", "Order order = orders.save(Order.from(cmd));", "Order order = orders.save(Order.from(cmd));\n        customers.save(null);")
        text = self.run_cmd("status", code=1)
        self.assertRegex(text, r"CHANGED[\s\S]*\+ database write CustomerRepository\.save")
        reads = next(ln for ln in text.splitlines() if "read only:" in ln)
        self.assertIn("OrderService.java", reads)
        self.assertNotIn("PaymentListener", reads)
        self.assertNotIn("TOUCHED", text)

    def test_changed_fact(self):
        self.saved()
        data = self.state()
        data["entries"][ORDER]["facts"][0] = data["entries"][ORDER]["facts"][0].replace("timeout: missing", "timeout: configured")
        self.write("resilience/state.json", json.dumps(data))
        text = self.run_cmd("status", code=1)
        self.assertIn("CHANGED", text)
        self.assertIn(f"{ORDER} → resilience/scenarios/duplicate.yaml", text)
        self.assertRegex(text, r"- .*timeout: configured[\s\S]*\+ .*timeout: missing")
        self.assertIn("changed since the last save", self.run_cmd("save", code=1))
        self.run_cmd("save", "--reviewed", ORDER, code=0)
        self.run_cmd("status", code=0)

    def test_touched_file_names_the_entry(self):
        self.saved()
        self.edit(SRC + "OrderService.java", "class OrderService {", "class OrderService {\n    private int limit = 3;\n")
        text = self.run_cmd("status", code=1)
        self.assertIn("TOUCHED", text)
        self.assertRegex(text, r"OrderService\.java → .*OrderController\.create")
        self.assertNotIn("CHANGED", text)
        self.run_cmd("save", code=0)

    def test_new_entry_needs_a_test_or_a_reason(self):
        self.saved()
        self.write(SRC + "RefundController.java", """package com.example.store;
@RestController class RefundController {
    private final OrderRepository orders;
    @PostMapping("/refunds") public void refund(@RequestBody Order o) { orders.save(o); }
}""")
        self.assertIn("RefundController.refund [PostMapping]", self.run_cmd("status", code=1))
        self.assertIn("RefundController.refund: no test", self.run_cmd("save", code=1))
        self.assertIn("'ENTRY=reason'", self.run_cmd("save", "--skip", "Refund*", code=2))
        self.run_cmd("save", "--skip", "Refund*=low", code=0)
        self.run_cmd("status", code=0)

    def test_several_effects_need_a_flow(self):
        self.saved()
        self.assertEqual(self.state()["entries"][ORDER]["no_flow"], "flow later")
        self.write(SRC + "RefundController.java", """package com.example.store;
@RestController class RefundController {
    private final OrderRepository orders; private final RestTemplate rest;
    @PostMapping("/refunds") public void refund(@RequestBody Order o) { rest.postForObject("http://pay/refunds", o, String.class); orders.save(o); }
}""")
        entry = "RefundController.refund"
        self.assertRegex(self.run_cmd("status", code=1), r"2 effects that do not all commit together \(.*OrderRepository\.save\): needs a flow in resilience/flows/")
        self.write("resilience/scenarios/refund-twice.yaml")
        self.run_cmd("register", "--test", "resilience/scenarios/refund-twice.yaml", "--covers", entry, code=0)
        self.assertIn(entry + ": 2 effects that do not all commit together and no flow test", self.run_cmd("save", code=1))
        self.write("resilience/flows/refund.yaml")
        self.run_cmd("register", "--test", "resilience/flows/refund.yaml", "--covers", entry, code=0)
        self.assertNotIn("needs a flow", self.run_cmd("status", code=1))
        self.run_cmd("save", code=0)
        self.run_cmd("status", code=0)

    def test_registry_from_before_the_flow_rule_still_saves(self):
        self.saved()
        state_ = self.state()
        for e in state_["entries"].values():
            e.pop("steps", None), e.pop("no_flow", None)
        self.write("resilience/state.json", json.dumps(state_))
        self.run_cmd("status", code=0)
        self.run_cmd("save", code=0)

    CONFIG = "src/main/resources/application.yml"
    MONGO_URI = "mongodb://localhost:27017/store"

    def test_known_warning_is_not_a_change(self):
        self.edit(self.CONFIG, self.MONGO_URI, "${MONGO_URI}")
        self.saved()
        self.assertTrue(any("MongoDB timeout not verified" in w for w in self.state()["warnings"]))
        self.assertIn("NO CHANGES", self.run_cmd("status", code=0))

    def test_new_warning_is_shown_until_saved(self):
        self.saved()
        self.edit(self.CONFIG, self.MONGO_URI, "${MONGO_URI}")
        text = self.run_cmd("status", code=1)
        self.assertIn("NEW WARNINGS", text)
        self.assertIn("MongoDB timeout not verified", text)
        self.run_cmd("save", code=0)
        self.write("src/main/resources/application-prod.yml", "a: [")      # another one: the first is not repeated
        text = self.run_cmd("status", code=1)
        self.assertIn("application-prod.yml", text)
        self.assertNotIn("MongoDB timeout", text)

    def test_registry_without_warnings_shows_all_until_saved(self):
        self.edit(self.CONFIG, self.MONGO_URI, "${MONGO_URI}")
        self.saved()
        state_ = self.state()
        del state_["warnings"]
        self.write("resilience/state.json", json.dumps(state_))
        text = self.run_cmd("status", code=1)
        self.assertNotIn("NO REGISTRY", text)
        self.assertIn("MongoDB timeout not verified", text)
        self.run_cmd("save", code=0)
        self.assertIn("NO CHANGES", self.run_cmd("status", code=0))

    def test_java_test_outside_the_package_is_pointed_out(self):
        for folder, noted in (("", True), ("resilience/", False)):
            test = f"src/test/java/com/example/store/{folder}OrderTest.java"
            self.write(test, "class OrderTest { @Test void t() {} }")
            text = self.run_cmd("register", "--test", test, "--covers", ORDER, code=0)
            self.assertEqual("note:" in text, noted)

    def test_renamed_entry_keeps_its_test(self):
        self.saved()
        self.edit(SRC + "OrderController.java", " create(", " place(")
        text = self.run_cmd("status", code=1)
        self.assertIn(f"{ORDER} → OrderController.place", text)
        self.assertNotIn("OBSOLETE", text)
        self.run_cmd("save", code=0)
        self.assertEqual(self.state()["tests"]["resilience/scenarios/duplicate.yaml"]["covers"], ["OrderController.place"])

    def test_removed_entry_makes_the_test_obsolete_until_confirmed(self):
        self.saved()
        os.remove(os.path.join(self.repo, SRC + "PaymentListener.java"))
        self.assertRegex(self.run_cmd("status", code=1), r"OBSOLETE[\s\S]*flows/payment\.yaml")
        self.assertIn("waiting for the person", self.run_cmd("save", code=0))
        self.assertIn("flows/payment.yaml", self.run_cmd("status", code=1))           # it does not go quiet
        self.assertTrue(os.path.exists(os.path.join(self.repo, "resilience/flows/payment.yaml")))
        self.assertIn("still there", self.run_cmd("forget", "--test", "resilience/flows/payment.yaml", code=0))
        os.remove(os.path.join(self.repo, "resilience/flows/payment.yaml"))
        self.run_cmd("status", code=0)

    def test_deleted_test_file(self):
        self.saved()
        os.remove(os.path.join(self.repo, "resilience/scenarios/duplicate.yaml"))
        self.assertIn("MISSING FILE", self.run_cmd("status", code=1))
        self.assertIn(f"{ORDER}: no test", self.run_cmd("save", code=1))

    def test_unreadable_registry_is_kept(self):
        for text in ("{broken", '{"version": 99}', '{"version": 1}', "[]"):
            self.write("resilience/state.json", text)
            out = self.run_cmd("status", code=1)
            self.assertIn("warning", out)
            self.assertIn("NO REGISTRY", out)
            with open(os.path.join(self.repo, "resilience/state.json"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), text)
        self.saved()
        self.assertTrue(os.path.exists(os.path.join(self.repo, "resilience/state.json.bad")))

    def test_register_and_forget_refuse_mistakes(self):
        self.write("resilience/scenarios/a.yaml")
        self.assertIn("unknown entry point", self.run_cmd("register", "--test", "resilience/scenarios/a.yaml", "--covers", "Nope.x", code=2))
        self.assertIn("not found", self.run_cmd("register", "--test", "resilience/scenarios/b.yaml", "--covers", ORDER, code=2))
        self.assertIn("outside", self.run_cmd("register", "--test", "../x.yaml", "--covers", ORDER, code=2))
        self.run_cmd("forget", "--test", "resilience/scenarios/a.yaml", code=2)

    def test_environment_and_runner(self):
        self.write("resilience/bin/chaos.py", "old copy")
        self.saved()
        self.run_cmd("status", code=0)                             # different, but already known
        self.edit("pom.xml", "</project>", "<!-- x --></project>")
        self.assertRegex(self.run_cmd("status", code=1), r"ENVIRONMENT[\s\S]*pom\.xml")
        self.run_cmd("save", code=0)
        data = self.state()
        data["copied"]["bin/chaos.py"] = {"project": "older", "skill": "older"}
        self.write("resilience/state.json", json.dumps(data))
        self.assertIn("merge by hand", self.run_cmd("status", code=1))
        h = state.digest("old copy")
        data["copied"]["bin/chaos.py"] = {"project": h, "skill": h}
        self.write("resilience/state.json", json.dumps(data))
        self.assertIn("copy it over", self.run_cmd("status", code=1))

    def test_topics_and_stubs(self):
        self.write("resilience/topics.txt", "payments 3\npayments.dlt 3\nforgotten 1\n")
        self.write("resilience/wiremock/mappings/ok/old.json", json.dumps({"request": {"method": "POST", "urlPath": "/legacyInvoices"}}))
        self.write(SRC + "Extra.java", """package com.example.store;
class Extra { @KafkaListener(topics = {"payments", "refunds"}) void on(String m) { } }""")
        self.saved()
        text = self.run_cmd("status", code=1)
        self.assertRegex(text, r"TOPICS[\s\S]*refunds")
        self.assertIn("topics.txt: forgotten", text)
        self.assertNotIn("topics.txt: payments", text)
        self.assertIn("old.json: POST /legacyInvoices", text)

    def test_results_show_only_what_is_different(self):
        self.saved()
        self.assertIn("no run recorded", self.run_cmd("results", code=2))
        row = "{}\t{}\tresilience/results/r.md\t2026-12-27 10:00\n".format
        self.write("resilience/results/last.tsv", row("duplicate", "REFUTED") + row("payment/payment-00-baseline", "HELD"))
        self.assertIn("never ran → REFUTED", self.run_cmd("results", code=1))
        self.run_cmd("save", code=0)
        self.assertIn("NO NEW RUN", self.run_cmd("results", code=1))
        self.write("resilience/results/last.tsv", (row("duplicate", "REFUTED") + row("payment/payment-00-baseline", "HELD")).replace("10:00", "11:00"))
        self.assertIn("2 the same", self.run_cmd("results", code=0))
        self.write("resilience/results/last.tsv", row("duplicate", "HELD"))
        text = self.run_cmd("results", code=1)
        self.assertIn("REFUTED → HELD", text)
        self.assertRegex(text, r"NOT IN THIS RUN[\s\S]*payment\.yaml")
        self.write("resilience/results/last.tsv", row("duplicate", "INCONCLUSIVE") + row("payment/payment-00-baseline", "HELD"))
        self.assertIn("PROVED NOTHING", self.run_cmd("results", code=1))

    def test_long_list_is_cut_and_says_so(self):
        self.saved()
        for i in range(20):
            self.write(f"resilience/scenarios/s{i}.yaml")
        self.assertIn("and 5 more", self.run_cmd("status", code=1))
        self.assertNotIn("more (", self.run_cmd("status", "--limit", "0", code=1))


if __name__ == "__main__":
    unittest.main()
