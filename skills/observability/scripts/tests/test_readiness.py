import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import readiness  # noqa: E402

TEMPLATES = os.path.join(HERE, "..", "..", "templates")
TODAY = date.today()
FILLED = "# Runbook\n\n## What it means\n\n" + "Checkout fails for the customers and the error budget runs out in two days. " * 4


class TestReadiness(unittest.TestCase):
    """The project is made of the skill's own templates, which are complete but for the runbooks and the checks."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for f in ("slo.yaml", "alert-rules.yaml", "alert-rules.test.yaml", "critical-journeys.yaml", "critical-journeys.rules.yaml",
                  "critical-journeys.test.yaml", "grafana-dashboard.json"):
            shutil.copy(os.path.join(TEMPLATES, f), self.dir)
        project = readiness.lint_rules.load_project([self.dir])[0]
        for a in project.alerts:
            if a.annotations.get("runbook_url"):
                self.write(os.path.basename(a.annotations["runbook_url"]), FILLED)
        self.write("all.checks.yaml", f"alert: [{', '.join({a.name for a in project.alerts})}]\nchecks:\n"
                   '  - {name: a, query: up, when: "> 0", means: b, then: c}\n')

    def write(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.dir, name)), exist_ok=True)
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def answers(self, risks="", days=1, **changes):
        when = TODAY - timedelta(days=days)
        rows = "".join(f"      - {{item: {q}, ok: {changes.get(q, 'true')}, date: {when}, evidence: seen}}\n" for q in readiness.QUESTIONS)
        self.write("readiness.yaml", f"services:\n  - service: checkout\n    answers:\n{rows}" + (f"    risks:\n{risks}" if risks else ""))

    def risk(self, item, days=30, owner="payments"):
        return f"      - {{item: {item}, reason: waiting, owner: {owner}, until: {TODAY + timedelta(days=days)}}}\n"

    def ready(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = readiness.main([self.dir, "--service", "checkout", "--format", "json"])
        doc = json.loads(out.getvalue())
        return code, doc["result"], {i["id"]: i["status"] for i in doc["items"] if i["status"] != "OK"}

    def test_ready(self):
        self.answers()
        self.assertEqual((0, "READY", {}), self.ready())

    def test_not_answered_is_not_ready(self):
        self.assertEqual((1, "NOT READY", dict.fromkeys(readiness.QUESTIONS, "NOT VERIFIED")), self.ready())

    def test_old_answers_expire(self):
        self.answers(days=200)
        self.assertEqual("NOT READY", self.ready()[1])

    def test_risk_with_owner_and_date(self):
        self.answers(self.risk("drill"), drill="false")
        self.assertEqual((0, "READY WITH RISKS", {"drill": "RISK ACCEPTED"}), self.ready())

    def test_risks_that_do_not_count(self):
        for item, kw in (("drill", {"days": -1}), ("drill", {"owner": '"<team>"'}), ("rotation", {})):
            self.answers(self.risk(item, **kw), **{item: "false"})
            self.assertEqual((1, "NOT READY", {item: "MISSING"}), self.ready())

    def test_runbooks(self):
        self.answers()
        shutil.copy(os.path.join(TEMPLATES, "runbook.md"), os.path.join(self.dir, "checkout-stopped.md"))
        self.assertEqual({"runbooks": "MISSING"}, self.ready()[2])
        os.remove(os.path.join(self.dir, "checkout-stopped.md"))
        self.assertEqual({"runbooks": "NOT VERIFIED"}, self.ready()[2])

    def test_without_journeys_nothing_is_ok_by_default(self):
        self.answers()
        for f in ("critical-journeys.yaml", "slo.yaml"):
            os.remove(os.path.join(self.dir, f))
        pending = self.ready()[2]
        self.assertLessEqual({"journeys", "metric", "slo", "burn_rate", "zero_alert", "failures"}, set(pending))

    def test_urgent_action_of_a_postmortem(self):
        self.answers()
        row = "| Alert on zero | detect | payments | P1 | fires | alerts/x.yaml | {} |"
        text = ("# Postmortem: X\n\n| | |\n|---|---|\n| **Service** | {} |\n\n| Action | Type | Owner | Priority | Done when | Changes "
                "| Status |\n|---|---|---|---|---|---|---|\n")
        self.write("incidents/a.md", text.format("checkout") + row.format("open"))
        self.assertEqual({"open_actions": "MISSING"}, self.ready()[2])
        self.write("incidents/a.md", text.format("checkout") + row.format("done"))
        self.assertEqual({}, self.ready()[2])
        self.write("incidents/a.md", text.format("other") + row.format("open"))
        self.assertEqual({}, self.ready()[2])

    def test_extra_question(self):
        self.answers()
        with open(os.path.join(self.dir, "readiness.yaml"), "a", encoding="utf-8") as fh:
            fh.write("extra:\n  - {item: timeouts, question: Are there timeouts, from: x}\n")
        self.assertEqual({"timeouts": "NOT VERIFIED"}, self.ready()[2])

    def test_nothing_read(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(2, readiness.main([tempfile.mkdtemp(), "--service", "x"]))


if __name__ == "__main__":
    unittest.main()
