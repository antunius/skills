#!/usr/bin/env python3
"""Are the alerts worth waking someone up? Reads the alert history of Prometheus; changes nothing.

    python scripts/alert_review.py --prometheus http://localhost:9090 --days 28 \\
        --rules observability/ --log observability/oncall-log.yaml          # report: load per shift, verdict per alert
    python scripts/alert_review.py ... --handoff 12h                         # what the next person needs to know
    python scripts/alert_review.py --prometheus ... --backtest observability/alerts [--alert Name]
                                                                             # how often the rules would have fired

The history is the ALERTS series, which Prometheus and the Mimir ruler write for each rule. Grafana-managed alerts are in
GRAFANA_ALERTS, only when Grafana is configured to write it (--metric GRAFANA_ALERTS). --from reads a saved answer of
/api/v1/query_range instead of a server.

A firing is a run of samples without a gap. An incident is a set of pages of the same journey or service, at most
--group-gap apart: the person was interrupted once. Whether an alert was accurate and whether someone acted is not in any
metric; it comes from the log, answered by the person on call.

Findings: ALR-03 flapping · ALR-05 one incident, many pages · ALR-15 fires and nobody acts · ALR-16 page never proven.
Exit code: 0 within the limit, 1 a shift above the limit, 2 the data could not be read.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lint_rules  # noqa: E402
import obs_yaml  # noqa: E402
from prom import Prometheus, PromError, Series, iso, merge, seconds, timestamp  # noqa: E402

PAGE = ("page", "critical")
ENV_LABELS = ("env", "environment", "deployment_environment_name", "cluster")
LOG_FIELDS = {"alert", "at", "from", "to", "accurate", "acted", "note"}
FLAPS_PER_HOUR = 3
NOISY_FIRINGS, NOISY_MEDIAN = 5, 600   # fires this often and is gone in less than 10 minutes
MIN_ANSWERS = 2                 # one answer is an anecdote; do not change a rule because of it


@dataclass
class Firing:
    alert: str
    labels: Dict[str, str]
    start: float
    end: float
    open: bool = False          # still firing at the end of the period
    before: bool = False        # already firing at the start of the period
    answer: Optional[Dict[str, Any]] = None

    @property
    def page(self) -> bool:
        return self.labels.get("severity", "").lower() in PAGE


@dataclass
class Row:
    alert: str
    severity: str
    fired: int = 0
    incidents: int = 0
    median: float = 0
    out_of_hours: int = 0
    answered: int = 0
    accurate: int = 0
    acted: int = 0
    verdict: str = ""
    runbook: str = ""


@dataclass
class Review:
    start: float
    end: float
    coverage: float             # 0–1: share of the period with data
    firings: List[Firing]
    incidents: List[List[Firing]]
    shifts: int
    over: List[Tuple[str, int]]
    rows: List[Row] = field(default_factory=list)


# --------------------------------------------------------------------------- firings and incidents


def runs(values: List[Tuple[float, float]], step: float) -> List[Tuple[float, float]]:
    """[(first, last)] of each run of samples without a gap."""
    out: List[List[float]] = []
    for t, _ in values:
        if out and t - out[-1][1] <= step * 1.5:
            out[-1][1] = t
        else:
            out.append([t, t])
    return [(a, b) for a, b in out]


def firings(series: List[Series], start: float, end: float, step: float) -> List[Firing]:
    """One firing per alert and scope: ten pods failing together are one interruption, not ten."""
    scopes: Dict[Tuple, Tuple[Dict[str, str], set]] = {}
    for s in series:
        m = s["metric"]
        name = m.get("alertname", "?")
        if m.get("severity", "").lower() == "none":     # the Watchdog always fires
            continue
        key = (name, m.get("journey"), m.get("service"), m.get("severity"), *(m.get(k) for k in ENV_LABELS))
        scopes.setdefault(key, (m, set()))[1].update(t for t, _ in s["values"])
    out = [Firing(m["alertname"] if "alertname" in m else "?", m, a, b, open=b > end - step * 1.5, before=a < start + step)
           for m, times in scopes.values() for a, b in runs([(t, 1) for t in sorted(times)], step)]
    return sorted(out, key=lambda f: (f.start, f.alert))


def related(a: Firing, b: Firing) -> bool:
    if any(a.labels.get(k) and b.labels.get(k) and a.labels[k] != b.labels[k] for k in ENV_LABELS):
        return False
    return a.alert == b.alert or any(a.labels.get(k) and a.labels.get(k) == b.labels.get(k) for k in ("journey", "service"))


def group(pages: List[Firing], gap: float) -> List[List[Firing]]:
    incidents: List[List[Firing]] = []
    for f in sorted(pages, key=lambda x: x.start):
        near = [i for i in incidents if any(related(f, g) and f.start - g.end <= gap for g in i)]
        joined = [g for i in near for g in i] + [f]     # one page may connect two incidents that were apart
        incidents = [i for i in incidents if i not in near] + [joined]
    return sorted(incidents, key=lambda i: min(f.start for f in i))


def shift_of(ts: float, length: float, begins: int, zone: ZoneInfo) -> datetime:
    """Start (local time) of the shift that contains the moment."""
    local = datetime.fromtimestamp(ts, zone).replace(tzinfo=None)
    anchor = datetime(2024, 1, 1, begins)               # a Monday, so that weekly shifts begin on Mondays
    return anchor + timedelta(seconds=(local - anchor).total_seconds() // length * length)


def out_of_hours(ts: float, hours: Tuple[int, int], zone: ZoneInfo) -> bool:
    local = datetime.fromtimestamp(ts, zone)
    return local.weekday() >= 5 or not hours[0] <= local.hour < hours[1]


# --------------------------------------------------------------------------- the log


def read_log(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        doc = obs_yaml.load(fh.read())
    answers = (doc or {}).get("answers") if isinstance(doc, dict) else None
    out = []
    for i, a in enumerate(answers or [], 1):
        if not isinstance(a, dict) or not a.get("alert"):
            raise PromError(f"{path}: answer {i} has no alert")
        unknown = sorted(set(a) - LOG_FIELDS)
        if unknown:
            raise PromError(f"{path}: answer {i} has the unknown field {', '.join(unknown)}; the log measures the alert, "
                            "not the person")
        for k in ("accurate", "acted"):
            if not isinstance(a.get(k), bool):
                raise PromError(f"{path}: answer {i} needs {k}: true or false")
        if "at" in a:
            begin = finish = timestamp(a["at"])
        elif "from" in a and "to" in a:
            begin, finish = timestamp(a["from"]), timestamp(a["to"])
        else:
            raise PromError(f"{path}: answer {i} needs at, or from and to")
        out.append({**a, "begin": begin, "finish": finish})
    return out


def apply_log(found: List[Firing], answers: List[Dict[str, Any]], tolerance: float = 300) -> None:
    """The answer with 'at' belongs to the firing of that moment; from/to answers every firing that starts inside."""
    for f in found:
        single = [a for a in answers if a["alert"] == f.alert and "at" in a and
                  f.start - tolerance <= a["begin"] <= f.end + tolerance]
        several = [a for a in answers if a["alert"] == f.alert and "at" not in a and a["begin"] <= f.start <= a["finish"]]
        f.answer = (single or several or [None])[0]


# --------------------------------------------------------------------------- verdict


def protected(alert: str, labels: Dict[str, Any], project: lint_rules.Project) -> bool:
    """Alerts of critical journeys and SLOs: deleting one opens a hole that the lint reports (ALR-11 to ALR-13)."""
    names = {j.name for j in project.journeys}
    rule = next((a for a in project.alerts if a.name == alert), None)
    labels = {**labels, **(rule.labels if rule else {})}
    return bool(labels.get("failure_case") or labels.get("journey") in names or
                lint_rules.is_burn(rule or lint_rules.Alert(alert, [], labels, {}, "")))


def flaps(starts: List[float]) -> bool:
    return any(starts[i + FLAPS_PER_HOUR - 1] - starts[i] <= 3600 for i in range(len(starts) - FLAPS_PER_HOUR + 1))


def verdict(mine: List[Firing], incidents: List[List[Firing]], keep: bool) -> str:
    answers = [f.answer for f in mine if f.answer]
    wrong = sum(1 for a in answers if not a["accurate"])
    acted = sum(1 for a in answers if a["acted"])
    page = mine[0].page
    out = []
    if wrong >= MIN_ANSWERS and wrong * 2 > len(answers):
        out.append("fix the condition (critical journey or SLO: never delete)" if keep else "fix the condition or delete")
    elif len(answers) >= MIN_ANSWERS and not acted:
        out.append("tune: nobody acts, but it covers a critical journey or an SLO (ALR-15)" if keep else
                   "downgrade to ticket (ALR-15)" if page else "delete or turn into info (ALR-15)")
    if flaps(sorted(f.start for f in mine)):
        out.append("tune `for` or the window (ALR-03)")
    with_mine = [i for i in incidents if any(f in mine for f in i)]
    crowded = [i for i in with_mine if len({f.alert for f in i}) > 1]
    if len(crowded) >= 2 and len(crowded) * 2 >= len(with_mine):
        others = sorted({f.alert for i in crowded for f in i} - {mine[0].alert})
        out.append(f"group with {', '.join(others)} (ALR-05)")
    if not acted and (page or out) and len(answers) < MIN_ANSWERS:
        noisy = len(mine) >= NOISY_FIRINGS and sorted(f.end - f.start for f in mine)[len(mine) // 2] < NOISY_MEDIAN
        if not keep and (out or noisy):
            out.append("possible noise: nobody recorded whether it was useful")
    return "; ".join(out) or "keep"


def review(found: List[Firing], start: float, end: float, coverage: float, project: lint_rules.Project,
           args: argparse.Namespace) -> Review:
    zone, length = args.zone, seconds(args.shift)
    incidents = group([f for f in found if f.page], seconds(args.group_gap))
    per_shift: Dict[datetime, int] = {}
    for i in incidents:
        key = shift_of(min(f.start for f in i), length, args.shift_start, zone)
        per_shift[key] = per_shift.get(key, 0) + 1
    shifts = max(1, round((end - start) * coverage / length))
    over = [(f"{k:%Y-%m-%d %H:%M}", n) for k, n in sorted(per_shift.items()) if n > args.limit]
    out = Review(start, end, coverage, found, incidents, shifts, over)
    rules = {a.name: a for a in project.alerts}
    for name, severity in sorted({(f.alert, f.labels.get("severity", "—")) for f in found}):
        mine = [f for f in found if f.alert == name and f.labels.get("severity", "—") == severity]
        answers = [f.answer for f in mine if f.answer]
        out.rows.append(Row(
            name, severity, len(mine), sum(1 for i in incidents if any(f in mine for f in i)),
            statistics.median(f.end - f.start + args.step_s for f in mine),
            sum(out_of_hours(f.start, args.hours, zone) for f in mine), len(answers),
            sum(a["accurate"] for a in answers), sum(a["acted"] for a in answers),
            verdict(mine, incidents, protected(name, mine[0].labels, project)),
            str(rules[name].annotations.get("runbook_url") or "") if name in rules else ""))
    out.rows.sort(key=lambda r: (r.severity.lower() not in PAGE, -r.fired, r.alert))
    for name in sorted(set(rules) - {f.alert for f in found}):
        severity = str(rules[name].labels.get("severity") or "—")
        if severity == "none":
            continue
        tested = {True, False} <= project.tested.get(name, set())
        out.rows.append(Row(name, severity, verdict="never fired: keep, the rule tests cover it" if tested else
                            "never fired and no 'fires' and 'does not fire' tests: prove it with a test, a backtest or a drill" +
                            (" (ALR-16)" if severity.lower() in PAGE else "")))
    return out


# --------------------------------------------------------------------------- backtest


def backtest(prom: Prometheus, project: lint_rules.Project, only: Optional[str], start: float, end: float,
             step: float) -> Tuple[List[Firing], List[Dict[str, Any]]]:
    """Evaluates each rule over the history, with its `for`. What cannot be evaluated is said, never counted as zero."""
    alerts = [a for a in project.alerts if (a.name == only if only else str(a.labels.get("severity")) != "none")]
    if not alerts:
        raise PromError(f"no alert rule {'called ' + only if only else 'found'} in the given paths")
    history: Dict[str, Optional[float]] = {}
    all_firings: List[Firing] = []
    rows = []
    for a in alerts:
        row: Dict[str, Any] = {"alert": a.name, "severity": str(a.labels.get("severity") or "—"), "reason": ""}
        rows.append(row)
        try:
            if not a.prometheus:
                raise PromError("Grafana-managed rule: query its data source by hand")
            filtered = [r for r in project.records if re.search(rf"(?<![\w:]){re.escape(r)}\s*\{{", " ".join(a.exprs))]
            if filtered:
                raise PromError(f"filters the recording rule {filtered[0]} by label, which cannot be expanded")
            expr = lint_rules.expand(a.exprs[0], project.records)
            metrics = sorted({m for m, _ in lint_rules.selectors(expr)})
            for m in metrics:
                if m not in history:
                    seen = prom.query_range(f"count({m})", start, end, max(step, 3600 if end - start > 172800 else step))
                    history[m] = seen[0]["values"][0][0] if seen else None
            missing = [m for m in metrics if history[m] is None]
            if missing:
                raise PromError(f"no history of {', '.join(missing)}")
            row["days"] = (end - max([history[m] for m in metrics] or [start])) / 86400
            hold = seconds(a.hold)
            fired = []
            for s in prom.query_range(expr, start, end, step):
                labels = {**s["metric"], **{k: str(v) for k, v in a.labels.items()}, "alertname": a.name}
                kept = [(t, 1.0) for first, last in runs(s["values"], step) if last - first >= hold
                        for t, _ in s["values"] if first + hold <= t <= last]
                fired.append({"metric": labels, "values": kept})
            mine = firings(fired, start, end, step)
            all_firings += mine
            row.update(fired=len(mine), longest=max([f.end - f.start + step for f in mine] or [0]))
        except PromError as e:
            row["reason"] = str(e)
    return all_firings, rows


# --------------------------------------------------------------------------- output


def human(secs: float) -> str:
    if secs < 120:
        return f"{secs:.0f}s"
    if secs < 5400:
        return f"{secs / 60:.0f}m"
    return f"{secs / 3600:.1f}h" if secs < 172800 else f"{secs / 86400:.1f}d"


def print_review(r: Review, args: argparse.Namespace) -> None:
    pages = sum(f.page for f in r.firings)
    print(f"Period: {iso(r.start)} to {iso(r.end)} · data for {r.coverage:.0%} of it · firings shorter than {human(args.step_s)} "
          "may be missing")
    print(f"Pages: {pages} · Incidents: {len(r.incidents)} · Shifts over the limit ({args.limit} per {args.shift}): "
          f"{len(r.over)} of {r.shifts}")
    for when, n in r.over:
        print(f"  shift of {when}: {n} incidents")
    print("\n| Alert | Severity | Fired | Incidents | Median | Out of hours | Answers | Verdict |\n|---|---|---|---|---|---|---|---|")
    for x in r.rows:
        answers = f"{x.answered} of {x.fired}: {x.accurate} accurate, {x.acted} acted" if x.answered else "none" if x.fired else "—"
        print(f"| {x.alert} | {x.severity} | {x.fired} | {x.incidents if x.severity.lower() in PAGE else '—'} | "
              f"{human(x.median) if x.fired else '—'} | {x.out_of_hours} | {answers} | {x.verdict} |")


def print_handoff(r: Review, args: argparse.Namespace) -> None:
    books = {x.alert: x.runbook for x in r.rows}
    print(f"# On-call handoff: {iso(r.start)} to {iso(r.end)}\n")
    print(f"{sum(f.page for f in r.firings)} pages in {len(r.incidents)} incidents (limit: {args.limit}); "
          f"data for {r.coverage:.0%} of the shift.\n")
    for title, wanted in (("Still firing", [f for f in r.firings if f.open]), ("Fired and resolved", [f for f in r.firings if not f.open])):
        print(f"## {title}\n")
        for f in wanted:
            note = str((f.answer or {}).get("note") or "")
            print(f"- **{f.alert}** ({f.labels.get('severity', '—')}): {'before ' if f.before else ''}{iso(f.start)}, "
                  f"{human(f.end - f.start + args.step_s)}" + (f" — {note}" if note else "") +
                  (f" · [runbook]({books[f.alert]})" if books.get(f.alert) else ""))
        print("" if wanted else "None.\n")
    missing = sorted({f.alert for f in r.firings if f.page and not f.answer})
    print("## Without an answer\n\n" + ("\n".join(f"- {m}: was it accurate? Did someone have to act?" for m in missing) or "None."))
    print("\n## In progress\n\n<what the metrics do not show: changes half done, silences, what to watch>")


def print_backtest(rows: List[Dict[str, Any]], incidents: int, over: int, args: argparse.Namespace, span: float) -> None:
    print("| Alert | Severity | Would have fired | Per week | Longest | History | Not evaluated because |\n|---|---|---|---|---|---|---|")
    for x in rows:
        if x["reason"]:
            print(f"| {x['alert']} | {x['severity']} | not evaluated | — | — | — | {x['reason']} |")
        else:
            days = max(min(x["days"], span / 86400), 0.001)
            week = f"{x['fired'] / days * 7:.1f}" if days >= 7 else "—"
            print(f"| {x['alert']} | {x['severity']} | {x['fired']} | {week} | {human(x['longest']) if x['fired'] else '—'} | "
                  f"{human(days * 86400)} | |")
    print(f"\nPages would have been {incidents} incidents; {over} shift(s) over the limit ({args.limit} per {args.shift}).")
    print("Fewer than 7 days of history is not enough to say that a page is quiet: start it as a ticket.")


# --------------------------------------------------------------------------- command line


def saved(path: str) -> Tuple[List[Series], Optional[float], Optional[float]]:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        series = merge([doc["data"]["result"]])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise PromError(f"{path} is not a saved answer of /api/v1/query_range ({e})") from None
    return series, *(timestamp(doc[k]) if doc.get(k) else None for k in ("start", "end"))


def run(args: argparse.Namespace) -> int:
    try:
        args.zone = ZoneInfo(args.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise PromError(f"unknown time zone {args.timezone}") from None
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", args.hours)
    if not m:
        raise PromError("--hours must look like 9-18")
    args.hours = (int(m[1]), int(m[2]))
    step = args.step_s = seconds(args.step)
    if step <= 0 or seconds(args.shift) <= 0:
        raise PromError("--step and --shift must be greater than zero")
    end = timestamp(args.end) if args.end else time.time()
    span = seconds(args.handoff) if args.handoff else args.days * 86400
    project = lint_rules.load_project(args.rules + ([args.backtest] if args.backtest else []))[0]

    if args.backtest:
        if args.source:
            raise PromError("--backtest needs the metrics: use --prometheus, not --from")
        start = end - span
        found, rows = backtest(Prometheus(args.prometheus), project, args.alert, start, end, step)
        r = review(found, start, end, 1, lint_rules.Project(), args)
        if args.format == "json":
            print(json.dumps({"alerts": rows, "incidents": len(r.incidents), "shifts_over": r.over}, indent=2))
        else:
            print_backtest(rows, len(r.incidents), len(r.over), args, span)
        return 2 if all(x["reason"] for x in rows) else 1 if r.over else 0

    if args.source:
        series, begin, finish = saved(args.source)
        end = finish or end
        start = end - span if args.handoff or begin is None else begin
        series = [{**s, "values": [v for v in s["values"] if start <= v[0] <= end]} for s in series]
        coverage = 1.0
    else:
        prom, start = Prometheus(args.prometheus), end - span
        # any of them exists in a server that has data; ALERTS alone would not tell "no alert" from "no data"
        probe = max(step, 300) if span > 7200 else step
        alive = prom.query_range('count({__name__=~"up|target_info|ALERTS|GRAFANA_ALERTS"})', start, end, probe)
        if not alive:
            raise PromError("no data in this period: retention, address or tenant")
        coverage = min(1.0, len(alive[0]["values"]) * probe / span)
        labels = 'alertstate="firing"' + (f",{args.selector}" if args.selector else "")
        series = prom.query_range(f"{args.metric}{{{labels}}}", start, end, step)
    found = firings(series, start, end, step)
    if args.alert:
        found = [f for f in found if f.alert == args.alert]
    if args.log:
        apply_log(found, read_log(args.log))
    r = review(found, start, end, coverage, project, args)
    if args.format == "json":
        print(json.dumps({"start": iso(start), "end": iso(end), "coverage": round(coverage, 3), "incidents": len(r.incidents),
                          "shifts": r.shifts, "shifts_over": r.over, "alerts": [vars(x) for x in r.rows]}, indent=2))
    elif args.handoff:
        print_handoff(r, args)
    else:
        print_review(r, args)
    return 1 if r.over else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Alert history: load per shift, verdict per alert, handoff and backtest. Read-only.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--prometheus", help="address of Prometheus, Mimir, Thanos… (token in PROMETHEUS_TOKEN)")
    src.add_argument("--from", dest="source", help="saved answer of /api/v1/query_range for the alert series")
    ap.add_argument("--metric", choices=["ALERTS", "GRAFANA_ALERTS"], default="ALERTS")
    ap.add_argument("--selector", default="", help="""extra filter, e.g. 'team="payments",env="production"'""")
    ap.add_argument("--rules", nargs="+", default=[], help="folders with rules, tests and journeys: never fired, runbooks, protection")
    ap.add_argument("--log", help="observability/oncall-log.yaml, with the answers of the people on call")
    ap.add_argument("--days", type=float, default=28)
    ap.add_argument("--end", help="end of the period, ISO 8601 (default: now)")
    ap.add_argument("--handoff", metavar="DURATION", help="report of the shift that just ended, e.g. 12h")
    ap.add_argument("--backtest", metavar="RULES", help="file or folder of rules to evaluate over the history")
    ap.add_argument("--alert", help="only this alert")
    ap.add_argument("--limit", type=int, default=2, help="incidents a shift can take (default: 2)")
    ap.add_argument("--shift", default="12h", help="length used for the limit (default: 12h)")
    ap.add_argument("--shift-start", type=int, choices=range(24), default=9, metavar="HOUR")
    ap.add_argument("--hours", default="9-18", help="working hours, Monday to Friday (default: 9-18)")
    ap.add_argument("--timezone", default="UTC", help="e.g. America/Sao_Paulo")
    ap.add_argument("--group-gap", default="10m", help="pages of the same scope closer than this are one incident")
    ap.add_argument("--step", default="60s", help="resolution; shorter firings may be missed")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    for p in [*args.rules, *filter(None, (args.log, args.backtest, args.source))]:
        if not os.path.exists(p):
            ap.error(f"{p} does not exist")
    try:
        return run(args)
    except PromError as e:
        print(f"NOT MEASURED  {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
