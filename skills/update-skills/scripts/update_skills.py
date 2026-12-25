#!/usr/bin/env python3
"""Updates the skills installed in ~/.claude/skills from the main branch of antunius/skills.

    python3 update_skills.py --check                  # what would change; writes nothing in the skills
    python3 update_skills.py                          # updates the installed skills that are outdated
    python3 update_skills.py observability [--force]  # one skill (installs it if missing)
    python3 update_skills.py --rollback observability # back to the version before the last update
    python3 update_skills.py --install-hook           # warns at the start of a session when there is a new version
    python3 update_skills.py --install-schedule       # updates every day at 9:00 (macOS, launchd)

Every installed copy is compared, by content, with the history of the repository:

  current     same as main
  outdated    an earlier version of main → updated
  unmerged    a version from a branch that is not in main → kept, unless --force
  modified    matches no version (edited by hand) → kept, unless --force
  linked      a symbolic link (development setup) → never touched
  missing     in the repository but not installed → installed only when named

The daily run follows the same rules and never forces. A skill that was rolled back stays as it is until it is updated
by hand. The result is in ~/.claude/skills-update/schedule.log, and the session hook tells it.

Nothing is deleted: the replaced version goes to ~/.claude/skills-update/backups. Skills that are not in the repository
are never read or changed. Requires git and Python 3.9+; no other dependency.
Exit codes: 0 ok · 1 something was kept and needs a decision · 2 error (network, git, permissions).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

REPO_URL = "https://github.com/antunius/skills.git"
BRANCH = "main"
IGNORED = {"__pycache__", ".DS_Store"}
NOTIFY_EVERY = 24 * 3600
HOOK_MARK = "update_skills.py"
LABEL = "com.antunius.update-skills"
HOUR = 9
RETRY_WAIT = 60                                          # s; after waking up, the Mac takes a while to have network
STALE_AFTER = 3 * 24 * 3600
LOG_LIMIT = 200_000


class UpdateError(RuntimeError):
    pass


@dataclass
class Status:
    name: str
    state: str
    version: str = ""                                    # commit the installed copy matches
    commits: List[str] = field(default_factory=list)     # what main has that the copy does not
    files: List[str] = field(default_factory=list)       # files that differ (unmerged/modified)


@dataclass
class Run:
    check: bool = False
    force: bool = False
    scheduled: bool = False
    updated: List[str] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)


class Paths:
    def __init__(self, config_dir: str):
        self.config = config_dir
        self.skills = os.path.join(config_dir, "skills")
        self.home = os.path.join(config_dir, "skills-update")      # outside skills/: a backup must not load as a skill
        self.repo = os.path.join(self.home, "repo.git")
        self.backups = os.path.join(self.home, "backups")
        self.last_check = os.path.join(self.home, "last-check")
        self.held = os.path.join(self.home, "held.json")               # rolled back: the daily run leaves them alone
        self.last_run = os.path.join(self.home, "last-run.json")       # written by the daily run
        self.told = os.path.join(self.home, "told.json")               # written by the hook: what the user already saw
        self.log = os.path.join(self.home, "schedule.log")
        self.plist = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
        self.settings = os.path.join(config_dir, "settings.json")


@contextlib.contextmanager
def locked(paths: Paths):
    os.makedirs(paths.home, exist_ok=True)
    with open(os.path.join(paths.home, "lock"), "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UpdateError("another update is running") from None
        yield


def read_json(path: str) -> dict:
    """Our own state files: missing or damaged counts as empty."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(path + ".tmp", path)


# --------------------------------------------------------------------------- repository


