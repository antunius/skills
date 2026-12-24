#!/usr/bin/env python3
"""Updates the skills installed in ~/.claude/skills from the main branch of antunius/skills.

    python3 update_skills.py --check                  # what would change; writes nothing in the skills
    python3 update_skills.py                          # updates the installed skills that are outdated
    python3 update_skills.py observability [--force]  # one skill (installs it if missing)
    python3 update_skills.py --rollback observability # back to the version before the last update
    python3 update_skills.py --install-hook           # warns at the start of a session when there is a new version

Every installed copy is compared, by content, with the history of the repository:

  current     same as main
  outdated    an earlier version of main → updated
  unmerged    a version from a branch that is not in main → kept, unless --force
  modified    matches no version (edited by hand) → kept, unless --force
  linked      a symbolic link (development setup) → never touched
  missing     in the repository but not installed → installed only when named

Nothing is deleted: the replaced version goes to ~/.claude/skills-update/backups. Skills that are not in the repository
are never read or changed. Requires git and Python 3.9+; no other dependency.
Exit codes: 0 ok · 1 something was kept and needs a decision · 2 error (network, git, permissions).
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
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


class UpdateError(RuntimeError):
    pass


@dataclass
class Status:
    name: str
    state: str
    version: str = ""                                    # commit the installed copy matches
    commits: List[str] = field(default_factory=list)     # what main has that the copy does not
    files: List[str] = field(default_factory=list)       # files that differ (unmerged/modified)


class Paths:
    def __init__(self, config_dir: str):
        self.config = config_dir
        self.skills = os.path.join(config_dir, "skills")
        self.home = os.path.join(config_dir, "skills-update")      # outside skills/: a backup must not load as a skill
        self.repo = os.path.join(self.home, "repo.git")
        self.backups = os.path.join(self.home, "backups")
        self.last_check = os.path.join(self.home, "last-check")
        self.settings = os.path.join(config_dir, "settings.json")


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
    return saved[-1]


# --------------------------------------------------------------------------- session hook


def notify(repo: Repo, paths: Paths) -> None:
    """SessionStart: one line for the user if there is a new version. Never blocks or fails the session."""
    try:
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
    try:
        if args.install_hook or args.remove_hook:
            changed = set_hook(paths, args.install_hook)
            print(f"{'hook ' + ('installed' if args.install_hook else 'removed') if changed else 'nothing to change'}: "
                  f"{paths.settings}")
            return 0
        os.makedirs(paths.home, exist_ok=True)
        with open(os.path.join(paths.home, "lock"), "w", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise UpdateError("another update is running") from None
            if args.rollback:
                if os.path.basename(args.rollback) != args.rollback or args.rollback.startswith("."):
                    raise UpdateError(f"invalid name: {args.rollback}")
                print(f"{args.rollback}: back to the backup {rollback(paths, args.rollback)}")
                return 0
            return update(repo, paths, args)
    except (UpdateError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def update(repo: Repo, paths: Paths, args: argparse.Namespace) -> int:
    repo.fetch()
    available = repo.skills()
    unknown = [n for n in args.skills if n not in available]
    if unknown:
        raise UpdateError(f"not in {BRANCH}: {', '.join(unknown)} (available: {', '.join(available)})")
    kept = 0
    for name in args.skills or available:
        s = status(repo, paths, name)
        print(describe(s))
        go = s.state == "outdated" or (s.state == "missing" and name in args.skills) or \
            (s.state in ("unmerged", "modified") and args.force)
        if s.state in ("unmerged", "modified") and not args.force:
            kept += 1
            print(f"  → kept. To replace it with main (a backup is made): update_skills.py {name} --force")
        elif go and args.check:
            print("  → would be updated")
        elif go:
            backup = install(repo, paths, name)
            print("  → installed" if not backup else f"  → updated; previous version in {backup}")
    return 1 if kept else 0


if __name__ == "__main__":
    sys.exit(main())
