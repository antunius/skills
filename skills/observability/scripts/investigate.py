#!/usr/bin/env python3
"""First checks of an alert, run instead of read: each hypothesis of the runbook is a query with a condition.

    python scripts/investigate.py --alert CheckoutErrorBudgetBurnFast --prometheus http://localhost:9090
    python scripts/investigate.py --alert ... --at 2026-12-20T14:00Z      # against a past incident: does it find the cause?
    python scripts/investigate.py --validate observability/runbooks       # only the files, without a server

Reads <runbooks>/*.checks.yaml (templates/runbook.checks.yaml). Only runs queries: "then" is text for a person and is
never executed.

  MATCH    the condition is true: a lead to confirm, not proof of the cause
  no       the condition is false at that moment
  no data  the query returned nothing: the hypothesis is still OPEN, neither confirmed nor ruled out

Exit code: 0 some hypothesis matched, 1 none matched, 2 invalid file or nothing could be read.
"""
from __future__ import annotations

import argparse
import json
import math
import operator
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import obs_yaml  # noqa: E402
from prom import Prometheus, PromError, iso, seconds, timestamp  # noqa: E402

OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq, "!=": operator.ne}
WHEN = re.compile(r"^\s*(>=|<=|==|!=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$")
REQUIRED = ("name", "query", "when", "means", "then")
MATCH, NO, NO_DATA = "MATCH", "no", "no data"


@dataclass
class Check:
    alert: str
    name: str
    query: str
    when: str
    means: str
    then: str
    compared_to: str = ""
    file: str = ""


@dataclass
class Result:
    status: str
    check: Check
    value: Optional[float] = None
    before: Optional[float] = None
    labels: str = ""
    reason: str = ""


def load_checks(paths: List[str]) -> Tuple[List[Check], List[str]]:
    """Every check of the *.checks.yaml files, and what is wrong with them."""
    files = []
    for p in paths:
        if os.path.isfile(p):
            files.append(p)
        for folder, _, names in os.walk(p):
            files += [os.path.join(folder, n) for n in sorted(names) if n.endswith((".checks.yaml", ".checks.yml"))]
    checks, errors = [], []
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                doc = obs_yaml.load(fh.read())
        except Exception as e:  # PyYAML and the minimal parser raise different types
            errors.append(f"{path}: could not be read ({str(e).splitlines()[0]})")
            continue
        doc = doc if isinstance(doc, dict) else {}
        alerts = doc.get("alert") if isinstance(doc.get("alert"), list) else [doc.get("alert")]
        items = doc.get("checks")
        if not all(alerts) or not isinstance(items, list) or not items:
            errors.append(f"{path}: needs alert and at least one item in checks")
            continue
        for i, c in enumerate(items, 1):
            c = c if isinstance(c, dict) else {}
            where = f"{path}: check {i}"
            missing = [k for k in REQUIRED if not str(c.get(k) or "").strip()]
            if missing:
                errors.append(f"{where} without {', '.join(missing)}")
                continue
            if not WHEN.match(str(c["when"])):
                errors.append(f"{where}: when must be a comparison with a number, e.g. \"> 0.05\"")
                continue
            try:
                seconds(c.get("compared_to"))
            except PromError as e:
                errors.append(f"{where}: compared_to: {e}")
                continue
            checks += [Check(str(a), *(str(c[k]).strip() for k in REQUIRED), str(c.get("compared_to") or ""), path) for a in alerts]
    return checks, errors


def ratio(now: float, before: float) -> float:
    if before:
        return now / before
    return math.inf if now > 0 else 1.0


