#!/usr/bin/env python3
"""Registry of a project's resilience tests (resilience/state.json): what was already analyzed, and what changed since.

    state.py status   <repo>                       only what changed since the last save (exit 0 nothing, 1 something)
    state.py register <repo> --test FILE --covers ENTRY [--covers ...] [--finding R1]
    state.py results  <repo>                       last run of test.sh against the saved one
    state.py save     <repo> [--reviewed ENTRY|all] [--skip 'ENTRY=reason']
    state.py forget   <repo> --test FILE           after the person confirmed the removal; does not delete the file

ENTRY is an endpoint, listener or job as printed by `status` (Class.method). --reviewed and --skip accept `*`.
Line numbers, comments and spacing are not compared: moving code around is not a change.
Exit: 0 ok · 1 there are changes, or save refused · 2 invalid input.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import failure_points  # noqa: E402
import scan_risks as sr  # noqa: E402

VERSION = 1
SKILL = os.path.dirname(HERE)
LIMIT = 15                                      # lines per section of `status`
# project file (inside resilience/) → file of the skill it was copied from
COPIED = {
    "bin/chaos.py": "scripts/chaos.py", "bin/flow_plan.py": "scripts/flow_plan.py", "bin/res_yaml.py": "scripts/res_yaml.py",
    "up.sh": "templates/local/up.sh", "test.sh": "templates/local/test.sh", "down.sh": "templates/local/down.sh",
}
ENVIRONMENT = re.compile(
    r"(?:^|/)(?:pom\.xml|(?:build|settings)\.gradle(?:\.kts)?|gradle\.properties|libs\.versions\.toml|Dockerfile[^/]*|"
    r"(?:docker-)?compose[^/]*\.ya?ml|(?:application|bootstrap)[^/]*\.(?:ya?ml|properties)|[^/]+\.sql|openapi[^/]*|asyncapi[^/]*)$|"
    r"/db/(?:migration|changelog)/")
TOKEN = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*[\s\S]*?\*/|\s+')
TYPE = re.compile(r"\b(?:class|interface|record|enum|object)\s+([A-Z]\w*)")
DLT = re.compile(r"(?:[.-](?:dlt|dlq|retry)(?:-\d+)?)+$", re.I)
VERDICT_BAD = ("INCONCLUSIVE", "DID NOT RUN")


class StateError(Exception):
    """Invalid input: message for the person, exit 2."""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def code_digest(text: str) -> str:
    """Ignores comments and spacing, but not what is inside strings."""
    def keep(m: "re.Match[str]") -> str:
        t = m.group(0)
        return t if t[0] in "\"'" else " "
    text = TOKEN.sub(keep, text)
    return digest(re.sub(r" ?([^\w\"' ]) ?", r"\1", re.sub(r" +", " ", text)).strip())


# --------------------------------------------------------------------------- what the project looks like now


def fact(p: Any) -> str:
    """One external call in one line, without file or line number."""
    text = f"{p.kind} {p.operation} {p.label} · error: {p.error} · timeout: {p.timeout}"
    text += f" · after: {', '.join(p.done)}" if p.done else ""
    text += f" · undone: {', '.join(p.rolled_back)}" if p.rolled_back else ""
    text += " · in a transaction" if p.transaction else ""
    notes = [n for n in p.notes if n != "in a transaction"]
    return re.sub(r":\d+", "", text + (f" · {', '.join(notes)}" if notes else ""))


def reachable(sources: List[Any]) -> Any:
    """file → every project file it can reach through the types it mentions (and the classes that implement them)."""
    owner: Dict[str, Set[str]] = {}
    masked = {s.rel: s.masked for s in sources}
    for s in sources:
        for name in TYPE.findall(s.masked):
            owner.setdefault(name, set()).add(s.rel)
    uses: Dict[str, Set[str]] = {}
    for rel, text in masked.items():
        uses[rel] = {f for name in set(re.findall(r"\b[A-Z]\w*", text)) for f in owner.get(name, ())}
        heads = re.findall(r"\b(?:class|record|enum)\s+\w+[^{;]*", text)
        for name in {n for h in heads if re.search(r"\b(?:implements|extends)\b|:", h) for n in re.findall(r"\b[A-Z]\w*", h)[1:]}:
            for f in owner.get(name, ()):
                uses.setdefault(f, set()).add(rel)          # interface → implementation

    def walk(start: Iterable[str]) -> List[str]:
        seen, todo = set(), list(start)
        while todo:
            f = todo.pop()
            if f in masked and f not in seen:
                seen.add(f)
                todo += uses.get(f, ())
        return sorted(seen)
    return walk


def snapshot(repo: str, folder: str) -> Dict[str, Any]:
    """Entry points, code, findings and environment of the repository, ready to compare."""
    scanner = sr.Scanner(repo)
    scanner.scan()
    inv = failure_points.collect(scanner)
    walk = reachable(scanner.sources)
    long_flows = {(f.entry, f.file): [s.label for s in f.steps] for f in scanner.flows() if f.units() > 1}
    entries: Dict[str, Any] = {}
    for f in inv.flows:
        name = f.entry if f.entry not in entries else f"{f.entry}@{f.file}"
        base, n = name, 2
        while name in entries:                              # overloads in the same file
            name, n = f"{base}#{n}", n + 1
        entries[name] = {"trigger": f.trigger, "file": f.file, "facts": [fact(p) for p in f.points],
                         "steps": long_flows.get((f.entry, f.file), []),
                         "files": walk([f.file] + [p.file for p in f.points])}
    risks = {re.sub(r":\d+", "", f"{f.id} {f.file}: {f.message.split(' — ')[0]}") for f in scanner.findings}
    risks |= {f"NO-ENTRY {p.file}: {p.kind} {p.operation} {p.label}" for p in inv.unreached}
    env = {}
    for path in sr.iter_files(repo, False):
        rel = os.path.relpath(path, repo).replace(os.sep, "/")
        if not rel.startswith(folder + "/") and ENVIRONMENT.search("/" + rel):
            env[rel] = digest(read(path))
    return {"entries": entries, "code": {s.rel: code_digest(s.text) for s in scanner.sources}, "risks": sorted(risks),
            "environment": env, "warnings": scanner.warnings, "text": "\n".join(s.text for s in scanner.sources),
            "config": "\n".join(read(os.path.join(repo, f)) for f in scanner.config.files)}


def copied(base: str) -> Dict[str, Dict[str, str]]:
    out = {}
    for mine, original in COPIED.items():
        path = os.path.join(base, mine)
        if os.path.isfile(path):
            out[mine] = {"project": digest(read(path)), "skill": digest(read(os.path.join(SKILL, original)))}
    return out


def tests_on_disk(repo: str, folder: str) -> List[str]:
    """Scenarios, flows and the Java tests of this skill, relative to the repository."""
    out = []
    for kind in ("scenarios", "flows"):
        d = os.path.join(repo, folder, kind)
        if os.path.isdir(d):
            out += [f"{folder}/{kind}/{f}" for f in sorted(os.listdir(d)) if f.endswith((".yaml", ".yml"))]
    for path in sr.iter_files(repo, True):
        rel = os.path.relpath(path, repo).replace(os.sep, "/")
        if "src/test/" in rel and rel.endswith((".java", ".kt")):
            text = read(path)
            if "@Test" in text and (re.search(r"@KnownFailure\s*\(", text) or "/resilience/" in rel.split("src/test/", 1)[1]):
                out.append(rel)
    return out


def kind_of(test: str) -> str:
    return "flow" if "/flows/" in test else "scenario" if "/scenarios/" in test else "java"


# --------------------------------------------------------------------------- stubs and topics


def topic_problems(base: str, now: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(topics in the code without a line in topics.txt, lines nothing mentions any more)."""
    path = os.path.join(base, "topics.txt")
    if not os.path.isfile(path):
        return [], []
    listed = [ln.split("#")[0].split()[0] for ln in read(path).splitlines() if ln.split("#")[0].strip()]
    code = now["text"]
    used = set()
    for block in re.findall(r"@KafkaListener\s*\(([^)]*)\)", code):
        for m in re.finditer(r"\b(?:topics|value)\s*=\s*(\{[^}]*\}|\[[^\]]*\]|\"[^\"]*\")", block):
            used |= set(re.findall(r'"([\w.-]+)"', m.group(1)))
    used |= set(re.findall(r'(?i)kafka\w*\s*\.\s*send\s*\(\s*"([\w.-]+)"', code))
    everything = code + "\n" + now["config"]
    unused = [t for t in listed if t not in everything and DLT.sub("", t) not in everything]
    return sorted(used - set(listed)), unused


