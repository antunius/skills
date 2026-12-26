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
import alert_review  # noqa: E402
import prom  # noqa: E402

DAY = 86400
T0 = 1_766_361_600              # Monday 2025-12-22 00:00 UTC


def series(name, intervals, **labels):
    """intervals: [(first minute, last minute)] after T0."""
    return {"metric": {"alertname": name, "severity": "page", **labels},
            "values": [[T0 + m * 60, "1"] for a, b in intervals for m in range(a, b + 1)]}


class TestProm(unittest.TestCase):
    def test_blocks_neither_repeat_nor_skip_a_sample(self):
        asked = []

        def fake(self, path, p):
            asked.append(p)
            n = round((p["end"] - p["start"]) / p["step"]) + 1
            self_limit = n
            assert self_limit <= 11_000
            return [{"metric": {"a": "b"}, "values": [[p["start"] + i * p["step"], "1"] for i in range(n)]}]

        with mock.patch.object(prom.Prometheus, "_get", fake):
            out = prom.Prometheus("http://x").query_range("up", T0, T0 + 28 * DAY, 60)
        self.assertGreater(len(asked), 1)
        times = [t for t, _ in out[0]["values"]]
        self.assertEqual(28 * 1440 + 1, len(times))
        self.assertEqual({60.0}, {b - a for a, b in zip(times, times[1:])})
        self.assertEqual(28 * 1440 + 1, sum(round((p["end"] - p["start"]) / 60) + 1 for p in asked))

    def test_the_token_is_never_shown_nor_forwarded(self):
        def refuse(req, timeout):
            self.assertEqual("Bearer s3cret", req.unredirected_hdrs["Authorization"])
            self.assertNotIn("Authorization", req.headers)
            self.assertEqual("GET", req.get_method())
            raise OSError("refused")

        with mock.patch.dict(os.environ, PROMETHEUS_TOKEN="s3cret"), mock.patch("urllib.request.urlopen", refuse):
            with self.assertRaises(prom.PromError) as e:
                prom.Prometheus("http://x").query("up", 0)
        self.assertNotIn("s3cret", str(e.exception))

    def test_credentials_in_the_address_are_refused(self):
        with self.assertRaises(prom.PromError) as e:
            prom.Prometheus("http://me:s3cret@x")
        self.assertNotIn("s3cret", str(e.exception))

    def test_durations_and_times(self):
        self.assertEqual(5400, prom.seconds("1h30m"))
        self.assertEqual(T0, prom.timestamp("2025-12-22T00:00Z"))
        self.assertEqual(T0, prom.timestamp("2025-12-21T21:00-03:00"))
        for bad in (lambda: prom.seconds("ten"), lambda: prom.timestamp("yesterday")):
            self.assertRaises(prom.PromError, bad)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = alert_review.main(list(args))
        return code, out.getvalue()

    def review(self, *found, days=7, log="", rules="", extra=()):
        src = self.write("h.json", json.dumps({"start": T0, "end": T0 + days * DAY, "data": {"result": list(found)}}))
        args = ["--from", src, "--format", "json", *extra]
        if log:
            args += ["--log", self.write("log.yaml", log)]
        if rules:
            args += ["--rules", self.write("rules.yaml", rules)]
        code, out = self.run_main(*args)
        return code, json.loads(out) if out.startswith("{") else out


ANSWER = "  - {{alert: {}, from: 2025-12-22T00:00Z, to: 2025-12-29T00:00Z, accurate: {}, acted: {}}}\n"