def evaluate(check: Check, prom: Prometheus, at: float) -> Result:
    op, limit = WHEN.match(check.when).groups()  # type: ignore[union-attr]
    try:
        found = [(labels, v, None) for labels, v in prom.query(check.query, at)]
        if check.compared_to and found:
            past = {tuple(sorted(labels.items())): v for labels, v in prom.query(check.query, at - seconds(check.compared_to))}
            found = [(labels, v, past[k]) for labels, v, _ in found if (k := tuple(sorted(labels.items()))) in past]
            if not found:
                return Result(NO_DATA, check, reason=f"nothing to compare with {check.compared_to} before")
    except PromError as e:
        return Result(NO_DATA, check, reason=str(e))
    if not found:
        return Result(NO_DATA, check, reason="the query returned nothing: wrong metric or label, or no event to count")

    def measured(item: Tuple[Dict[str, str], float, Optional[float]]) -> float:
        return item[1] if item[2] is None else ratio(item[1], item[2])

    hits = [x for x in found if OPS[op](measured(x), float(limit))]
    # the series that says the most: the worst among those that match, or the closest to matching
    labels, now, before = (min if op.startswith("<") else max)(hits or found, key=measured)
    text = ", ".join(f"{k}={v}" for k, v in sorted(labels.items()) if k != "__name__")
    return Result(MATCH if hits else NO, check, now, before, text)


def shown(r: Result) -> str:
    if r.value is None:
        return r.reason
    text = f"{r.value:.4g}" + (f" (was {r.before:.4g} {r.check.compared_to} before)" if r.before is not None else "")
    return f"{text}, expected {r.check.when}" + ("x" if r.before is not None else "") + (f" [{r.labels}]" if r.labels else "")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Runs the first checks of an alert and shows which hypotheses match. Read-only.")
    ap.add_argument("--alert", help="alertname that fired")
    ap.add_argument("--runbooks", nargs="+", default=["observability/runbooks"], help="files or folders with *.checks.yaml")
    ap.add_argument("--prometheus", help="address of Prometheus, Mimir, Thanos… (token in PROMETHEUS_TOKEN)")
    ap.add_argument("--at", help="moment to look at, ISO 8601 (default: now)")
    ap.add_argument("--validate", nargs="+", metavar="PATH", help="only check the files")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    if not args.validate and not (args.alert and args.prometheus):
        ap.error("give --alert and --prometheus, or --validate")
    paths = args.validate or args.runbooks
    for p in paths:
        if not os.path.exists(p):
            ap.error(f"{p} does not exist")

    checks, errors = load_checks(paths)
    for e in errors:
        print(f"INVALID  {e}", file=sys.stderr)
    if args.validate:
        print(f"{len(checks)} check(s) for {len({c.alert for c in checks})} alert(s), {len(errors)} error(s)")
        return 2 if errors or not checks else 0
    mine = [c for c in checks if c.alert == args.alert]
    if not mine:
        print(f"no checks for {args.alert}; follow the runbook and write them afterwards", file=sys.stderr)
        return 2
    try:
        prom, at = Prometheus(args.prometheus), timestamp(args.at) if args.at else time.time()
    except PromError as e:
        print(f"NOT CHECKED  {e}", file=sys.stderr)
        return 2
    results = sorted((evaluate(c, prom, at) for c in mine), key=lambda r: (MATCH, NO_DATA, NO).index(r.status))
    count = {s: sum(r.status == s for r in results) for s in (MATCH, NO, NO_DATA)}
    if args.format == "json":
        def plain(v: Any) -> Any:
            return str(v) if isinstance(v, float) and math.isinf(v) else v
        print(json.dumps({"alert": args.alert, "at": iso(at), "results": [
            {k: plain(v) for k, v in asdict(r).items()} for r in results]}, indent=2))
    else:
        print(f"{args.alert} at {iso(at)}\n")
        for r in results:
            print(f"{r.status:8} {r.check.name}: {shown(r)}")
            if r.status == MATCH:
                print(f"         means: {r.check.means}\n         then:  {r.check.then}")
        print(f"\n{count[MATCH]} match, {count[NO]} no, {count[NO_DATA]} without data (still open). A match is a lead: confirm it "
              "in a trace or a log before acting.")
        if not count[MATCH]:
            print("None of the known causes: slice the errors by route, error.type and version, and add what you find to the checks.")
    return 0 if count[MATCH] else 2 if count[NO_DATA] == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