def unused_stubs(base: str, now: Dict[str, Any]) -> List[str]:
    """Healthy stubs whose path no longer appears in the code or in the configuration."""
    folder, out = os.path.join(base, "wiremock", "mappings", "ok"), []
    everything = now["text"] + "\n" + now["config"]
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        try:
            data = json.loads(read(os.path.join(folder, name)))
        except ValueError:
            continue
        for s in data.get("mappings", [data]) if isinstance(data, dict) else []:
            req = s.get("request") or {}
            path = next((str(req[k]) for k in ("urlPath", "url", "urlPathPattern", "urlPattern", "urlPathTemplate") if req.get(k)), "")
            words = re.findall(r"(?<![\\\[{])\b[A-Za-z][\w-]{2,}", path.split("?")[0])
            if words and not any(w in everything for w in words):
                out.append(f"{name}: {req.get('method', 'ANY')} {path}")
    return out


# --------------------------------------------------------------------------- registry


def load(base: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """(state, warning). An unreadable or unknown registry counts as none, and nothing is deleted."""
    path = os.path.join(base, "state.json")
    if not os.path.isfile(path):
        return None, ""
    try:
        data = json.loads(read(path))
        if data.get("version") != VERSION:
            return None, f"state.json has version {data.get('version')!r} and this skill knows {VERSION}: treated as if there were no registry"
        for key, kind in (("entries", dict), ("code", dict), ("environment", dict), ("copied", dict), ("risks", list), ("tests", dict)):
            if not isinstance(data.get(key), kind):
                raise ValueError(f"'{key}' missing or invalid")
        return data, ""
    except (ValueError, AttributeError) as exc:
        return None, f"state.json cannot be read ({exc}): treated as if there were no registry"


def write(base: str, state: Dict[str, Any]) -> None:
    path = os.path.join(base, "state.json")
    os.makedirs(base, exist_ok=True)
    if os.path.isfile(path) and load(base)[0] is None:
        os.replace(path, path + ".bad")
        print("the unreadable registry was kept as state.json.bad")
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(path + ".tmp", path)


def empty() -> Dict[str, Any]:
    return {"version": VERSION, "entries": {}, "code": {}, "environment": {}, "copied": {}, "risks": [], "warnings": [], "tests": {}}


def compare(old: Dict[str, Any], now: Dict[str, Any], base: str, repo: str, folder: str) -> Dict[str, Any]:
    """Every difference between the registry and the project."""
    before, after = old["entries"], now["entries"]
    new, gone = [e for e in after if e not in before], [e for e in before if e not in after]
    moved = {}
    for g in gone:
        same = [n for n in new if after[n]["facts"] == before[g]["facts"] and after[n]["trigger"] == before[g]["trigger"]]
        rivals = [x for x in gone if before[x]["facts"] == before[g]["facts"] and before[x]["trigger"] == before[g]["trigger"]]
        if len(same) == 1 and len(rivals) == 1:
            moved[g] = same[0]
    changed = {e: ([f for f in before[e]["facts"] if f not in after[e]["facts"]], [f for f in after[e]["facts"] if f not in before[e]["facts"]])
               for e in after if e in before and (after[e]["facts"] != before[e]["facts"] or after[e]["trigger"] != before[e]["trigger"])}
    files = {f for f in set(old["code"]) | set(now["code"]) if old["code"].get(f) != now["code"].get(f)}
    touched: Dict[str, List[str]] = {}
    for e in after:
        if e in before and e not in changed:
            for f in sorted(files & (set(after[e]["files"]) | set(before[e]["files"]))):
                touched.setdefault(f, []).append(e)
    disk = tests_on_disk(repo, folder)
    tests = old["tests"]
    files_now = copied(base)
    known = old.get("warnings")                       # a registry from before they were saved does not have it
    runner = []
    for name, h in files_now.items():
        was = old["copied"].get(name)
        if h["project"] == h["skill"] or (was and was["skill"] == h["skill"]):
            continue
        edited = not was or was["project"] != was["skill"] or was["project"] != h["project"]
        runner.append(f"{name}: the skill has a newer version; " + ("the project's copy was adjusted: merge by hand" if edited else "copy it over"))
    missing_topics, unused_topics = topic_problems(base, now)
    return {
        "new": [e for e in new if e not in moved.values()], "changed": changed, "touched": touched, "moved": moved,
        "gone": [g for g in gone if g not in moved],
        "obsolete": [t for t, v in tests.items() if v["covers"] and not any(moved.get(c, c) in after for c in v["covers"])],
        "partly": {t: [c for c in v["covers"] if moved.get(c, c) not in after] for t, v in tests.items()
                   if any(moved.get(c, c) in after for c in v["covers"]) and any(moved.get(c, c) not in after for c in v["covers"])},
        "missing": [t for t in tests if not os.path.isfile(os.path.join(repo, t))],
        "unregistered": [t for t in disk if t not in tests],
        "environment": sorted(f for f in set(old["environment"]) | set(now["environment"])
                              if old["environment"].get(f) != now["environment"].get(f)),
        "runner": runner, "new_risks": [r for r in now["risks"] if r not in old["risks"]],
        "gone_risks": [r for r in old["risks"] if r not in now["risks"]],
        "new_warnings": [w for w in now["warnings"] if not isinstance(known, list) or w not in known],
        "missing_topics": missing_topics, "unused": [f"topics.txt: {t}" for t in unused_topics]
        + [f"wiremock/mappings/ok/{s}" for s in unused_stubs(base, now)],
    }


def covering(tests: Dict[str, Any], entry: str) -> List[str]:
    return sorted(t for t, v in tests.items() if entry in v["covers"])


# --------------------------------------------------------------------------- commands


def section(out: List[str], title: str, lines: List[str], limit: int) -> None:
    if lines:
        out.append(f"\n{title} ({len(lines)})")
        out += [f"  {ln}" for ln in lines[:limit]]
        if len(lines) > limit:
            out.append(f"  … and {len(lines) - limit} more (--limit 0 shows all)")


def cmd_status(args: argparse.Namespace, repo: str, base: str) -> int:
    state, warning = load(base)
    if not os.path.isdir(base):
        print(f"FIRST RUN: {args.dir}/ does not exist. Follow the full flow of the mode, then `state.py save`.")
        return 1
    if warning:
        print(f"warning: {warning}")
    now = snapshot(repo, args.dir)
    limit = args.limit or 10 ** 9
    if state is None:
        disk = tests_on_disk(repo, args.dir)
        out = [f"NO REGISTRY: {args.dir}/ exists, with {len(disk)} test(s) and {len(now['entries'])} entry point(s) in the code.",
               "Do not recreate what exists: read each test, link it with `state.py register`, fill in what is missing, then `state.py save`."]
        section(out, "tests found", disk, limit)
        section(out, "entry points", [f"{e} [{v['trigger']}] {v['file']} — {len(v['facts'])} external call(s)" for e, v in now["entries"].items()], limit)
        print("\n".join(out))
        return 1
    d = compare(state, now, base, repo, args.dir)
    tests = state["tests"]
    by_kind = {k: sum(1 for t in tests if kind_of(t) == k) for k in ("scenario", "flow", "java")}
    skipped = sum(1 for e in state["entries"].values() if e.get("skip"))
    out = [f"registry of {state.get('saved_at', '?')} at commit {state.get('commit') or '?'}: {len(now['entries'])} entry point(s), "
           f"{by_kind['scenario']} scenario(s), {by_kind['flow']} flow(s), {by_kind['java']} Java test(s), {skipped} entry point(s) not tested, with a reason"]
    head = len(out)
    linked = lambda e: ", ".join(covering(tests, e)) or "no test"  # noqa: E731

    def to_read(e: str) -> str:
        names = [os.path.basename(f) for f in now["entries"][e]["files"]]
        return "      read only: " + ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")
    def step_by_step(e: str) -> str:
        steps = now["entries"][e]["steps"]
        if not steps or any(kind_of(t) == "flow" for t in covering(tests, e)):
            return ""
        return (f"\n      {len(steps)} effects that do not all commit together ({', '.join(steps[:limit])}): needs a flow in {args.dir}/flows/, "
                "every step failing once, crash midway and duplicate included")
    section(out, "NEW: analyze and create the tests",
            [f"{e} [{now['entries'][e]['trigger']}] {now['entries'][e]['file']} — {len(now['entries'][e]['facts'])} external call(s)\n{to_read(e)}{step_by_step(e)}"
             for e in d["new"]], limit)
    lines = []
    for e, (minus, plus) in d["changed"].items():
        diff = [f"- {f}" for f in minus] + [f"+ {f}" for f in plus] or ["same calls, in another order or with another trigger"]
        if len(diff) > limit:
            diff = diff[:limit] + [f"… and {len(diff) - limit} more"]
        lines.append("\n      ".join([f"{e} → {linked(e)}"] + diff) + "\n" + to_read(e) + step_by_step(e))
    section(out, "CHANGED: read the entry point again and update its tests", lines, limit)
    if d["touched"]:
        section(out, f"TOUCHED: read only `git diff {state.get('commit') or ''}` of these files; request/response classes also mean the stub",
                [f"{f} → {', '.join(es[:3])}{f' and {len(es) - 3} more' if len(es) > 3 else ''}" for f, es in d["touched"].items()], limit)
    section(out, "MOVED: `save` updates the link", [f"{a} → {b}" for a, b in d["moved"].items()], limit)
    section(out, "NEW RISKS from scan_risks.py", d["new_risks"], limit)
    section(out, "RISKS NO LONGER FOUND", d["gone_risks"], limit)
    section(out, "OBSOLETE: confirm in the code, list for the person and ASK before removing",
            [f"{t} (covered {', '.join(tests[t]['covers'])})" for t in d["obsolete"]] + d["unused"], limit)
    section(out, "PARTLY OBSOLETE: update", [f"{t}: no longer exists: {', '.join(c)}" for t, c in d["partly"].items()], limit)
    section(out, "ENTRY POINTS THAT ARE GONE", d["gone"], limit)
    section(out, "MISSING FILE: ask whether to write it again or `forget` it", d["missing"], limit)
    section(out, "NOT REGISTERED: link with `register`", d["unregistered"], limit)
    section(out, "TOPICS in the code without a line in topics.txt", d["missing_topics"], limit)
    section(out, "ENVIRONMENT: check whether compose, stubs or seed.sql have to follow", d["environment"], limit)
    section(out, "RUNNER", d["runner"], limit)
    section(out, "NEW WARNINGS: what the scan could not verify", d["new_warnings"], limit)
    if len(out) == head:
        print(out[0] + "\nNO CHANGES. Do not read references or code: run every test (references/returning.md).")
        return 0
    print("\n".join(out))
    return 1


def rel_test(repo: str, test: str) -> str:
    path = test if os.path.isabs(test) else os.path.join(repo, test)
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(repo)).replace(os.sep, "/")
    if rel.startswith("../"):
        raise StateError(f"test outside the repository: {test}")
    return rel


