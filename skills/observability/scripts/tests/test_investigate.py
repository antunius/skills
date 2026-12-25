import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import investigate  # noqa: E402
from prom import Prometheus, PromError, timestamp  # noqa: E402

AT = "2026-01-14T14:20Z"


class TestInvestigate(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.flag = os.path.join(self.dir, "executed")

    def check(self, answers, when="> 5", **extra):
        """answers: {seconds before AT: [(labels, value)]} or an exception."""
        item = {"name": "Cause", "query": "q", "when": when, "means": "m", "then": f"touch {self.flag}", **extra}
        with open(os.path.join(self.dir, "a.checks.yaml"), "w", encoding="utf-8") as fh:
            fh.write("alert: Down\nchecks:\n  - " + "\n    ".join(f"{k}: {json.dumps(v)}" for k, v in item.items()) + "\n")

        def query(_self, expr, at):
            if isinstance(answers, Exception):
                raise answers
            return answers.get(timestamp(AT) - at, [])

        out = io.StringIO()
        with mock.patch.object(Prometheus, "query", query), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = investigate.main(["--alert", "Down", "--runbooks", self.dir, "--prometheus", "http://x", "--at", AT])
        self.assertFalse(os.path.exists(self.flag), "'then' was executed")
        return code, out.getvalue()

    def test_match_shows_what_to_do(self):
        code, out = self.check({0: [({"host": "a"}, 1), ({"host": "b"}, 9)]})
        self.assertEqual(0, code)
        self.assertIn("MATCH    Cause: 9, expected > 5 [host=b]", out)
        self.assertIn("then:", out)

    def test_no_match(self):
        code, out = self.check({0: [({}, 1)]})
        self.assertEqual(1, code)
        self.assertIn("None of the known causes", out)

    def test_no_data_does_not_rule_out(self):
        for answers in ({}, PromError("HTTP 422: timeout")):
            code, out = self.check(answers)
            self.assertEqual(2, code)
            self.assertIn("no data  Cause", out)
            self.assertIn("1 without data (still open)", out)

    def test_compared_with_before(self):
        self.assertEqual(0, self.check({0: [({}, 60)], 3600: [({}, 10)]}, compared_to="1h")[0])
        self.assertEqual(1, self.check({0: [({}, 60)], 3600: [({}, 50)]}, compared_to="1h")[0])
        self.assertEqual(0, self.check({0: [({}, 1)], 3600: [({}, 0)]}, compared_to="1h")[0])
        self.assertEqual(1, self.check({0: [({}, 0)], 3600: [({}, 0)]}, compared_to="1h")[0])
        self.assertIn("nothing to compare", self.check({0: [({}, 60)]}, compared_to="1h")[1])

    def test_lower_than(self):
        code, out = self.check({0: [({"q": "a"}, 0), ({"q": "b"}, 9)]}, when="< 1")
        self.assertEqual(0, code)
        self.assertIn("[q=a]", out)

    def test_invalid_file(self):
        code, out = self.check({}, when="high")
        self.assertEqual(2, code)
        self.assertIn("when must be a comparison", out)

    def test_template_is_valid(self):
        checks, errors = investigate.load_checks([os.path.join(HERE, "..", "..", "templates", "runbook.checks.yaml")])
        self.assertEqual([], errors)
        self.assertEqual({"CheckoutErrorBudgetBurnFast", "CheckoutErrorBudgetBurnSlow"}, {c.alert for c in checks})


if __name__ == "__main__":
    unittest.main()
