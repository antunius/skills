"""Tests of templates/local/*.sh with a fake `docker` on the PATH."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$1" in
  info) exit "${FAKE_INFO:-0}" ;;
  inspect) case "$*" in *chaos-app-2*) [ -n "$FAKE_HEALTH_2" ] || exit 1; echo "$FAKE_HEALTH_2" ;;
           *) echo "${FAKE_HEALTH:-healthy}" ;; esac ;;
  exec) cat >>"$FAKE_LOG"; exit "${FAKE_EXEC:-0}" ;;
esac
case "$*" in *" up "*) exit "${FAKE_UP:-0}" ;; esac
exit 0
"""
# Fake runner: the scenario's name decides the result.
FAKE_CHAOS = """import os, sys
if sys.argv[1] == "flow":
    out = sys.argv[sys.argv.index("--out") + 1]
    os.makedirs(out, exist_ok=True)
    for line in open(sys.argv[3], encoding="utf-8").read().split():
        open(os.path.join(out, line + ".yaml"), "w").close()
    print("coverage", sys.argv[sys.argv.index("--level") + 1])
    sys.exit(0)
if sys.argv[1] == "unmatched":
    print(os.environ.get("FAKE_UNMATCHED", ""))
    sys.exit(0)
if sys.argv[1] == "cleanup":
    print(os.environ.get("FAKE_LEFTOVERS", ""), end="")
    sys.exit(2 if "NOT undone" in os.environ.get("FAKE_LEFTOVERS", "") else 0)
name = sys.argv[3]
if sys.argv[2] == "validate":
    print("PROBLEM missing hypothesis" if "invalid" in name else "ok")
    sys.exit(1 if "invalid" in name else 0)
out = sys.argv[sys.argv.index("--output") + 1]
code, text = 0, "ok"
if "refuted" in name: code, text = 1, "## Verdict\\n\\n- assertion violated: p99"
if "inconclusive" in name: code, text = 1, "invariant 'x' not verified: psql"
if "down-for-good" in name: code, text = 1, "- did not recover within 5 s of the end of the fault: 'c': the service did not answer\\n- invariant 'x' not verified: URLError"
if "never-injected" in name: code, text = 1, "- did not recover within 5 s of the end of the fault: error rate 10% > 1%\\n- fault 1 (docker, when: during) was never injected: the load finished"
if "bad-check" in name: code, text = 1, "- did not recover within 5 s of the end of the fault: recovery check 'c' not verified: x"
if "silent" in name: code, text = 1, "## Verdict\\n\\n**SILENT SUCCESS** (exit 1)\\n\\n- effect missing"
if "unproven" in name: code, text = 2, "**INCONCLUSIVE** (exit 2)"
if "stuck" in name: code, text = 1, "## Verdict\\n\\n- not settled: still in process"
if "nogo" in name: code, text = 2, "baseline"
open(out, "w", encoding="utf-8").write(text)
sys.exit(code)
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class LocalScriptsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="with space ")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.res = os.path.join(self.tmp, "resilience")
        for d in ("scenarios", "bin"):
            os.makedirs(os.path.join(self.res, d))
        for s in ("up.sh", "test.sh", "down.sh"):
            shutil.copy(os.path.join(ROOT, "templates", "local", s), self.res)
        self.write(os.path.join(self.res, "bin", "chaos.py"), FAKE_CHAOS)
        fake = os.path.join(self.tmp, "fake")
        os.makedirs(fake)
        self.write(os.path.join(fake, "docker"), FAKE_DOCKER)
        os.chmod(os.path.join(fake, "docker"), 0o755)
        self.log = os.path.join(self.tmp, "docker.log")
        self.env = dict(os.environ, PATH=fake + os.pathsep + os.environ["PATH"], FAKE_LOG=self.log)

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_leftovers_of_a_killed_run_do_not_stop_the_tests(self):
        self.scenarios("ok-one")
        for text in ("undone: toxic", "NOT undone: toxic"):
            r = subprocess.run(["bash", os.path.join(self.res, "test.sh")], capture_output=True, text=True, cwd=self.tmp,
                               env=dict(self.env, FAKE_LEFTOVERS=text))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(text, r.stderr)
            self.assertIn("HELD", r.stdout)

    def test_service_that_stayed_down_is_refuted(self):
        self.scenarios("down-for-good", "bad-check", "never-injected")
        r = subprocess.run(["bash", os.path.join(self.res, "test.sh"), "--no-reset"], capture_output=True, text=True, cwd=self.tmp, env=self.env)
        self.assertRegex(r.stdout, r"REFUTED +down-for-good")
        self.assertRegex(r.stdout, r"INCONCLUSIVE +bad-check")
        self.assertRegex(r.stdout, r"INCONCLUSIVE +never-injected")

    def scenarios(self, *names):
        for n in names:
            self.write(os.path.join(self.res, "scenarios", n + ".yaml"), "")

    def run_sh(self, script, *args, **env):
        return subprocess.run(["bash", os.path.join(self.res, script), *args], cwd=self.tmp, text=True,
                              capture_output=True, env=dict(self.env, **env))

    def docker_log(self):
        if not os.path.exists(self.log):
            return ""
        with open(self.log, encoding="utf-8") as fh:
            return fh.read()

    def test_up_builds_and_seeds(self):
        self.write(os.path.join(self.res, "seed.sql"), "select 1;")
        r = self.run_sh("up.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("up -d --build --wait app", self.docker_log())
        self.assertIn("seed.sql applied", r.stdout)
        self.assertNotIn("down", self.docker_log())

    def test_up_fresh_drops_data_first(self):
        self.assertEqual(self.run_sh("up.sh", "--fresh").returncode, 0)
        log = self.docker_log()
        self.assertLess(log.index("down -v"), log.index("up -d"))

    def test_up_without_daemon(self):
        r = self.run_sh("up.sh", FAKE_INFO="1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Docker is not running", r.stderr)
        self.assertNotIn("compose", self.docker_log())

    def test_up_failure_shows_logs(self):
        r = self.run_sh("up.sh", FAKE_UP="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("logs --tail", self.docker_log())

    def two_instances(self, *names):
        self.write(os.path.join(self.res, "docker-compose.app.yaml"), "services:\n  app:\n  app-2:\n")
        for n in names:
            self.write(os.path.join(self.res, "scenarios", n + ".yaml"), "name: x\ninstances: 2   # both\n")

    def test_up_two(self):
        self.two_instances()
        for args in (["--two"], ["--fresh", "--two"], ["--two", "--fresh"]):
            with self.subTest(args=args):
                self.write(self.log, "")
                r = self.run_sh("up.sh", *args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertRegex(self.docker_log(), r"--profile two .*up -d --build --wait app app-2")
                self.assertEqual("down -v" in self.docker_log(), "--fresh" in args)
        self.write(self.log, "")
        self.run_sh("up.sh")
        self.assertNotIn("--wait app app-2", self.docker_log())

    def test_plain_up_removes_the_second_instance(self):
        self.two_instances()
        self.assertEqual(self.run_sh("up.sh", FAKE_HEALTH_2="healthy").returncode, 0)
        self.assertIn("rm -sf app-2", self.docker_log())
        self.write(self.log, "")
        self.run_sh("up.sh")
        self.assertNotIn("app-2", self.docker_log().replace("inspect chaos-app-2", ""))

    def test_up_two_with_old_compose(self):
        self.write(os.path.join(self.res, "docker-compose.app.yaml"), "services:\n  app:\n")
        r = self.run_sh("up.sh", "--two")
        self.assertEqual(r.returncode, 2)
        self.assertIn("docker-compose.app.yaml has no app-2", r.stderr)
        self.assertNotIn(" up ", self.docker_log())

    def test_down_removes_both(self):
        self.assertEqual(self.run_sh("down.sh").returncode, 0)
        self.assertRegex(self.docker_log(), r"--profile two down -v")

    def test_two_instances_are_started_on_demand(self):
        self.two_instances("a-ok")
        r = self.run_sh("test.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--wait app app-2", self.docker_log())
        self.write(self.log, "")
        self.assertEqual(self.run_sh("test.sh", FAKE_HEALTH_2="healthy").returncode, 0)
        self.assertNotIn(" up ", self.docker_log())

    def test_leftover_second_instance(self):
        self.two_instances()
        self.scenarios("a-ok")
        r = self.run_sh("test.sh", FAKE_HEALTH_2="healthy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("down -v", self.docker_log())
        self.assertNotIn("--wait app app-2", self.docker_log())
        r = self.run_sh("test.sh", "--no-reset", FAKE_HEALTH_2="healthy")
        self.assertEqual(r.returncode, 2)
        self.assertIn("chaos-app-2", r.stderr)

    def test_all_scenarios_reset_between_and_worst_exit(self):
        self.scenarios("a-ok", "b-refuted")
        r = self.run_sh("test.sh")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertRegex(r.stdout, r"HELD +a-ok")
        self.assertRegex(r.stdout, r"REFUTED +b-refuted")
        self.assertIn("- assertion violated: p99", r.stdout)
        self.assertEqual(self.docker_log().count("down -v"), 1)

    def test_no_reset(self):
        self.scenarios("a-ok", "b-ok")
        self.assertEqual(self.run_sh("test.sh", "--no-reset").returncode, 0)
        self.assertNotIn("down", self.docker_log())

    def test_unchecked_invariant_is_not_a_weakness(self):
        self.scenarios("inconclusive")
        r = self.run_sh("test.sh")
        self.assertEqual(r.returncode, 2)
        self.assertIn("INCONCLUSIVE", r.stdout)

    def test_invalid_scenario_stops_before_running_any(self):
        self.scenarios("a-ok", "b-invalid")
        r = self.run_sh("test.sh")
        self.assertEqual(r.returncode, 2)
        self.assertIn("missing hypothesis", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.res, "results")))
        self.assertEqual(self.docker_log(), "")

    def test_nogo(self):
        self.scenarios("nogo")
        r = self.run_sh("test.sh", "nogo")
        self.assertEqual(r.returncode, 2)
        self.assertIn("DID NOT RUN", r.stdout)

    def test_requires_running_app_and_known_scenario(self):
        self.scenarios("a-ok")
        r = self.run_sh("test.sh", FAKE_HEALTH="starting")
        self.assertEqual(r.returncode, 2)
        self.assertIn("up.sh", r.stderr)
        self.assertEqual(self.run_sh("test.sh", "does-not-exist").returncode, 2)

    def flow(self, *scenarios):
        os.makedirs(os.path.join(self.res, "flows"), exist_ok=True)
        self.write(os.path.join(self.res, "flows", "f.yaml"), " ".join(scenarios))

    def test_flow_starts_clean_and_recreates_only_when_needed(self):
        self.flow("f-00-baseline", "f-01-refuted", "f-02-silent", "f-03-stuck", "f-04-unproven", "f-05-ok")
        r = self.run_sh("test.sh", "--flow", "f", "--level", "full")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("coverage full", r.stdout)
        self.assertRegex(r.stdout, r"SILENT SUCCESS +f-02-silent")
        self.assertRegex(r.stdout, r"INCONCLUSIVE +f-04-unproven")
        self.assertRegex(r.stdout, r"HELD +f-05-ok")
        self.assertEqual(self.docker_log().count("down -v"), 3)       # start, after "stuck" and after "unproven"

    def test_flow_stops_when_the_baseline_fails(self):
        self.flow("f-00-baseline", "f-01-ok")
        self.write(os.path.join(self.res, "bin", "chaos.py"), FAKE_CHAOS.replace('"refuted" in name', '"baseline" in name'))
        r = self.run_sh("test.sh", "--flow", "f")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not work even without a failure", r.stderr)
        self.assertNotIn("f-01-ok", r.stdout)

    def test_flow_filter_keeps_the_baseline(self):
        self.flow("f-00-baseline", "f-01-stock-ok", "f-02-mail-ok")
        r = self.run_sh("test.sh", "--flow", "f", "mail")
        self.assertIn("f-00-baseline", r.stdout)
        self.assertIn("f-02-mail-ok", r.stdout)
        self.assertNotIn("f-01-stock-ok", r.stdout)
        self.assertEqual(self.run_sh("test.sh", "--flow", "nope").returncode, 2)
        self.assertEqual(self.run_sh("test.sh", "--flow").returncode, 2)

    def test_all_runs_scenarios_and_flows(self):
        self.scenarios("a-ok")
        self.flow("f-00-baseline", "f-01-refuted")
        self.write(os.path.join(self.res, "flows", "g.yaml"), "g-00-baseline g-01-ok")
        r = self.run_sh("test.sh", "--all")
        self.assertEqual(r.returncode, 1, r.stderr)
        for name in ("a-ok", "f-00-baseline", "f-01-refuted", "g-00-baseline", "g-01-ok"):
            self.assertIn("== " + name if "-0" not in name else "/" + name, r.stdout)
        self.assertEqual(self.docker_log().count("down -v"), 2)       # each flow starts clean
        with open(os.path.join(self.res, "results", "last.tsv"), encoding="utf-8") as fh:
            rows = [ln.rstrip("\n").split("\t") for ln in fh]
        self.assertEqual([r[:2] for r in rows], [["a-ok", "HELD"], ["f/f-00-baseline", "HELD"], ["f/f-01-refuted", "REFUTED"],
                                                ["g/g-00-baseline", "HELD"], ["g/g-01-ok", "HELD"]])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, rows[0][2])))
        self.assertEqual(self.run_sh("test.sh", "--all", "a-ok").returncode, 2)

    def test_all_goes_on_after_a_flow_that_does_not_work(self):
        self.flow()
        os.remove(os.path.join(self.res, "flows", "f.yaml"))
        self.write(os.path.join(self.res, "flows", "a.yaml"), "refuted-00-baseline refuted-01-x")
        self.write(os.path.join(self.res, "flows", "b.yaml"), "b-00-baseline b-01-ok")
        r = self.run_sh("test.sh", "--all")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("refuted-01-x", r.stdout.split("Summary")[1])
        self.assertIn("b-01-ok", r.stdout.split("Summary")[1])

    def test_quiet_prints_only_the_summary(self):
        self.scenarios("a-ok", "b-refuted", "c-nogo")
        self.flow("f-00-baseline")
        r = self.run_sh("test.sh", "--all", "--quiet")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("a-ok", r.stdout)
        self.assertNotIn("== ", r.stdout)
        self.assertNotIn("coverage", r.stdout)
        self.assertRegex(r.stdout, r"REFUTED +b-refuted .*\n +- assertion violated: p99")
        self.assertRegex(r.stdout, r"DID NOT RUN +c-nogo")
        self.assertRegex(r.stdout, r"HELD +2 test")
        log = [f for f in os.listdir(os.path.join(self.res, "results")) if re.fullmatch(r"[\d-]+\.log", f)]
        with open(os.path.join(self.res, "results", log[0]), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("== a-ok", text)
        self.assertIn("coverage", text)

    def test_calls_without_a_stub_are_shown(self):
        self.scenarios("a-ok", "b-ok")
        r = self.run_sh("test.sh", FAKE_UNMATCHED="POST /invoices")
        self.assertEqual(r.stdout.count("POST /invoices"), 1)
        self.assertNotIn("without a stub", self.run_sh("test.sh").stdout)

    def test_topics_are_created_before_the_app(self):
        self.write(os.path.join(self.res, "topics.txt"), "# comment\norders 3   # note\n\norders.dlt\n")
        r = self.run_sh("up.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.docker_log()
        self.assertIn("orders 3\norders.dlt 1\n", log)
        self.assertLess(log.index("up -d kafka"), log.index("orders 3"))
        self.assertLess(log.index("orders 3"), log.index("--wait app"))
        r = self.run_sh("up.sh", FAKE_EXEC="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Could not create the topics", r.stderr)

    def test_empty_topics_file_does_not_start_kafka(self):
        self.write(os.path.join(self.res, "topics.txt"), "# none\n")
        self.assertEqual(self.run_sh("up.sh").returncode, 0)
        self.assertNotIn("up -d kafka", self.docker_log())

    def test_empty_and_list(self):
        self.assertEqual(self.run_sh("test.sh").returncode, 2)
        self.scenarios("a-ok")
        r = self.run_sh("test.sh", "--list")
        self.assertEqual((r.returncode, r.stdout), (0, "a-ok\n"))


if __name__ == "__main__":
    unittest.main()