def cmd_register(args: argparse.Namespace, repo: str, base: str) -> int:
    state = load(base)[0] or empty()
    test = rel_test(repo, args.test)
    if not os.path.isfile(os.path.join(repo, test)):
        raise StateError(f"test not found: {test}")
    known = set(snapshot(repo, args.dir)["entries"])
    unknown = [c for c in args.covers if c not in known]
    if unknown:
        raise StateError(f"unknown entry point: {', '.join(unknown)}. Known: {', '.join(sorted(known)) or 'none'}")
    entry = state["tests"].get(test, {"results": {}})
    entry.update(kind=kind_of(test), covers=sorted(set(args.covers)))
    if args.finding:
        entry["finding"] = args.finding
    state["tests"][test] = entry
    write(base, state)
    print(f"registered: {test} → {', '.join(entry['covers'])}")
    if entry["kind"] == "java" and "/resilience/" not in test.split("src/test/", 1)[-1]:
        print("  note: the tests of this skill go in src/test/java/<package>/resilience/. Move it, unless it needs a package-private class "
              "or existed before")
    return 0


def cmd_forget(args: argparse.Namespace, repo: str, base: str) -> int:
    state, warning = load(base)
    if state is None:
        raise StateError(warning or "there is no registry")
    test = rel_test(repo, args.test)
    if test not in state["tests"]:
        raise StateError(f"not registered: {test}")
    del state["tests"][test]
    write(base, state)
    print(f"forgotten: {test}" + ("; the file is still there" if os.path.exists(os.path.join(repo, test)) else ""))
    return 0