class Repo:
    def __init__(self, path: str, url: str):
        self.path, self.url = path, url

    def git(self, *args: str, data: Optional[bytes] = None, timeout: int = 120) -> bytes:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):      # set when called from a git hook
            env.pop(var, None)
        try:
            p = subprocess.run(["git", "--git-dir", self.path, *args], input=data, capture_output=True, env=env,
                               timeout=timeout)
        except FileNotFoundError:
            raise UpdateError("git not found") from None
        except subprocess.TimeoutExpired:
            raise UpdateError(f"git {args[0]} took more than {timeout}s") from None
        if p.returncode:
            raise UpdateError(f"git {args[0]}: {p.stderr.decode(errors='replace').strip()}")
        return p.stdout

    def lines(self, *args: str) -> List[str]:
        return self.git(*args).decode().splitlines()

    def fetch(self, timeout: int = 120) -> None:
        if not os.path.isdir(self.path):
            os.makedirs(self.path)
            self.git("init", "-q", "--bare")
        # every branch: it is how a copy installed from a branch not yet merged is recognized
        self.git("fetch", "-q", "--prune", "--no-tags", self.url, "+refs/heads/*:refs/heads/*", timeout=timeout)
        self.git("rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}")

    def skills(self) -> List[str]:
        names = [line.split("/")[1] for line in self.lines("ls-tree", "-r", "--name-only", BRANCH, "skills/")
                 if line.count("/") == 2 and line.endswith("/SKILL.md")]
        return sorted(names)

    def files(self, commit: str, name: str) -> Dict[str, str]:
        """{path inside the skill: blob}, refusing anything that is not a regular file."""
        out = {}
        prefix = f"skills/{name}/"
        for entry in self.git("ls-tree", "-r", "-z", commit, prefix).decode().split("\0"):
            if entry:
                meta, path = entry.split("\t", 1)
                mode, _, blob = meta.split()
                if mode not in ("100644", "100755"):
                    raise UpdateError(f"{path}: not a regular file (mode {mode}); refusing to install")
                out[path[len(prefix):]] = blob
        return out

    def executables(self, name: str) -> set:
        prefix = f"skills/{name}/"
        return {x.split("\t", 1)[1][len(prefix):] for x in self.git("ls-tree", "-r", "-z", BRANCH, prefix).decode()
                .split("\0") if x.startswith("100755")}

    def history(self, name: str, *revs: str) -> List[str]:
        return self.lines("log", "--full-history", "--format=%H", *revs, "--", f"skills/{name}")


def installed_files(folder: str) -> Dict[str, str]:
    """Same shape as Repo.files, computed from the disk (git blob = sha1 of a header + the content)."""
    out = {}
    for base, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in IGNORED]
        for n in names:
            path = os.path.join(base, n)
            if n in IGNORED or n.endswith(".pyc"):
                continue
            if os.path.islink(path):
                out[os.path.relpath(path, folder)] = "link"
                continue
            with open(path, "rb") as fh:
                data = fh.read()
            out[os.path.relpath(path, folder)] = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    return out


def status(repo: Repo, paths: Paths, name: str) -> Status:
    folder = os.path.join(paths.skills, name)
    if os.path.islink(folder):
        return Status(name, "linked", version=os.path.realpath(folder))
    if not os.path.isdir(folder):
        return Status(name, "missing")
    mine, latest = installed_files(folder), repo.files(BRANCH, name)
    if mine == latest:
        return Status(name, "current", repo.history(name, "-1", BRANCH)[0])
    on_main = repo.history(name, BRANCH)
    for commit in on_main:
        if repo.files(commit, name) == mine:
            log = repo.lines("log", "--no-merges", "--format=%h %s", f"{commit}..{BRANCH}", "--", f"skills/{name}")
            return Status(name, "outdated", commit, log)
    differ = sorted(p for p in {*mine, *latest} if mine.get(p) != latest.get(p))
    for commit in repo.history(name, "--branches"):
        if commit not in on_main and repo.files(commit, name) == mine:
            return Status(name, "unmerged", commit, files=differ)
    return Status(name, "modified", files=differ)


# --------------------------------------------------------------------------- changes on disk