class TestReview(Base):
    def row(self, doc, name="Noisy"):
        return next(r for r in doc["alerts"] if r["alert"] == name)

    def test_contiguous_samples_are_one_firing(self):
        _, doc = self.review(series("Noisy", [(0, 30), (300, 310)]))
        self.assertEqual(2, self.row(doc)["fired"])

    def test_ten_pods_are_one_firing(self):
        _, doc = self.review(*(series("Noisy", [(i, 30)], pod=str(i)) for i in range(10)))
        self.assertEqual((1, 1), (self.row(doc)["fired"], doc["incidents"]))

    def test_pages_of_the_same_scope_are_one_incident(self):
        _, doc = self.review(series("A", [(0, 30)], service="shop"), series("B", [(35, 40)], service="shop"),
                             series("C", [(35, 40)], service="other"), series("D", [(0, 5)], service="shop", severity="ticket"))
        self.assertEqual(2, doc["incidents"])

    def test_environments_do_not_mix(self):
        _, doc = self.review(series("A", [(0, 5)], env="prod"), series("A", [(0, 5)], env="staging"))
        self.assertEqual(2, doc["incidents"])

    def test_limit_per_shift(self):
        apart = [(0, 1), (60, 61), (120, 121)]          # three incidents in the same night
        code, doc = self.review(series("Noisy", apart))
        self.assertEqual((1, [["2025-12-21 21:00", 3]], 14), (code, doc["shifts_over"], doc["shifts"]))
        self.assertEqual(0, self.review(series("Noisy", apart), extra=["--limit", "3"])[0])

    def test_watchdog_is_ignored(self):
        self.assertEqual([], self.review(series("Watchdog", [(0, 900)], severity="none"))[1]["alerts"])

    def test_accurate_but_nobody_acted(self):
        s = series("Noisy", [(0, 5), (2000, 2005)])
        _, doc = self.review(s, log="answers:\n" + ANSWER.format("Noisy", "true", "false"))
        self.assertIn("downgrade to ticket (ALR-15)", self.row(doc)["verdict"])

    def test_acted_is_kept(self):
        _, doc = self.review(series("Noisy", [(0, 5), (2000, 2005)]), log="answers:\n" + ANSWER.format("Noisy", "true", "true"))
        self.assertEqual("keep", self.row(doc)["verdict"])

    def test_noise_alone_never_deletes(self):
        _, doc = self.review(series("Noisy", [(i * 10, i * 10 + 2) for i in range(50)]))
        self.assertNotIn("delete", self.row(doc)["verdict"])
        self.assertIn("possible noise", self.row(doc)["verdict"])
        self.assertIn("ALR-03", self.row(doc)["verdict"])

    def test_possible_noise_needs_repetition_and_short_firings(self):
        far = [(i * 1500, i * 1500 + 5) for i in range(6)]
        cases = ((far, {}, True), (far[:4], {}, False), ([(a, a + 60) for a, _ in far], {}, False),
                 (far, {"failure_case": "stopped"}, False))
        for times, labels, noisy in cases:
            _, doc = self.review(series("Noisy", times, **labels))
            self.assertEqual(noisy, "possible noise" in self.row(doc)["verdict"], (len(times), labels))
            self.assertNotIn("ask", self.row(doc)["verdict"])

    def test_one_answer_does_not_change_a_rule(self):
        _, doc = self.review(series("Noisy", [(0, 5), (2000, 2005)]),
                             log="answers:\n  - {alert: Noisy, at: 2025-12-22T00:03Z, accurate: false, acted: false}\n")
        self.assertEqual((1, "keep"), (self.row(doc)["answered"], self.row(doc)["verdict"]))

    def test_critical_journey_and_slo_are_never_deleted(self):
        for name, labels in (("Stopped", {"failure_case": "stopped"}), ("CheckoutErrorBudgetBurnFast", {})):
            for accurate in ("true", "false"):
                _, doc = self.review(series(name, [(0, 5), (2000, 2005)], **labels),
                                     log="answers:\n" + ANSWER.format(name, accurate, "false"))
                self.assertNotRegex(self.row(doc, name)["verdict"], r"or delete|^delete|downgrade")

    def test_inaccurate_may_be_deleted(self):
        _, doc = self.review(series("Noisy", [(0, 5), (2000, 2005)]), log="answers:\n" + ANSWER.format("Noisy", "false", "false"))
        self.assertIn("fix the condition or delete", self.row(doc)["verdict"])

    def test_same_incident_every_time(self):
        times = [(0, 5), (2000, 2005)]
        _, doc = self.review(series("A", times, service="s"), series("B", times, service="s"))
        self.assertIn("group with B (ALR-05)", self.row(doc, "A")["verdict"])

    def test_never_fired(self):
        _, doc = self.review(rules="groups:\n  - name: g\n    rules:\n      - {alert: Quiet, expr: up == 0, labels: {severity: page}}\n")
        self.assertIn("ALR-16", self.row(doc, "Quiet")["verdict"])

    def test_the_log_does_not_name_people(self):
        code, out = self.review(series("Noisy", [(0, 5)]), log="answers:\n  - {alert: Noisy, at: 2025-12-22T00:03Z, "
                                "accurate: true, acted: true, who: someone}\n")
        self.assertEqual(2, code)
        self.assertIn("not the person", out)

    def test_handoff(self):
        src = self.write("h.json", json.dumps({"start": T0, "end": T0 + DAY, "data": {"result": [
            series("Old", [(0, 5)]), series("Done", [(800, 805)]), series("Now", [(1400, 1440)])]}}))
        code, out = self.run_main("--from", src, "--handoff", "12h")
        self.assertEqual(0, code)
        self.assertNotIn("Old", out)
        still, done = out.split("## Fired and resolved")
        self.assertIn("**Now**", still)
        self.assertIn("**Done**", done)