def last_results(base: str, folder: str) -> Dict[str, Dict[str, Dict[str, str]]]:
    """results/last.tsv, written by test.sh → {test file: {scenario: {verdict, report, at}}}."""
    path, out = os.path.join(base, "results", "last.tsv"), {}
    if os.path.isfile(path):
        for line in read(path).splitlines():
            cols = line.split("\t")
            if len(cols) == 4:
                flow, _, name = cols[0].rpartition("/")
                test = f"{folder}/flows/{flow}.yaml" if flow else f"{folder}/scenarios/{name}.yaml"
                out.setdefault(test, {})[name] = {"verdict": cols[1], "report": cols[2], "at": cols[3]}
    return out


def cmd_results(args: argparse.Namespace, repo: str, base: str) -> int:
    state = load(base)[0] or empty()
    last = last_results(base, args.dir)
    if not last:
        raise StateError(f"no run recorded in {args.dir}/results/last.tsv: run ./{args.dir}/test.sh --all --quiet")
    known = {(n, r.get("at"), r["verdict"]) for t in state["tests"].values() for n, r in (t.get("results") or {}).items()}
    if all((n, r["at"], r["verdict"]) in known for runs in last.values() for n, r in runs.items()):
        print(f"NO NEW RUN since the last save: the results in last.tsv are from {max(r['at'] for v in last.values() for r in v.values())} "
              "and prove nothing about now.")
        return 1
    same, diff, bad = 0, [], []
    for test, runs in last.items():
        saved = (state["tests"].get(test) or {}).get("results") or {}
        for name, r in runs.items():
            was = (saved.get(name) or {}).get("verdict")
            line = f"{name}: {was or 'never ran'} → {r['verdict']} ({r['report']})"
            if r["verdict"] in VERDICT_BAD:
                bad.append(line)
            elif was != r["verdict"]:
                diff.append(line)
            else:
                same += 1
    not_run = [t for t in state["tests"] if kind_of(t) != "java" and t not in last]
    counts: Dict[str, int] = {}
    for runs in last.values():
        for r in runs.values():
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    out = [", ".join(f"{n} {v}" for v, n in sorted(counts.items())) + f"; {same} the same as in the last save"]
    limit = args.limit or 10 ** 9
    section(out, "DIFFERENT: read the report", diff, limit)
    section(out, "PROVED NOTHING: fix the test", bad, limit)
    section(out, "REGISTERED BUT NOT IN THIS RUN", not_run, limit)
    print("\n".join(out))
    return 1 if diff or bad or not_run else 0