def _backup_dir(paths: Paths, name: str) -> str:
    base = os.path.join(paths.backups, name)
    os.makedirs(base, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target, i = os.path.join(base, stamp), 1
    while os.path.exists(target):
        i += 1
        target = os.path.join(base, f"{stamp}-{i}")
    return target


def _swap(new: str, folder: str, backup: str) -> None:
    """The installed folder goes to backup and the new one takes its place; if the second step fails, it goes back."""
    had = os.path.isdir(folder)
    if had:
        os.rename(folder, backup)
    try:
        os.rename(new, folder)
    except OSError:
        if had:
            os.rename(backup, folder)
        raise


def install(repo: Repo, paths: Paths, name: str) -> Optional[str]:
    """Writes the version of main and returns where the previous one was kept."""
    files = repo.files(BRANCH, name)
    executables = repo.executables(name)
    os.makedirs(paths.skills, exist_ok=True)
    os.makedirs(paths.home, exist_ok=True)
    staging = tempfile.mkdtemp(prefix="new-", dir=paths.home)
    try:
        new = os.path.join(staging, name)
        for rel, blob in files.items():
            if os.path.isabs(rel) or ".." in rel.split("/"):
                raise UpdateError(f"{rel}: path outside the skill; refusing to install")
            path = os.path.join(new, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(repo.git("cat-file", "blob", blob))
            os.chmod(path, 0o755 if rel in executables else 0o644)
        if installed_files(new) != {k: v for k, v in files.items()}:
            raise UpdateError(f"{name}: the copy does not match the repository; nothing was changed")
        folder = os.path.join(paths.skills, name)
        backup = _backup_dir(paths, name)
        had = os.path.isdir(folder)
        _swap(new, folder, backup)
        return backup if had else None
    finally:
        shutil.rmtree(staging, ignore_errors=True)      # only the temporary folder created above


def rollback(paths: Paths, name: str) -> str:
    """Swaps the installed version with the last backup; running it again undoes it."""
    base = os.path.join(paths.backups, name)
    saved = sorted(os.listdir(base)) if os.path.isdir(base) else []
    if not saved:
        raise UpdateError(f"{name}: there is no backup in {base}")
    folder = os.path.join(paths.skills, name)
    if os.path.islink(folder):
        raise UpdateError(f"{name} is a symbolic link; not touched")
    _swap(os.path.join(base, saved[-1]), folder, _backup_dir(paths, name))
    held = read_json(paths.held)
    if not held.pop(name, None):                        # the second rollback undoes the first, and the hold with it
        held[name] = True
    write_json(paths.held, held)
    return saved[-1]


# --------------------------------------------------------------------------- daily run


def scheduled(repo: Repo, paths: Paths) -> int:
    """What launchd runs: at 9:00 (or on waking up) and at login; it does nothing if today's run already worked."""
    last = read_json(paths.last_run)
    today = time.strftime("%Y-%m-%d")
    if last.get("ok_on") == today:
        return 0
    os.makedirs(paths.home, exist_ok=True)
    if os.path.exists(paths.log) and os.path.getsize(paths.log) > LOG_LIMIT:
        os.replace(paths.log, paths.log + ".1")
    run = Run(scheduled=True)
    with open(paths.log, "a", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        print(time.strftime("\n%Y-%m-%d %H:%M:%S"))
        for attempt in range(3):
            if attempt:
                time.sleep(RETRY_WAIT)
            run.kept, error = [], ""
            try:
                with locked(paths):
                    update(repo, paths, [], run)
                break
            except Exception as e:  # noqa: BLE001 — nobody is watching: every failure must reach the log and the hook
                error = str(e) or type(e).__name__
                print(f"error: {error}", flush=True)
    now = time.time()
    updated = last.get("updated", []) + [[name, now] for name in run.updated]
    write_json(paths.last_run, {"at": now, "ok_on": last.get("ok_on", "") if error else today, "error": error,
                                "updated": updated[-20:], "kept": last.get("kept", []) if error else run.kept})
    return 2 if error else 0


def schedule_news(paths: Paths) -> str:
    """What the daily run did since the last time the user was told; each thing is told once."""
    last, told = read_json(paths.last_run), read_json(paths.told)
    at = last.get("at") or os.path.getmtime(paths.plist)
    news = []
    names = sorted({name for name, when in last.get("updated", []) if when > told.get("at", 0)})
    if names:
        news.append(f"updated: {', '.join(names)}")
    kept = last.get("kept", [])
    new_kept = [k for k in kept if k not in told.get("kept", [])]
    if new_kept:
        news.append(f"kept, needs a decision: {', '.join(new_kept)} (run /update-skills)")
    if last.get("error") and at > told.get("at", 0):
        news.append(f"the daily update failed: {last['error']}")
    stale = time.time() - at > STALE_AFTER
    if stale and told.get("stale") != at:
        news.append(f"the daily update has not run since {time.strftime('%Y-%m-%d', time.localtime(at))}")
    if news:
        write_json(paths.told, {"at": last.get("at", 0), "kept": kept, "stale": at if stale else None})
    return "; ".join(news)


def launchctl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"launchctl: {e}") from None


def set_schedule(paths: Paths, on: bool, url: str) -> bool:
    """Creates or removes our launchd agent, which belongs to the user (no sudo). Returns whether it changed."""
    if sys.platform != "darwin":
        raise UpdateError("the schedule uses launchd and only works on macOS")
    domain = f"gui/{os.getuid()}"
    had = os.path.exists(paths.plist)
    if not on:
        launchctl("bootout", f"{domain}/{LABEL}")       # fails when it is not loaded, and then there is nothing to do
        if had:
            os.remove(paths.plist)
        return had
    script = os.path.join(os.path.abspath(paths.skills), "update-skills", "scripts", HOOK_MARK)
    if not os.path.exists(script):
        raise UpdateError("update-skills is not installed; first run: update_skills.py update-skills")
    python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    command = [python, script, "--scheduled", "--config-dir", os.path.abspath(paths.config)]
    if url != REPO_URL:
        command += ["--repo", url]
    os.makedirs(paths.home, exist_ok=True)
    os.makedirs(os.path.dirname(paths.plist), exist_ok=True)
    with open(paths.plist, "wb") as fh:
        plistlib.dump({
            "Label": LABEL,
            "ProgramArguments": command,
            "StartCalendarInterval": {"Hour": HOUR, "Minute": 0},
            "RunAtLoad": True,                          # launchd recovers a run missed asleep, not one missed turned off
            "ProcessType": "Background",
            "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"},
            "StandardErrorPath": os.path.join(os.path.abspath(paths.home), "schedule.err"),
        }, fh)
    launchctl("bootout", f"{domain}/{LABEL}")
    for _ in range(5):                                  # bootout finishes in the background
        p = launchctl("bootstrap", domain, paths.plist)
        if p.returncode == 0:
            return True
        time.sleep(0.5)
    os.remove(paths.plist)
    raise UpdateError(f"launchctl bootstrap: {p.stderr.strip()}")


# --------------------------------------------------------------------------- session hook


def notify(repo: Repo, paths: Paths) -> None:
    """SessionStart: one line for the user if there is something new. Never blocks or fails the session."""
    try:
        if os.path.exists(paths.plist):                 # with the daily run on, tell its result; no network here
            news = schedule_news(paths)
            if news:
                print(json.dumps({"systemMessage": f"Skills — {news}"}))
            return
        if os.path.exists(paths.last_check) and time.time() - os.path.getmtime(paths.last_check) < NOTIFY_EVERY:
            return
        os.makedirs(paths.home, exist_ok=True)
        with open(paths.last_check, "w", encoding="utf-8"):
            pass                                        # before the network: offline, it does not retry every session
        repo.fetch(timeout=8)
        old = [s for s in (status(repo, paths, n) for n in repo.skills()) if s.state == "outdated"]
        if old:
            names = ", ".join(f"{s.name} ({len(s.commits)} new)" for s in old)
            print(json.dumps({"systemMessage": f"Skills with a new version: {names}. Run /update-skills"}))
    except Exception:  # noqa: BLE001 — a warning is never worth breaking the start of the session
        return


def _load_settings(paths: Paths) -> dict:
    if not os.path.exists(paths.settings):
        return {}
    try:
        with open(paths.settings, encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError as e:
        raise UpdateError(f"{paths.settings} is not valid JSON ({e}); not changed") from None
    if not isinstance(data, dict):
        raise UpdateError(f"{paths.settings} is not a JSON object; not changed")
    return data


def set_hook(paths: Paths, on: bool) -> bool:
    """Adds or removes only our entry in settings.json. Returns whether it changed."""
    settings = _load_settings(paths)
    groups = settings.get("hooks", {}).get("SessionStart", [])
    ours = [g for g in groups if any(HOOK_MARK in str(h.get("command")) for h in g.get("hooks", []))]
    if bool(ours) == on:
        return False
    if on:
        script = os.path.join(paths.skills, "update-skills", "scripts", HOOK_MARK)
        settings.setdefault("hooks", {}).setdefault("SessionStart", []).append({"matcher": "startup", "hooks": [
            {"type": "command", "command": f"python3 {shlex.quote(script)} --notify", "timeout": 15}]})
    else:
        left = []
        for g in groups:
            hooks = [h for h in g.get("hooks", []) if HOOK_MARK not in str(h.get("command"))]
            if hooks or g not in ours:
                left.append({**g, "hooks": hooks})
        settings["hooks"]["SessionStart"] = left
        if not left:
            del settings["hooks"]["SessionStart"]
        if not settings["hooks"]:
            del settings["hooks"]
    target = os.path.realpath(paths.settings)           # settings.json may be a link to a dotfiles repository
    if os.path.exists(target):
        os.makedirs(paths.backups, exist_ok=True)
        shutil.copy2(target, os.path.join(paths.backups, time.strftime("settings-%Y%m%d-%H%M%S.json")))
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    if os.path.exists(target):
        shutil.copymode(target, tmp)
    os.replace(tmp, target)
    return True


# --------------------------------------------------------------------------- CLI


def describe(s: Status) -> str:
    at = f" ({s.version[:7]})" if s.version and s.state != "linked" else ""
    text = {
        "current": f"up to date{at}",
        "outdated": f"{len(s.commits)} commit(s) behind main{at}",
        "unmerged": f"installed from a branch that is not in main{at}; {len(s.files)} file(s) differ from main",
        "modified": f"matches no version in the repository (edited here?); {len(s.files)} file(s) differ from main",
        "linked": f"symbolic link to {s.version}; not touched",
        "missing": "not installed; to install: update_skills.py " + s.name,
    }[s.state]
    lines = [f"{s.name}: {text}"] + [f"    {c}" for c in s.commits]
    lines += [f"    {f}" for f in s.files[:10]]
    if len(s.files) > 10:
        lines.append(f"    … and {len(s.files) - 10} more")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Updates the installed skills from antunius/skills.")
    ap.add_argument("skills", nargs="*", help="skills to update; default: every installed one")
    ap.add_argument("--check", action="store_true", help="only shows what would change")
    ap.add_argument("--force", action="store_true", help="also replaces named skills that are unmerged or modified (with backup)")
    ap.add_argument("--rollback", metavar="SKILL", help="back to the version before the last update")
    ap.add_argument("--install-hook", action="store_true", help="warns at the start of a session when there is a new version")
    ap.add_argument("--remove-hook", action="store_true")
    ap.add_argument("--install-schedule", action="store_true", help=f"updates every day at {HOUR}:00 (macOS)")
    ap.add_argument("--remove-schedule", action="store_true")
    ap.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--notify", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--repo", default=REPO_URL, help=argparse.SUPPRESS)
    ap.add_argument("--config-dir", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.force and not args.skills:
        ap.error("--force needs the name of the skill: it replaces work that is not in main")

    paths = Paths(os.path.expanduser(args.config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"))
    repo = Repo(paths.repo, args.repo)
    if args.notify:
        notify(repo, paths)
        return 0
    if args.scheduled:
        return scheduled(repo, paths)
    try:
        if args.install_schedule or args.remove_schedule:
            changed = set_schedule(paths, args.install_schedule, args.repo)
            print(f"schedule {'installed' if args.install_schedule else 'removed'}: {paths.plist}" if changed
                  else "nothing to change: there is no schedule")
            return 0
        if args.install_hook or args.remove_hook:
            changed = set_hook(paths, args.install_hook)
            print(f"{'hook ' + ('installed' if args.install_hook else 'removed') if changed else 'nothing to change'}: "
                  f"{paths.settings}")
            return 0
        with locked(paths):
            if args.rollback:
                if os.path.basename(args.rollback) != args.rollback or args.rollback.startswith("."):
                    raise UpdateError(f"invalid name: {args.rollback}")
                print(f"{args.rollback}: back to the backup {rollback(paths, args.rollback)}")
                return 0
            run = Run(check=args.check, force=args.force)
            update(repo, paths, args.skills, run)
            return 1 if run.kept else 0
    except (UpdateError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def update(repo: Repo, paths: Paths, names: List[str], run: Run) -> None:
    repo.fetch()
    available = repo.skills()
    unknown = [n for n in names if n not in available]
    if unknown:
        raise UpdateError(f"not in {BRANCH}: {', '.join(unknown)} (available: {', '.join(available)})")
    held = read_json(paths.held)
    for name in names or available:
        s = status(repo, paths, name)
        print(describe(s))
        go = s.state == "outdated" or (s.state == "missing" and name in names) or \
            (s.state in ("unmerged", "modified") and run.force)
        if s.state in ("unmerged", "modified") and not run.force:
            run.kept.append(f"{name} ({s.state})")
            print(f"  → kept. To replace it with main (a backup is made): update_skills.py {name} --force")
        elif go and run.scheduled and name in held:
            print(f"  → kept: it was rolled back. To update it again: update_skills.py {name}")
        elif go and run.check:
            print("  → would be updated")
        elif go:
            backup = install(repo, paths, name)
            run.updated.append(name)
            if held.pop(name, None):
                write_json(paths.held, held)
            print("  → installed" if not backup else f"  → updated; previous version in {backup}")


if __name__ == "__main__":
    sys.exit(main())
