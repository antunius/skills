"""Tests of the long-flow plan (flow_plan.py) and of the verdicts of `chaos.py flow`."""
from __future__ import annotations

import argparse
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import chaos  # noqa: E402
import flow_plan  # noqa: E402
import res_yaml  # noqa: E402

TEMPLATE = os.path.join(HERE, "..", "..", "templates", "flows", "kafka-consumer-many-steps.yaml")


def template():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return res_yaml.load(fh.read())


class FlowPlanTest(unittest.TestCase):
    def setUp(self):
        self.flow = template()

    def scenarios(self, level="essential"):
        return {s["name"].split("order-fulfillment-")[1]: s for s in flow_plan.expand(self.flow, level)}

    def problems(self, **change):
        flow = copy.deepcopy(self.flow)
        flow.update(change)
        return " | ".join(flow_plan.validate_flow(flow))

    def test_template_is_valid_and_every_scenario_too(self):
        self.assertEqual(flow_plan.validate_flow(self.flow), [])
        for level in ("essential", "full"):
            for name, scn in self.scenarios(level).items():
                self.assertEqual(chaos.validate(scn), [], name)
                self.assertEqual(chaos.guard(scn, False), [], name)

    def test_every_step_fails_and_the_flow_wide_scenarios_exist(self):
        names = list(self.scenarios())
        self.assertEqual(names[0], "00-baseline")
        for expected in ("01-order-error", "01-order-timeout", "02-charge-unavailable", "02-charge-response-lost",
                         "02-charge-error-in-body", "03-ledger-error", "04-points-unavailable", "05-complete-error",
                         "90-commit-error", "91-crash", "92-duplicate", "93-long-outage"):
            self.assertIn(expected, names)
        self.assertIn("02-charge-rejected", names)                  # critical step: failures of the full level
        self.assertNotIn("03-ledger-deadlock", names)
        full = self.scenarios("full")
        for expected in ("03-ledger-deadlock", "03-ledger-connection-killed", "95-deploy", "96-poison", "97-new-field"):
            self.assertIn(expected, full)

    def test_step_without_failure_needs_a_reason(self):
        steps = copy.deepcopy(self.flow["steps"])
        steps[2]["faults"] = []
        self.assertIn("no failure to inject", self.problems(steps=steps))
        steps[2].update(faults=None, skip="read only")
        del steps[2]["faults"]
        self.assertEqual(self.problems(steps=steps), "")
        self.flow["steps"] = steps
        self.assertNotIn("03-ledger-error", self.scenarios())
        text = flow_plan.coverage(self.flow, flow_plan.expand(self.flow), "essential")
        self.assertIn("4 of 5 steps", text)
        self.assertIn("NOT TESTED — read only", text)

    def test_problems(self):
        steps = copy.deepcopy(self.flow["steps"])
        steps[0]["effect"] = "select 1"
        steps[1]["store"] = "nope"
        steps[2]["faults"] = ["explode"]
        steps[4]["table"] = "orders; drop table x"
        text = self.problems(steps=steps)
        for expected in ("effect without {key}", "unknown store 'nope'", "unknown failure 'explode'", "invalid table name"):
            self.assertIn(expected, text)
        self.assertIn("failure_visible is required", self.problems(failure_visible=[]))
        self.assertIn("trigger without {key}", self.problems(trigger={"type": "kafka", "topic": "t", "value": "x"}))
        self.assertIn("not the last one", self.problems(crash={"container": "c", "after": "complete"}))

    def test_each_scenario_has_its_own_key(self):
        keys = [f["messages"][0]["key"] for s in flow_plan.expand(self.flow) for f in s["faults"] if f["type"] == "kafka-publish"]
        self.assertEqual(len(keys), len(set(keys)))
        self.flow["key"] = "number"
        value = [f for f in flow_plan.expand(self.flow)[0]["faults"] if f["type"] == "kafka-publish"][0]["messages"][0]["value"]
        self.assertRegex(value, r'"orderId": \d+,')

    def test_postgres_fault_hits_one_table_and_is_proven(self):
        scn = self.scenarios()["05-complete-error"]
        fault = scn["faults"][0]
        self.assertIn("on orders for each row when (new.status = ", fault["run"].replace("'\"'\"'", "'"))
        self.assertIn("drop trigger if exists chaos_fault on orders", fault["undo"])
        self.assertIn("chaos_hits", scn["fault_check"][0]["command"])
        commit = self.scenarios()["90-commit-error"]["faults"][0]["run"]
        self.assertIn("deferrable initially deferred", commit)
        self.assertIn("40P01", self.scenarios("full")["03-ledger-deadlock"]["faults"][0]["run"])

    def test_lost_response_and_crash(self):
        lost = self.scenarios()["02-charge-response-lost"]
        self.assertEqual((lost["faults"][0]["toxic"], lost["faults"][0]["stream"]), ("timeout", "downstream"))
        self.assertEqual(lost["fault_check"][0]["expect_min"], 1)
        crash = self.scenarios()["91-crash"]
        self.assertEqual([f["type"] for f in crash["faults"]], ["command", "kafka-publish", "docker"])
        self.assertIn("pg_sleep(15)", crash["faults"][0]["run"])      # holds the step after 'charge'

    def test_http_trigger(self):
        self.flow["trigger"] = {"type": "http", "path": "/orders", "body": {"id": "{key}"}}
        self.flow["failure_visible"] = []
        self.assertEqual(flow_plan.validate_flow(self.flow), [])
        scn = self.scenarios()["92-duplicate"]
        self.assertEqual(scn["load"]["requests"], 2)
        self.assertEqual(chaos.validate(scn), [])

    def test_publishing_step(self):
        self.flow["stores"]["events"] = {"kind": "kafka", "container": "chaos-kafka"}
        self.flow["steps"].append({"name": "publish", "store": "events"})
        self.assertIn("without a valid 'topic'", self.problems())
        self.flow["steps"][-1]["topic"] = "orders.completed"
        self.assertEqual(flow_plan.validate_flow(self.flow), [])
        scenarios = self.scenarios()
        scn = scenarios["06-publish-refused"]
        self.assertEqual(chaos.validate(scn), [])
        fault = scn["faults"][0]
        self.assertIn("--entity-name orders.completed --add-config max.message.bytes=1", fault["run"])
        self.assertIn("--entity-name orders.completed --delete-config max.message.bytes", fault["undo"])
        self.assertEqual(scn["fault_check"][0]["expect"], 0)
        self.assertIn("grep -cF order-fulfillment-06-publish-refused", scn["effects"][-1]["command"])
        self.assertIn("max.message.bytes", scenarios["93-long-outage"]["faults"][0]["run"])

    def test_crash_needs_a_step_that_can_be_held(self):
        self.flow["stores"]["events"] = {"kind": "kafka", "container": "chaos-kafka"}
        self.flow["steps"].insert(2, {"name": "publish", "store": "events", "topic": "t"})      # right after 'charge'
        self.assertIn("crash.after or use", self.problems())
        del self.flow["crash"]["after"]
        self.assertEqual(flow_plan.validate_flow(self.flow), [])
        self.assertIn("91-crash", self.scenarios())

    def test_unmatched_calls(self):
        body = b'{"requests": [{"method": "POST", "url": "/invoices?id=1"}, {"method": "POST", "url": "/invoices?id=2"}]}'
        out = io.StringIO()
        with mock.patch.object(chaos, "http_ok", return_value=body), redirect_stdout(out):
            self.assertEqual(chaos.main(["unmatched"]), 0)
        self.assertEqual(out.getvalue(), "POST /invoices\n")
        with mock.patch.object(chaos, "http_ok", side_effect=OSError("down")), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(chaos.main(["unmatched"]), 0)

    def test_yaml_round_trip_without_pyyaml(self):
        data = {"a": "it's \"quoted\": # não\\n", "b": [{"c": 1, "d": {"e": True}}, "x"], "f": 1.5, "g": "ação", "h": {}, "i": []}
        self.assertEqual(res_yaml._MiniParser(flow_plan.to_yaml(data)).parse(), data)
        for scn in flow_plan.expand(self.flow, "full"):
            self.assertEqual(res_yaml._MiniParser(flow_plan.to_yaml(scn)).parse(), scn)

    def test_expand_cli_replaces_only_its_own_files(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for name, first in (("order-fulfillment-99-old.yaml", f"{flow_plan.MARKER} from kafka-consumer-many-steps.yaml. Edit the flow, not this file.\n"),
                            ("order-fulfillment-mine.yaml", "# written by hand\n")):
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                fh.write(first)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(chaos.main(["flow", "expand", TEMPLATE, "--out", tmp]), 0)
        self.assertIn("5 of 5 steps", out.getvalue())
        files = os.listdir(tmp)
        self.assertNotIn("order-fulfillment-99-old.yaml", files)
        self.assertIn("order-fulfillment-mine.yaml", files)
        self.assertIn("order-fulfillment-00-baseline.yaml", files)


class FlowFormatDocTest(unittest.TestCase):
    """references/flow-format.md is read instead of the source: it has to name what the planner accepts."""

    def test_names_every_kind_failure_and_timing(self):
        with open(os.path.join(HERE, "..", "..", "references", "flow-format.md"), encoding="utf-8") as fh:
            doc = fh.read()
        words = set(flow_plan.KINDS) | set(flow_plan.timing({}))
        for table in (flow_plan.POSTGRES, flow_plan.HTTP, flow_plan.PROXY, flow_plan.KAFKA):
            words |= set(table["essential"] + table["full"])
        for word in sorted(words):
            self.assertRegex(doc, rf"(?<![\w-]){word}(?![\w-])")


class WireMockEffectsTest(unittest.TestCase):
    SPEC = {"url": "http://localhost:8089", "path": "/charges", "contains": "k1"}

    @staticmethod
    def event(body="k1", status=200, stub="ok", headers=None, path="/charges"):
        return {"request": {"method": "POST", "url": path, "body": body, "headers": headers or {}},
                "responseDefinition": {"status": status}, "stubMapping": {"name": stub}}

    def count(self, *events, **spec):
        return chaos.wiremock_effects(dict(self.SPEC, **spec), {"requests": list(events)})

    def test_counts_only_what_the_partner_applied(self):
        e = self.event
        self.assertEqual(self.count(e(), e(body="k2"), e(status=503), e(path="/other"), e(stub="chaos-fault-error-in-body")), 1)
        self.assertEqual(self.count(e(), e()), 2)
        key = {"idempotency-key": "a"}
        self.assertEqual(self.count(e(headers=key), e(headers=key)), 1)
        self.assertEqual(self.count(e(stub="chaos-fault-unavailable", status=503), e(), stub="chaos-fault-unavailable"), 1)


class ProofBetweenScenariosTest(unittest.TestCase):
    def test_scenarios_of_a_flow_do_not_spoil_the_proof_of_the_next(self):
        """The journal is kept between scenarios: hits of an earlier one count neither for nor against."""
        store = {"kind": "http", "wiremock": "http://localhost:1", "path": "/charges"}
        step = {"name": "charge", "store": "pay", "effect": {"command": "echo {key}"}}
        _, checks = flow_plan.step_fault({"stores": {"pay": store}}, step, "unavailable", "k")
        old, new = ({"id": i, "request": {"method": "POST", "url": "/charges"}, "stubMapping": {"name": "chaos-fault-unavailable"}}
                    for i in ("old", "new"))
        for kept, more, proven in (([old], [new], True), ([old], [], False), ([], [new], True), ([], [], False)):     # [] = cleared
            journal = [old]
            with mock.patch.object(chaos, "http_ok", side_effect=lambda *a, **k: json.dumps({"requests": journal}).encode()):
                before = chaos.read_symptom(checks[0])
                journal = kept + more
                self.assertEqual(chaos.check_symptom(checks[0], before)["ok"], proven)

    def test_undo_of_a_refused_topic_accepts_that_it_is_already_undone(self):
        run = flow_plan.refuse_topic({"container": "k"}, "t")["undo"]
        with tempfile.TemporaryDirectory() as tmp:
            for text, code, ok in (("Invalid config(s): max.message.bytes", 1, True), ("Connection refused", 1, False), ("Completed", 0, True)):
                with open(os.path.join(tmp, "docker"), "w", encoding="utf-8") as fh:
                    fh.write(f"#!/bin/sh\necho '{text}'\nexit {code}\n")
                os.chmod(os.path.join(tmp, "docker"), 0o755)
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
                self.assertEqual(subprocess.run(run, shell=True, env=env, capture_output=True).returncode == 0, ok, text)


class VerdictTest(unittest.TestCase):
    """run_scenario with check_invariant replaced: the check's name decides the value."""

    def run_flow(self, values, **extra):
        scn = {"name": "f", "hypothesis": "within 1 s each effect is applied 1 time", "maturity": "L2",
               "target": "http://localhost:1", "abort": {"max_error_rate": 1.0},
               "effects": [{"name": "a", "command": "x", "expect": 1}, {"name": "b", "command": "x", "expect": 1}],
               "failure_visible": [{"name": "dlt", "command": "x", "expect_min": 1, "final": True}],
               "success": {"name": "done", "command": "x", "expect_min": 1}}
        scn.update(extra)
        self.assertEqual(chaos.validate(scn), [])

        def check(inv, _seen=frozenset()):
            v = values.get(inv["name"], 0)
            err = "boom" if v is None else ""
            return {"name": inv["name"], "check": "x", "expected": chaos.expectation(inv), "value": v,
                    "ok": v is not None and chaos.compare(v, inv), "error": err}
        opts = argparse.Namespace(allow_remote=False, dry_run=False, no_load=False, skip_baseline=False)
        with mock.patch.object(chaos, "check_invariant", check), mock.patch.object(chaos.time, "sleep"):
            rep = chaos.run_scenario(scn, opts)
        chaos.render_report(rep, "text")
        return rep, chaos.render_report(rep, "markdown")

    def verdict(self, values, **extra):
        rep, _ = self.run_flow(values, **extra)
        return rep.verdict, rep.exit_code

    def test_verdict_table(self):
        self.assertEqual(self.verdict({"a": 1, "b": 1, "done": 1}), ("confirmed", 0))
        self.assertEqual(self.verdict({"a": 1, "b": 0, "dlt": 1}), ("refuted", 1))
        self.assertEqual(self.verdict({"a": 1, "b": 0}), ("silent-success", 1))
        self.assertEqual(self.verdict({"a": 1, "b": 0, "dlt": 1, "done": 1}), ("silent-success", 1))
        self.assertEqual(self.verdict({"a": 2, "b": 1, "done": 1}), ("refuted", 1))

    def test_unproven_fault_and_unverified_effect(self):
        check = [{"name": "hit", "command": "x", "expect_min": 1}]
        self.assertEqual(self.verdict({"a": 1, "b": 1, "hit": 0}, fault_check=check), ("inconclusive", 2))
        self.assertEqual(self.verdict({"a": 1, "b": 1, "hit": 1}, fault_check=check), ("inconclusive", 2))      # true before too
        check[0]["holds_before"] = True
        self.assertEqual(self.verdict({"a": 1, "b": 1, "hit": 1}, fault_check=check), ("confirmed", 0))
        rep, md = self.run_flow({"a": 1, "b": None})
        self.assertEqual(rep.verdict, "refuted")
        self.assertIn("effect 'b' not verified: boom", md)          # test.sh turns it into INCONCLUSIVE
        rep, _ = self.run_flow({"a": 1, "b": 0, "dlt": None})
        self.assertIn("failure_visible 'dlt' not verified: boom", rep.reasons)

    def test_accessory_and_all_or_nothing(self):
        effects = [{"name": "a", "command": "x", "expect": 1}, {"name": "mail", "command": "x", "expect": 1, "accessory": True}]
        rep, md = self.run_flow({"a": 1, "mail": 0}, effects=effects)
        self.assertEqual(rep.verdict, "confirmed")
        self.assertIn("accessory step not applied: mail", md)
        self.assertEqual(self.verdict({"dlt": 1}, outcome="all-or-nothing"), ("confirmed", 0))
        self.assertEqual(self.verdict({"dlt": 1, "a": 1}, outcome="all-or-nothing"), ("refuted", 1))
        self.assertEqual(self.verdict({}, outcome="all-or-nothing"), ("silent-success", 1))

    def test_nothing_applied_is_told_apart_from_a_partial_flow(self):
        self.assertIn("nothing was left halfway", self.run_flow({"dlt": 1})[1])
        self.assertIn("effect missing: 'b'", self.run_flow({"a": 1, "dlt": 1})[1])

    def test_not_settled_is_reported(self):
        self.assertFalse(self.run_flow({"a": 1, "b": 0})[0].settled)
        self.assertTrue(self.run_flow({"a": 1, "b": 0, "dlt": 1})[0].settled)
        self.assertIn("- not settled", self.run_flow({"a": 0})[1])


if __name__ == "__main__":
    unittest.main()