def cmd_save(args: argparse.Namespace, repo: str, base: str) -> int:
    if not os.path.isdir(base):
        raise StateError(f"{args.dir}/ does not exist")
    state = load(base)[0] or empty()
    first = not state["entries"]
    now = snapshot(repo, args.dir)
    d = compare(state, now, base, repo, args.dir)
    skips = []
    for s in args.skip:
        pattern, sep, reason = s.partition("=")
        if not sep or not reason.strip():
            raise StateError(f"--skip needs 'ENTRY=reason': {s!r}")
        if not fnmatch.filter(now["entries"], pattern):
            raise StateError(f"--skip matches no entry point: {pattern!r}")
        skips.append((pattern, reason.strip()))
    reviewed = ["*" if r == "all" else r for r in args.reviewed]
    for t in state["tests"].values():
        t["covers"] = sorted({d["moved"].get(c, c) for c in t["covers"]})
    back = {b: a for a, b in d["moved"].items()}
    usable = {t: v for t, v in state["tests"].items() if t not in d["missing"]}
    entries, refused = {}, []
    for e, v in now["entries"].items():
        old = state["entries"].get(back.get(e, e)) or {}
        reason = next((r for p, r in skips if fnmatch.fnmatchcase(e, p)), None)
        if reason is None and e not in d["changed"]:
            reason = old.get("skip")
        tested = covering(usable, e)
        no_flow = next((r for p, r in skips if fnmatch.fnmatchcase(e, p)), None)
        if no_flow is None and (e not in d["changed"] or old.get("steps") == v["steps"]):      # the same effects: the reason still holds
            no_flow = old.get("no_flow")
        missing_flow = bool(v["steps"]) and not any(kind_of(t) == "flow" for t in tested)
        if not tested and not reason:
            refused.append(f"{e}: no test and no reason (register a test or --skip '{e}=reason')")
        elif not first and e in d["changed"] and not any(fnmatch.fnmatchcase(e, r) for r in reviewed) and not any(fnmatch.fnmatchcase(e, p) for p, _ in skips):
            refused.append(f"{e}: changed since the last save; after updating {', '.join(tested) or 'its tests'}, --reviewed '{e}'")
        elif missing_flow and not no_flow and (first or e in d["new"] or e in d["changed"]):
            refused.append(f"{e}: {len(v['steps'])} effects that do not all commit together and no flow test: write {args.dir}/flows/<name>.yaml with every "
                           f"step and register it (it does not have to have run), or --skip '{e}=reason'")
        entries[e] = dict(v, **({"skip": reason} if reason and not tested else {}), **({"no_flow": no_flow} if tested and missing_flow and no_flow else {}))
    if refused:
        print("NOT SAVED:")
        print("\n".join(f"  {r}" for r in refused))
        return 1
    for test, runs in last_results(base, args.dir).items():
        if test in state["tests"]:
            results = state["tests"][test].setdefault("results", {})
            names = set(runs)
            if kind_of(test) == "flow" and any(n.endswith("-00-baseline") for n in names) and len(names) > 1:
                results = {n: r for n, r in results.items() if n in names or os.path.isfile(os.path.join(base, "scenarios", os.path.basename(test)[:-5], n + ".yaml"))}
            for name, r in runs.items():
                results[name] = {"verdict": r["verdict"], "at": r["at"]}
            state["tests"][test]["results"] = results
    state.update(entries=entries, code=now["code"], environment=now["environment"], risks=now["risks"], warnings=now["warnings"], copied=copied(base),
                 saved_at=time.strftime("%Y-%m-%d"), commit=commit_of(repo))
    write(base, state)
    print(f"saved: {len(entries)} entry point(s), {len(state['tests'])} test(s)")
    for a, b in d["moved"].items():
        print(f"  link updated: {a} → {b}")
    if d["obsolete"] or d["missing"]:
        print(f"  still registered, waiting for the person: {', '.join(sorted(set(d['obsolete'] + d['missing'])))}")
    return 0


