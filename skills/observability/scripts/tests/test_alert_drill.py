import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import alert_drill  # noqa: E402


class TestAlertDrill(unittest.TestCase):
    """The 'failure' is a file: the fake Prometheus fires while it exists."""

    def setUp(self):
        self.flag = os.path.join(tempfile.mkdtemp(), "broken")
        self.fires, self.arrives, self.health = True, True, "ok"
        patcher = mock.patch.object(alert_drill, "get", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake(self, base, path):
        firing = os.path.exists(self.flag) and self.fires
        if "/rules" in path:
            return {"data": {"groups": [{"rules": [{"name": "Down", "health": self.health, "duration": 60}]}]}}
        if path == "/api/v1/alerts":
            return {"data": {"alerts": [{"labels": {"alertname": "Down"}, "state": "firing"}] if firing else []}}
        if "/api/v2/alerts" in path:
            return [{"receivers": [{"name": "on-call"}]}] if firing and self.arrives else []
        return {}

    def run_drill(self, *extra, alert="Down", inject=None, restore=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = alert_drill.main(["--alert", alert, "--inject", inject or f"touch '{self.flag}'", "--restore",
                                     restore or f"rm -f '{self.flag}'", "--timeout", "0.2", "--interval", "0.05", *extra])
        return code, out.getvalue()

    def test_dry_run_injects_nothing(self):
        code, out = self.run_drill()
        self.assertEqual(0, code)
        self.assertIn("dry-run", out)
        self.assertFalse(os.path.exists(self.flag))

    def test_passes(self):
        code, out = self.run_drill("--apply", "--alertmanager", "http://localhost:9093")
        self.assertEqual(0, code, out)
        self.assertIn("on-call", out)
        self.assertFalse(os.path.exists(self.flag))

    def test_alert_that_does_not_fire_fails_and_restores(self):
        self.fires = False
        code, out = self.run_drill("--apply")
        self.assertEqual(1, code)
        self.assertIn("would go unnoticed", out)
        self.assertFalse(os.path.exists(self.flag))

    def test_notification_that_does_not_arrive(self):
        self.arrives = False
        code, out = self.run_drill("--apply", "--alertmanager", "http://localhost:9093")
        self.assertEqual(1, code)
        self.assertIn("nobody would be told", out)

    def test_failed_inject_still_restores(self):
        code, out = self.run_drill("--apply", inject=f"touch '{self.flag}'; false")
        self.assertEqual(1, code)
        self.assertFalse(os.path.exists(self.flag))

    def test_interrupted_still_restores(self):
        with mock.patch.object(alert_drill, "wait_for", side_effect=KeyboardInterrupt):
            code, _ = self.run_drill("--apply")
        self.assertEqual(1, code)
        self.assertFalse(os.path.exists(self.flag))

    def test_failed_restore_is_loud(self):
        code, out = self.run_drill("--apply", restore="false")
        self.assertEqual(1, code)
        self.assertIn("THE RESTORE COMMAND FAILED", out)

    def test_refuses_to_start(self):
        self.assertEqual(2, self.run_drill(alert="Other")[0])
        self.assertEqual(2, self.run_drill("--prometheus", "http://prometheus.example.com")[0])
        self.health = "err"
        self.assertEqual(2, self.run_drill()[0])
        self.health = "ok"
        open(self.flag, "w").close()
        self.assertIn("already firing", self.run_drill("--apply")[1])


if __name__ == "__main__":
    unittest.main()
