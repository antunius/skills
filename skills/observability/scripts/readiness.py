#!/usr/bin/env python3
"""Can this service go on call? Joins what the lints know with what only the team knows. Changes nothing.

    python scripts/readiness.py observability/ --service checkout [--answers observability/readiness.yaml]

Result:
  READY             every item verified
  READY WITH RISKS  what is missing has a reason, an owner and a date in the answers file
  NOT READY         something is missing or was not verified; each line says which mode solves it

An item that was not verified never counts as OK. Exit code: 0 ready (with or without risks), 1 not ready, 2 nothing read.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lint_rules  # noqa: E402
import obs_yaml  # noqa: E402

OK, MISSING, UNKNOWN, ACCEPTED = "OK", "MISSING", "NOT VERIFIED", "RISK ACCEPTED"
# answered by the team; the file is templates/readiness.yaml
QUESTIONS = {
    "rotation": "Is there an on-call schedule with a primary and a backup?",
    "notification": "Did a test page reach the phone of whoever is on call?",
    "rollback": "Was the rollback done at least once, and how long does it take?",
    "drill": "Was a real failure injected, and did the alert fire (alert_drill.py)?",
}
# without these nobody finds out about the failure, or nobody answers: a date in the future does not solve it
NEVER_ACCEPTED = {"journeys", "metric", "zero_alert", "owner", "rotation", "notification"}


@dataclass
class Item:
    id: str
    question: str
    status: str
    evidence: str
    fix: str




def only(project: lint_rules.Project, service: str) -> lint_rules.Project:
    """What belongs to the service. What does not say whose it is stays: better a finding too many than a hole."""
    def mine(value: Any) -> bool:
        return not value or str(value).lower() == service.lower()
    project.journeys = [j for j in project.journeys if mine(j.service)]
    project.slos = [s for s in project.slos if mine(s.service)]
    project.alerts = [a for a in project.alerts if mine(a.labels.get("service"))]
    project.postmortems = [p for p in project.postmortems if lint_rules.is_blank(p.header.get("service", "")) or
                           service.lower() in re.split(r"[,\s`]+", p.header["service"].lower())]
    return project


def runbooks(alerts: List[lint_rules.Alert], paths: List[str]) -> Tuple[List[str], List[str]]:
    """(empty or unfilled, not found in the given folders)."""
    local = {}
    for p in paths:
        for folder, _, names in os.walk(p):
            local.update({n: os.path.join(folder, n) for n in names if n.endswith(".md")})
    empty, absent = set(), set()
    for a in alerts:
        name = os.path.basename(urllib.parse.urlsplit(str(a.annotations.get("runbook_url") or "")).path)
        if not name:
            continue                        # ALR-02 already says it
        if name not in local:
            absent.add(f"{a.name} → {name}")
            continue
        with open(local[name], encoding="utf-8", errors="replace") as fh:
            text = re.sub(r"<!--.*?-->", "", fh.read(), flags=re.S)
        prose = "".join(x for x in text.splitlines() if not x.lstrip().startswith(("#", "|--")))
        if len(prose.strip()) < 200 or re.search(r"<(?!https?:|/?\w+/?>)[^>\n]{3,}>", re.sub(r"`[^`\n]*`", "", text)):
            empty.add(f"{a.name} → {name}")
    return sorted(empty), sorted(absent)


def technical(project: lint_rules.Project, findings: List[lint_rules.Finding], paths: List[str]) -> List[Item]:
    def item(id_: str, question: str, codes: Tuple[str, ...], fix: str, exists: Any, absent: str, good: str) -> Item:
        found = [f for f in findings if f.code in codes]
        if found:
            return Item(id_, question, MISSING, "; ".join(f"{f.code} {f.target}: {f.message}" for f in found[:3]) +
                        (f" (+{len(found) - 3})" if len(found) > 3 else ""), fix)
        return Item(id_, question, OK, good, "") if exists else Item(id_, question, UNKNOWN, absent, fix)

    pages = [a for a in project.alerts if str(a.labels.get("severity")).lower() in ("page", "critical")]
    journeys, no_journeys = project.journeys, "no critical journey to check"
    names = ", ".join(j.name for j in journeys)
    out = [
        item("journeys", "Did the team confirm the critical journeys?", ("SLO-08",), "slo", journeys,
             "no critical-journeys.yaml for this service", names),
        item("metric", "Does each journey have a metric?", ("MET-12",), "instrument", journeys, no_journeys,
             ", ".join(j.metric for j in journeys)),
        item("slo", "Does each journey have an SLO on the service's metric?", ("SLO-06", "SLO-07"), "slo",
             journeys and project.slos, no_journeys if not journeys else "no SLO", f"{len(project.slos)} SLO(s)"),
        item("burn_rate", "Does each SLO have burn rate alerts?", ("ALR-04", "ALR-10", "ALR-11"), "alerts", project.slos,
             "no SLO", "every SLO"),
        item("zero_alert", "Is there an alert for when a journey stops?", ("ALR-12",), "alerts", journeys, no_journeys, "every journey"),
        item("failures", "Is there an alert, or a reason, for each extreme failure?", ("ALR-13",), "alerts", journeys, no_journeys,
             "every case"),
        item("rule_tests", "Do the rules have 'fires' and 'does not fire' tests?", ("ALR-14",), "alerts",
             any(a.prometheus and a.labels.get("failure_case") for a in project.alerts),
             "no failure case rule that promtool can test; prove them with the drill", "every failure case"),
        item("owner", "Does each alert have an owner and a runbook link?", ("ALR-02",), "alerts", project.alerts, "no alert",
             f"{len(project.alerts)} alert(s)"),
        item("checks", "Does each page have first checks that run?", ("ALR-17",), "alerts", pages, "no page", f"{len(pages)} page(s)"),
        item("dashboard", "Is there a service dashboard without gaps?", ("DSH-06", "DSH-07", "DSH-08"), "dashboard",
             project.dashboards, "no dashboard JSON in the given folders", ", ".join(d.name for d in project.dashboards)),
        item("postmortems", "Do the postmortems have actions with an owner?", ("INC-01", "INC-02"), "incident", True, "",
             f"{len(project.postmortems)} read"),
    ]
    empty, absent = runbooks(pages, paths)
    question = "Does each page have a runbook that exists and is filled in?"
    out.insert(8, Item("runbooks", question, MISSING, "empty or with placeholders: " + "; ".join(empty), "alerts") if empty else
               Item("runbooks", question, UNKNOWN, "not in the given folders: " + "; ".join(absent) if absent else "no page", "alerts")
               if absent or not pages else Item("runbooks", question, OK, f"{len(pages)} page(s)", ""))
    urgent = [f"{a.get('action')} ({p.name})" for p in project.postmortems for a in p.actions
              if a.get("priority", "").upper() in ("P0", "P1") and a.get("status", "").lower() != "done"]
    question = "Are the P0 and P1 actions of the postmortems done?"
    out.append(Item("open_actions", question, MISSING if urgent else OK, "; ".join(urgent) or "none open", "incident" if urgent else ""))
    unread = [f.target for f in findings if f.code == "UNRESOLVED"]
    if unread:
        out.append(Item("files", "Could every file be read?", UNKNOWN, "; ".join(unread), "audit"))
    return out


def as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def human(doc: Dict[str, Any], today: date, max_age: int) -> List[Item]:
    questions = dict(QUESTIONS)
    for e in doc.get("extra") or []:
        questions[str(e["item"])] = str(e["question"])
    answers = {str(a.get("item")): a for a in doc.get("answers") or [] if isinstance(a, dict)}
    out = []
    for id_, question in questions.items():
        a = answers.get(id_) or {}
        when, evidence = as_date(a.get("date")), str(a.get("evidence") or "")
        fix = "alerts (drill)" if id_ == "drill" else "ask the team"
        if a.get("ok") is False:
            out.append(Item(id_, question, MISSING, evidence or "answered no", fix))
        elif a.get("ok") is not True:
            out.append(Item(id_, question, UNKNOWN, "nobody answered", fix))
        elif not when or when > today or lint_rules.is_blank(evidence):
            out.append(Item(id_, question, UNKNOWN, "answered yes without a valid date and evidence", fix))
        elif today - when > timedelta(days=max_age):
            out.append(Item(id_, question, UNKNOWN, f"last verified on {when}, more than {max_age} days ago", fix))
        else:
            out.append(Item(id_, question, OK, f"{evidence} ({when})", ""))
    return out


def accept(items: List[Item], doc: Dict[str, Any], today: date) -> None:
    risks = {str(r.get("item")): r for r in doc.get("risks") or [] if isinstance(r, dict)}
    for i in items:
        r = risks.get(i.id)
        if not r or i.status == OK:
            continue
        until = as_date(r.get("until"))
        if i.id in NEVER_ACCEPTED:
            i.evidence += " — this risk cannot be accepted"
        elif not until or any(lint_rules.is_blank(str(r.get(k) or "")) for k in ("reason", "owner")):
            i.evidence += " — risk without a reason, an owner or a date"
        elif until < today:
            i.evidence += f" — the accepted risk expired on {until}"
        else:
            i.evidence = f"{i.evidence} — {r['reason']} ({r['owner']}, until {until})"
            i.status = ACCEPTED


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Operational readiness of a service, from its artifacts and the team's answers.")
    ap.add_argument("paths", nargs="+", help="folders with journeys, SLOs, alerts, runbooks and dashboards")
    ap.add_argument("--service", required=True)
    ap.add_argument("--answers", help="readiness.yaml (default: the one in the given folders)")
    ap.add_argument("--max-age", type=int, default=180, help="days an answer is valid (default: 180)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    path = args.answers or next((x for p in args.paths if os.path.exists(x := os.path.join(p, "readiness.yaml"))), None)
    for p in [*args.paths, *([args.answers] if args.answers else [])]:
        if not os.path.exists(p):
            ap.error(f"{p} does not exist")
    doc: Dict[str, Any] = {}
    try:
        if path:
            with open(path, encoding="utf-8") as fh:
                loaded = obs_yaml.load(fh.read())
            doc = next((s for s in (loaded or {}).get("services") or [] if str(s.get("service")) == args.service), {})
            doc = {**doc, "extra": (loaded or {}).get("extra") or []}
    except Exception as e:  # PyYAML and the minimal parser raise different types
        print(f"NOT CHECKED  {path}: {str(e).splitlines()[0]}", file=sys.stderr)
        return 2

    today = date.today()
    project, findings = lint_rules.load_project(args.paths)
    if not (project.journeys or project.slos or project.alerts or project.dashboards):
        print("NOT CHECKED  no journey, SLO, alert or dashboard in the given folders", file=sys.stderr)
        return 2
    project = only(project, args.service)
    findings += lint_rules.lint(project)
    items = technical(project, findings, args.paths) + human(doc, today, args.max_age)
    accept(items, doc, today)
    pending = [i for i in items if i.status in (MISSING, UNKNOWN)]
    result = "NOT READY" if pending else "READY WITH RISKS" if any(i.status == ACCEPTED for i in items) else "READY"
    if args.format == "json":
        print(json.dumps({"service": args.service, "result": result, "items": [asdict(i) for i in items]}, indent=2, ensure_ascii=False))
    else:
        print(f"{args.service}: {result}" + (f" — {len(pending)} of {len(items)} items pending" if pending else "") + "\n")
        print("| Item | Question | Status | Evidence | Mode that solves it |\n|---|---|---|---|---|")
        for i in items:
            print(f"| {i.id} | {i.question} | {i.status} | {i.evidence.replace('|', chr(92) + '|')} | {i.fix or '—'} |")
    return 1 if pending else 0


if __name__ == "__main__":
    sys.exit(main())