def commit_of(repo: str) -> str:
    try:
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Registry of a project's resilience tests: what changed since the last run.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, func, text in (("status", cmd_status, "only what changed since the last save"), ("results", cmd_results, "last run against the saved one"),
                             ("register", cmd_register, "links a test to entry points"), ("forget", cmd_forget, "takes a test out of the registry"),
                             ("save", cmd_save, "records the current code and results")):
        p = sub.add_parser(name, help=text)
        p.add_argument("repo")
        p.add_argument("--dir", default="resilience", help="folder of the tests in the project (default: resilience)")
        p.set_defaults(func=func)
        if name in ("status", "results"):
            p.add_argument("--limit", type=int, default=LIMIT, help=f"lines per section (default {LIMIT}; 0 = all)")
        if name in ("register", "forget"):
            p.add_argument("--test", required=True, help="path of the test, relative to the repository")
        if name == "register":
            p.add_argument("--covers", action="append", required=True, help="entry point (repeatable)")
            p.add_argument("--finding", help="finding in audit.md")
        if name == "save":
            p.add_argument("--reviewed", action="append", default=[], help="changed entry point whose tests are up to date, or all")
            p.add_argument("--skip", action="append", default=[], help="'ENTRY=reason' for what is not tested, or has several effects and no flow")
    args = ap.parse_args(argv)
    args.dir = args.dir.strip("/")
    if not os.path.isdir(args.repo):
        print(f"error: directory not found: {args.repo}", file=sys.stderr)
        return 2
    try:
        return args.func(args, args.repo, os.path.join(args.repo, args.dir))
    except StateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