RULES = """
groups:
  - name: g
    rules:
      - {record: "job:errors:ratio", expr: errors_total / requests_total}
      - {alert: High, expr: "job:errors:ratio > 0.1", for: 10m, labels: {severity: page}}
      - {alert: Filtered, expr: 'job:errors:ratio{a="b"} > 0.1', labels: {severity: page}}
      - {alert: Unknown, expr: missing_metric > 1, labels: {severity: page}}
"""


class TestServer(Base):
    def fake(self, expr, start, end, step):
        self.asked.append(expr)
        if "missing_metric" in expr:
            return []
        if expr.startswith("count("):
            return [{"metric": {}, "values": [(T0 + i * step, 1.0) for i in range(int(DAY / step) + 1)]}]
        minutes = [*range(0, 6), *range(100, 131)]      # 5 minutes (shorter than the for) and 30 minutes
        return [{"metric": {}, "values": [(T0 + m * 60, 1.0) for m in minutes]}]

    def run_server(self, *args):
        self.asked = []
        with mock.patch.object(prom.Prometheus, "query_range", lambda _s, *a: self.fake(*a)):
            return self.run_main("--prometheus", "http://x", "--days", "1", "--end", str("2025-12-23T00:00Z"), *args)

    def test_backtest_applies_the_for_and_says_what_it_did_not_evaluate(self):
        code, out = self.run_server("--backtest", self.write("r.yaml", RULES), "--format", "json")
        rows = {r["alert"]: r for r in json.loads(out)["alerts"]}
        self.assertEqual((0, 1, 21 * 60), (code, rows["High"]["fired"], rows["High"]["longest"]))
        self.assertIn("(errors_total / requests_total) > 0.1", self.asked)
        self.assertIn("filters the recording rule", rows["Filtered"]["reason"])
        self.assertIn("no history of missing_metric", rows["Unknown"]["reason"])
        self.assertNotIn("fired", rows["Unknown"])

    def test_backtest_with_nothing_evaluated_is_an_error(self):
        self.assertEqual(2, self.run_server("--backtest", self.write("r.yaml", RULES), "--alert", "Unknown")[0])

    def test_short_retention_is_shown(self):
        with mock.patch.object(prom.Prometheus, "query_range", lambda _s, e, *a: [
                {"metric": {}, "values": [(T0 + i * 300, 1.0) for i in range(144)]}] if e.startswith("count(") else []):
            code, out = self.run_main("--prometheus", "http://x", "--days", "1", "--end", "2025-12-23T00:00Z")
        self.assertEqual(0, code)
        self.assertIn("data for 50% of it", out)

    def test_no_data_is_not_zero_alerts(self):
        with mock.patch.object(prom.Prometheus, "query_range", lambda *_: []):
            code, out = self.run_main("--prometheus", "http://x")
        self.assertEqual(2, code)
        self.assertIn("NOT MEASURED", out)

    def test_grafana_metric(self):
        self.run_server("--metric", "GRAFANA_ALERTS", "--selector", 'team="a"')
        self.assertTrue(any(q.startswith('GRAFANA_ALERTS{alertstate="firing"') and 'team="a"' in q for q in self.asked))


if __name__ == "__main__":
    unittest.main()
