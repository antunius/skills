"""Tests against a local git repository, without network and without touching ~/.claude.

    python3 -m unittest discover -s skills/update-skills/scripts/tests
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import update_skills as us  # noqa: E402


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.src, self.cfg = os.path.join(self.tmp, "src"), os.path.join(self.tmp, "claude")
        os.makedirs(self.src)
        self.git("init", "-q", "-b", "main")
        self.commit("v1", **{"alpha/SKILL.md": "alpha 1", "alpha/scripts/run.sh": "#!/bin/sh", "beta/SKILL.md": "beta 1"})

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                       cwd=self.src, check=True, capture_output=True)

    def commit(self, message, **files):
        for name, text in files.items():
            write(os.path.join(self.src, "skills", name), text)
            if name.endswith(".sh"):
                os.chmod(os.path.join(self.src, "skills", name), 0o755)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def path(self, *parts):
        return os.path.join(self.cfg, "skills", *parts)

    def copy(self, name):
        shutil.copytree(os.path.join(self.src, "skills", name), self.path(name))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = us.main([*args, "--repo", self.src, "--config-dir", self.cfg])
        return code, out.getvalue() + err.getvalue()

    def backups(self, name):
        folder = os.path.join(self.cfg, "skills-update", "backups", name)
        return [os.path.join(folder, x) for x in sorted(os.listdir(folder))] if os.path.isdir(folder) else []


class TestUpdate(Base):
    def test_outdated_is_updated_with_backup(self):
        self.copy("alpha")
        self.commit("alpha: better", **{"alpha/SKILL.md": "alpha 2", "alpha/new.md": "n"})
        code, out = self.run_cli()
        self.assertEqual(0, code, out)
        self.assertIn("1 commit(s) behind main", out)
        self.assertIn("alpha: better", out)
        self.assertEqual("alpha 2", read(self.path("alpha", "SKILL.md")))
        self.assertTrue(os.access(self.path("alpha", "scripts", "run.sh"), os.X_OK))
        self.assertEqual("alpha 1", read(os.path.join(self.backups("alpha")[0], "SKILL.md")))
        self.assertIn("up to date", self.run_cli("alpha")[1])

    def test_check_writes_nothing_in_the_skills(self):
        self.copy("alpha")
        self.commit("2", **{"alpha/SKILL.md": "alpha 2"})
        code, out = self.run_cli("--check")
        self.assertEqual(0, code)
        self.assertIn("would be updated", out)
        self.assertEqual("alpha 1", read(self.path("alpha", "SKILL.md")))
        self.assertEqual([], self.backups("alpha"))

    def test_other_skills_are_not_touched(self):
        self.copy("alpha")
        write(self.path("mine", "SKILL.md"), "mine")
        self.commit("2", **{"alpha/SKILL.md": "alpha 2"})
        out = self.run_cli()[1]
        self.assertNotIn("mine", out)
        self.assertEqual("mine", read(self.path("mine", "SKILL.md")))

    def test_missing_is_installed_only_when_named(self):
        self.copy("alpha")
        self.assertIn("beta: not installed", self.run_cli()[1])
        self.assertFalse(os.path.exists(self.path("beta")))
        self.assertEqual(0, self.run_cli("beta")[0])
        self.assertEqual("beta 1", read(self.path("beta", "SKILL.md")))

    def test_modified_is_kept_unless_forced(self):
        self.copy("alpha")
        write(self.path("alpha", "SKILL.md"), "my edit")
        self.commit("2", **{"alpha/SKILL.md": "alpha 2"})
        code, out = self.run_cli()
        self.assertEqual(1, code)
        self.assertIn("matches no version", out)
        self.assertEqual("my edit", read(self.path("alpha", "SKILL.md")))
        self.assertEqual(0, self.run_cli("alpha", "--force")[0])
        self.assertEqual("alpha 2", read(self.path("alpha", "SKILL.md")))
        self.assertEqual("my edit", read(os.path.join(self.backups("alpha")[0], "SKILL.md")))

    def test_copy_from_an_unmerged_branch_does_not_go_back(self):
        self.git("switch", "-q", "-c", "feature")
        self.commit("not merged", **{"alpha/SKILL.md": "alpha 3"})
        self.copy("alpha")
        self.git("switch", "-q", "main")
        code, out = self.run_cli()
        self.assertEqual(1, code)
        self.assertIn("branch that is not in main", out)
        self.assertEqual("alpha 3", read(self.path("alpha", "SKILL.md")))
        # once merged, the copy is recognized as a version of main
        self.git("merge", "-q", "--no-ff", "-m", "m", "feature")
        self.assertIn("alpha: up to date", self.run_cli()[1])

    def test_caches_do_not_count_as_an_edit(self):
        self.copy("alpha")
        write(self.path("alpha", "scripts", "__pycache__", "x.pyc"), "x")
        write(self.path("alpha", ".DS_Store"), "x")
        self.assertIn("alpha: up to date", self.run_cli()[1])

    def test_symbolic_link_is_not_touched(self):
        os.makedirs(self.path())
        os.symlink(os.path.join(self.src, "skills", "alpha"), self.path("alpha"))
        for args in ((), ("alpha", "--force")):
            self.assertIn("symbolic link", self.run_cli(*args)[1])
            self.assertTrue(os.path.islink(self.path("alpha")))

    def test_link_in_the_repository_is_refused(self):
        self.copy("alpha")
        os.symlink("/etc/passwd", os.path.join(self.src, "skills", "alpha", "x"))
        self.commit("link")
        code, out = self.run_cli()
        self.assertEqual(2, code)
        self.assertIn("not a regular file", out)
        self.assertEqual("alpha 1", read(self.path("alpha", "SKILL.md")))

    def test_rollback_and_back(self):
        self.copy("alpha")
        self.commit("2", **{"alpha/SKILL.md": "alpha 2"})
        self.run_cli()
        self.assertEqual(0, self.run_cli("--rollback", "alpha")[0])
        self.assertEqual("alpha 1", read(self.path("alpha", "SKILL.md")))
        self.assertEqual(0, self.run_cli("--rollback", "alpha")[0])
        self.assertEqual("alpha 2", read(self.path("alpha", "SKILL.md")))

    def test_errors(self):
        self.assertEqual(2, self.run_cli("--rollback", "alpha")[0])
        self.assertEqual(2, self.run_cli("--rollback", "../x")[0])
        self.assertIn("not in main: zeta", self.run_cli("zeta")[1])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_cli("--force")
        shutil.rmtree(self.src)
        code, out = self.run_cli()
        self.assertEqual(2, code)
        self.assertIn("error: git fetch", out)

    def test_failure_in_the_swap_restores_the_previous_version(self):
        self.copy("alpha")
        self.commit("2", **{"alpha/SKILL.md": "alpha 2"})
        real, calls = os.rename, []

        def rename(a, b):
            calls.append(a)
            if len(calls) == 2:
                raise OSError("disk")
            real(a, b)
        os.rename = rename
        try:
            code, _ = self.run_cli()
        finally:
            os.rename = real
        self.assertEqual(2, code)
        self.assertEqual("alpha 1", read(self.path("alpha", "SKILL.md")))


class TestHook(Base):
    def settings(self):
        return json.loads(read(os.path.join(self.cfg, "settings.json")))

    def test_notifies_at_most_once_a_day(self):
        self.copy("alpha")
        self.commit("2", **{"alpha/SKILL.md": "alpha 2"})
        out = self.run_cli("--notify")[1]
        self.assertIn("alpha (1 new)", json.loads(out)["systemMessage"])
        self.assertEqual("", self.run_cli("--notify")[1])
        self.assertEqual("alpha 1", read(self.path("alpha", "SKILL.md")))

    def test_silent_when_up_to_date_or_offline(self):
        self.copy("alpha")
        self.assertEqual((0, ""), self.run_cli("--notify"))
        os.remove(os.path.join(self.cfg, "skills-update", "last-check"))
        shutil.rmtree(self.src)
        self.assertEqual((0, ""), self.run_cli("--notify"))

    def test_install_and_remove_keep_the_rest(self):
        before = {"model": "x", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo oi"}]}],
                                          "Stop": [{"hooks": []}]}}
        write(os.path.join(self.cfg, "settings.json"), json.dumps(before))
        self.run_cli("--install-hook")
        self.assertIn("nothing to change", self.run_cli("--install-hook")[1])
        groups = self.settings()["hooks"]["SessionStart"]
        self.assertEqual(2, len(groups))
        self.assertIn("--notify", groups[1]["hooks"][0]["command"])
        self.run_cli("--remove-hook")
        self.assertEqual(before, self.settings())

    def test_without_settings_and_with_broken_settings(self):
        os.makedirs(self.cfg)
        self.assertEqual(0, self.run_cli("--install-hook")[0])
        self.run_cli("--remove-hook")
        self.assertEqual({}, self.settings())
        write(os.path.join(self.cfg, "settings.json"), "{ broken")
        self.assertEqual(2, self.run_cli("--install-hook")[0])
        self.assertEqual("{ broken", read(os.path.join(self.cfg, "settings.json")))


if __name__ == "__main__":
    unittest.main()
