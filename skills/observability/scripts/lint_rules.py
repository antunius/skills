#!/usr/bin/env python3
"""SLO, alert and dashboard linter for the observability skill — no external dependencies.

    python lint_rules.py observability/                       # SLOs, rules and coverage.md in the folder
    python lint_rules.py observability/ --summary             # + one row per SLO: journey, source, operation, alert
    python lint_rules.py observability/slo/checkout.yaml monitoring/rules/ [--format json]

Reads OpenSLO and Sloth SLOs, Prometheus rules (files or PrometheusRule), Grafana-managed rules and Grafana dashboards (JSON), following
recording rules down to the source metric. Files in other formats are ignored. Checks:

  SLO-06  SLO for the whole service: a transport metric (http_*, rpc_*, messaging_*…) without a route, operation or
          queue filter; no journey; critical entry point in coverage.md without an SLO
  SLO-07  SLI measured at the proxy (HAProxy, NGINX, Envoy, Istio, ALB…) instead of the service
  ALR-10  alert on a proxy metric that is not an identified complement (label signal_source: proxy), that is a burn
          rate, or that covers every backend behind the proxy
  ALR-11  SLO without a burn rate alert
  DSH-07  dashboard panel on a proxy metric, or on a metric without any filter (the whole application)
  DSH-08  service dashboard without rate, error rate and latency per endpoint, inbound or outbound
  ALR-02  alert without runbook_url or team · ALR-04  burn rate page without a minimum traffic volume

IDs are from references/anti-patterns.md. Exit code 1 if there is an error, 0 otherwise (warnings do not fail).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import obs_yaml  # noqa: E402
from lint_metrics import ERROR, WARNING, Finding, snake  # noqa: E402

PROXY = re.compile(r"\b(haproxy|nginx|traefik|envoy|istio|kong|apisix|caddy|contour|aws_\w*elb|aws_alb)[._]", re.I)
PROXY_CLOUD = re.compile(r"AWS/\w*ELB|aws\.\w*elb\.|loadbalancing\.googleapis", re.I)
# metrics that exist for every endpoint of the service: without a filter they describe the whole service
TRANSPORT = re.compile(r"^(http|rpc|grpc|messaging|spring_kafka|spring_rabbitmq|kafka|rabbitmq|db|feign)_")
OPERATION_LABELS = {
    "http_route", "route", "uri", "http_url", "url_template", "handler", "path", "endpoint", "operation", "operation_name",
    "rpc_method", "grpc_method", "method_name", "messaging_destination_name", "destination", "topic", "queue",
    "db_operation_name", "db_collection_name", "job_name", "client_name", "clientname",
}
BACKEND_LABELS = {
    "proxy", "backend", "service", "exported_service", "ingress", "upstream", "host", "route", "server", "target_group",
    "destination_service", "destination_service_name", "destination_workload", "destination_app", "envoy_cluster_name",
    "cluster_name", "targetgroup",
}
SELECTOR = re.compile(r"([a-zA-Z_:][a-zA-Z0-9_:]*)\s*\{((?:[^\"{}]|\"(?:[^\"\\]|\\.)*\")*)\}")
MATCHER = re.compile(r"([a-zA-Z_]\w*)\s*(=~|!~|!=|=)\s*\"((?:[^\"\\]|\\.)*)\"")
BARE = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\b(?!\s*[({\"=!])")
QUERY_KEYS = ("expr", "query", "error_query", "total_query", "error_ratio_query")
SKIP_DIRS = {".git", "node_modules", "vendor", "target", "build", ".venv"}


@dataclass
class Slo:
    name: str
    service: str
    journey: str
    queries: List[str]
    location: str
    generated_alerts: bool = False      # Sloth generates the burn rate alerts


@dataclass
class Alert:
    name: str
    exprs: List[str]
    labels: Dict[str, Any]
    annotations: Dict[str, Any]
    location: str
    expanded: str = ""


@dataclass
class Dashboard:
    name: str
    panels: List[Tuple[str, str]]       # (title, query)
    location: str


@dataclass
class Project:
    dashboards: List[Dashboard] = field(default_factory=list)
    slos: List[Slo] = field(default_factory=list)
    alerts: List[Alert] = field(default_factory=list)
    records: Dict[str, str] = field(default_factory=dict)
    uncovered: List[Tuple[str, str]] = field(default_factory=list)   # (critical entry point, file)


# --------------------------------------------------------------------------- reading


def _queries(node: Any) -> Iterator[str]:
    """Every query under a node, whatever the nesting (OpenSLO ratioMetric, thresholdMetric, Grafana model…)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in QUERY_KEYS and isinstance(v, str):
                yield v
            else:
                yield from _queries(v)
    elif isinstance(node, list):
        for v in node:
            yield from _queries(v)


def _map(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _read_doc(doc: Any, path: str, project: Project) -> None:
    if not isinstance(doc, dict) or "tests" in doc:     # promtool tests repeat the expressions
        return
    if doc.get("kind") == "SLO":
        meta, spec = _map(doc.get("metadata")), _map(doc.get("spec"))
        project.slos.append(Slo(str(meta.get("name") or "?"), str(spec.get("service") or ""),
                                str(_map(meta.get("annotations")).get("observability/journey") or ""),
                                list(_queries(spec)), path))
        return
    if isinstance(doc.get("slos"), list):               # Sloth
        for s in filter(lambda x: isinstance(x, dict), doc["slos"]):
            labels = {**_map(doc.get("labels")), **_map(s.get("labels"))}
            alerting = _map(s.get("alerting"))
            disabled = all(_map(alerting.get(k)).get("disable") for k in ("page_alert", "ticket_alert"))
            project.slos.append(Slo(str(s.get("name") or "?"), str(doc.get("service") or ""),
                                    str(labels.get("journey") or ""), list(_queries(s.get("sli"))), path, not disabled))
        return
    groups = doc.get("groups") or _map(doc.get("spec")).get("groups")
    for group in groups if isinstance(groups, list) else []:
        for rule in _map(group).get("rules") or []:
            if not isinstance(rule, dict):
                continue
            if rule.get("record"):
                project.records[str(rule["record"])] = str(rule.get("expr") or "")
            elif rule.get("alert") or rule.get("title"):
                project.alerts.append(Alert(str(rule.get("alert") or rule.get("title")), list(_queries(rule)),
                                            _map(rule.get("labels")), _map(rule.get("annotations")), path))


def _read_coverage(text: str, path: str, project: Project) -> None:
    """Critical inbound rows (Crit. = C) of the coverage matrix whose SLO column is empty."""
    header: List[str] = []
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            header = []
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        names = [c.lower().rstrip(".") for c in cells]
        if "slo" in names and "crit" in names:
            header = names
        elif header and len(cells) == len(header):
            row = dict(zip(header, cells))
            slo = row["slo"]
            if row["crit"] == "C" and "inbound" in line and (not slo or slo[0] in "❌—-"):
                project.uncovered.append((cells[0], path))


def _read_dashboard(text: str, path: str, project: Project) -> None:
    try:
        doc = json.loads(text)
    except ValueError:
        return
    doc = _map(doc).get("dashboard", doc)       # export of the HTTP API
    panels = _map(doc).get("panels")
    if not isinstance(panels, list) or not _map(doc).get("title"):
        return
    flat = [x for p in panels if isinstance(p, dict) for x in [p, *(p.get("panels") or [])]]
    project.dashboards.append(Dashboard(str(doc["title"]), [
        (str(p.get("title") or "?"), str(t["expr"])) for p in flat for t in p.get("targets") or []
        if isinstance(t, dict) and t.get("expr")], path))


def load_project(paths: List[str]) -> Tuple[Project, List[Finding]]:
    project, findings, files = Project(), [], []
    for p in paths:
        if os.path.isfile(p):
            files.append(p)
            continue
        for folder, dirs, names in os.walk(p):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            files += [os.path.join(folder, n) for n in sorted(names) if n.endswith((".yaml", ".yml", ".json")) or n == "coverage.md"]
    for path in files:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if path.endswith(".md"):
            _read_coverage(text, path, project)
            continue
        if path.endswith(".json"):
            _read_dashboard(text, path, project)
            continue
        relevant = re.search(r"^\s*(kind:\s*[\"']?SLO|slos:|groups:)", text, re.M)
        if not relevant:
            continue
        try:
            docs = obs_yaml.load_all(text)
        except Exception as e:  # PyYAML and the minimal parser raise different types
            # Helm templates are not YAML until rendered: say that they were not validated
            findings.append(Finding(WARNING, "UNRESOLVED", path, f"could not be read ({str(e).splitlines()[0]}); render it "
                                                                "and run again, or check it by hand"))
            continue
        for doc in docs:
            _read_doc(doc, path, project)
    return project, findings


# --------------------------------------------------------------------------- PromQL


def _unquote(expr: str) -> str:
    return re.sub(r"\"(?:[^\"\\]|\\.)*\"", '""', expr)


def expand(expr: str, records: Dict[str, str], depth: int = 0) -> str:
    """Replaces recording rules by their expression, down to the source metrics."""
    if depth > 5:
        return expr
    for name in sorted(records, key=len, reverse=True):
        rx = re.compile(rf"(?<![\w:]){re.escape(name)}(?![\w:])(\s*\{{[^}}]*\}})?")
        if rx.search(expr) and name not in records[name]:
            inner = expand(records[name], records, depth + 1)
            expr = rx.sub(lambda _m: f"({inner})", expr)
    return expr


def selectors(expr: str) -> List[Tuple[str, Dict[str, Tuple[str, str]]]]:
    """[(metric, {label: (operator, value)})], including metrics without braces."""
    out = [(m.group(1), {k: (op, v) for k, op, v in MATCHER.findall(m.group(2))}) for m in SELECTOR.finditer(expr)]
    rest = re.sub(r"\b(by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", 
                  re.sub(r"\[[^\]]*\]|\$\{?\w+\}?", " ", _unquote(SELECTOR.sub(" ", expr))))
    return out + [(name, {}) for name in BARE.findall(rest) if "_" in name and not name.startswith("group_")]


def _filters(labels: Dict[str, Tuple[str, str]], accepted: set) -> Dict[str, str]:
    """Labels that really restrict: equality or a regex that is not 'anything'; negations do not count."""
    return {k: v for k, (op, v) in labels.items()
            if snake(k) in accepted and op in ("=", "=~") and v not in ("", ".*", ".+")}


def is_proxy(expr: str, service: str = "") -> Optional[str]:
    m = PROXY.search(_unquote(expr)) or PROXY_CLOUD.search(expr)
    if not m:
        return None
    family = m.group(1).lower() if m.re is PROXY else m.group(0)
    return None if family in service.lower() else family    # the proxy's own team monitors the proxy


def is_burn(alert: Alert) -> bool:
    return bool(re.search(r"burn|budget", snake(alert.name)) or
                re.search(r"\b(14\.4|13\.44)\b|1\s*-\s*0\.\d+\)", " ".join(alert.exprs)))


def _signature(expr: str) -> set:
    """What an SLI measures: base metric + operation, and whether it is latency (le) — to match inline alerts."""
    out = set()
    for name, labels in selectors(expr):
        base = re.sub(r"_(bucket|count|sum|total)$", "", name)
        ops = tuple(sorted(_filters(labels, OPERATION_LABELS).items()))
        if ops or not TRANSPORT.match(name):
            out.add((base, ops))
    return out


def _is_latency(expr: str) -> bool:
    return bool(re.search(r"\ble\s*=", expr))


def burn_alerts(slo: Slo, project: Project) -> List[Alert]:
    slug, joined = snake(slo.name), " ".join(slo.queries)
    out = []
    for a in project.alerts:
        if not is_burn(a):
            continue
        text = snake(" ".join([a.name, *(c for c in _clauses(a) if not _is_volume(c)), *map(str, a.labels.values()), str(a.annotations.get("runbook_url") or "")]))
        same = _signature(joined) and _signature(joined) <= _signature(a.expanded) and \
            _is_latency(joined) == _is_latency(a.expanded)
        if slug in text or same:
            out.append(a)
    return out


# --------------------------------------------------------------------------- checks


def lint_slo(slo: Slo, project: Project) -> List[Finding]:
    out: List[Finding] = []

    def add(severity: str, code: str, message: str) -> None:
        out.append(Finding(severity, code, slo.name, message, slo.location))

    joined = " ; ".join(expand(q, project.records) for q in slo.queries)
    if not slo.queries:
        add(WARNING, "UNRESOLVED", "no query found; check the SLI by hand")
    proxy = is_proxy(joined, slo.service)
    if proxy:
        add(ERROR, "SLO-07", f"SLI measured at the proxy ({proxy}); use the metric the service emits. If it does not exist, "
                             "that is the gap to fix first — do not replace it by the proxy's")
    else:
        broad = sorted({name for name, labels in selectors(joined)
                        if TRANSPORT.match(name) and not _filters(labels, OPERATION_LABELS)})
        if broad:
            add(ERROR, "SLO-06", f"{', '.join(broad)} without a route/operation/queue filter: the SLO covers the whole "
                                 "service, and a broken critical endpoint disappears in the traffic of the others; "
                                 "write one SLO per critical journey")
    if not slo.journey:
        add(WARNING, "SLO-06", "no journey; fill in the observability/journey annotation (Sloth: 'journey' label)")
    if not slo.generated_alerts and not burn_alerts(slo, project):
        add(ERROR, "ALR-11", "no burn rate alert for this SLO: the budget runs out without anyone knowing")
    return out


def lint_alert(alert: Alert) -> List[Finding]:
    out: List[Finding] = []

    def add(severity: str, code: str, message: str) -> None:
        out.append(Finding(severity, code, alert.name, message, alert.location))

    severity = str(alert.labels.get("severity") or "").lower()
    if severity != "none":              # the Watchdog has no action
        missing = [k for k, src in (("runbook_url", alert.annotations), ("team", alert.labels)) if not src.get(k)]
        if missing:
            add(ERROR, "ALR-02", f"without {' and '.join(missing)}")
    burn = is_burn(alert)
    proxy = is_proxy(alert.expanded, str(alert.labels.get("service") or ""))
    if proxy and burn:
        add(ERROR, "ALR-10", f"burn rate on a proxy metric ({proxy}); derive it from the service's SLI")
    elif proxy:
        if alert.labels.get("signal_source") != "proxy":
            add(ERROR, "ALR-10", f"uses a proxy metric ({proxy}) as if it were the service's; alert on the service metric. "
                                 "Only for what the service cannot see (no backend available, refused connection) keep it "
                                 "as a complement, with the label signal_source: proxy")
        if any(PROXY.match(name) and not _filters(labels, BACKEND_LABELS) for name, labels in selectors(alert.expanded)):
            add(ERROR, "ALR-10", "the query does not filter the service's backend: it adds up everything behind the proxy")
    if burn and severity in ("page", "critical") and not _has_minimum_volume(alert):
        add(WARNING, "ALR-04", "burn rate page without a minimum traffic volume (e.g. and on() <requests in 1h> > 100)")
    return out


def _red_gaps(exprs: List[str]) -> List[str]:
    """Signals missing from the per-endpoint RED: a query only counts if it groups by an operation label."""
    def grouped(e: str) -> bool:
        return any(snake(x.strip()) in OPERATION_LABELS for g in re.findall(r"\bby\s*\(([^)]*)\)", e) for x in g.split(","))
    per_endpoint = [e for e in exprs if grouped(e)]
    ratio = [e for e in per_endpoint if "/" in _unquote(e)]
    return [name for name, ok in (
        ("rate", any("_count" in e and e not in ratio for e in per_endpoint)), ("error rate", bool(ratio)),
        ("latency percentile", any("histogram_quantile" in e for e in per_endpoint))) if not ok]


def _services(dash: Dashboard) -> set:
    return {v for _, e in dash.panels for _, labels in selectors(e) for k, (op, v) in labels.items()
            if k in ("job", "application", "app", "service", "service_name") and "$" not in v}


def lint_dashboard(dash: Dashboard, project: Project) -> List[Finding]:
    out: List[Finding] = []
    records = project.records
    # overview + debug of the same service complement each other
    siblings = [d for d in project.dashboards if d is not dash and _services(d) & _services(dash)]
    expanded = [(title, expand(e, records)) for title, e in dash.panels]
    for title, expr in expanded:
        proxy = is_proxy(expr, dash.name)
        if proxy:
            out.append(Finding(ERROR, "DSH-07", f"{dash.name} / {title}", f"proxy metric ({proxy}): it covers everything "
                               "behind the proxy; use the service's metric", dash.location))
        elif any(TRANSPORT.match(m) and not labels for m, labels in selectors(expr)):
            out.append(Finding(ERROR, "DSH-07", f"{dash.name} / {title}", "metric without any filter: it adds up every "
                               "service", dash.location))
    everything = expanded + [(t, expand(e, records)) for d in siblings for t, e in d.panels]
    for side, rx in (("inbound", r"\b(http_server|rpc_server|grpc_server)_"), ("outbound", r"\b(http_client|rpc_client|feign)_")):
        exprs = [e for _, e in expanded if re.search(rx, _unquote(e))]
        gaps = _red_gaps([e for _, e in everything if re.search(rx, _unquote(e))])
        if exprs and gaps:
            out.append(Finding(ERROR, "DSH-08", dash.name, f"{side} without {', '.join(gaps)} per endpoint", dash.location))
    if any(re.search(r"\bhttp_server_", e) for _, e in expanded) and not any(
            re.search(r"\b(http_client|rpc_client|feign|db_client|messaging|spring_kafka)", e) for _, e in everything):
        out.append(Finding(WARNING, "DSH-08", dash.name, "no outbound panel; if the service calls anything (Feign, HTTP, "
                           "database, queue), its RED per endpoint is missing", dash.location))
    return out


def _clauses(alert: Alert) -> List[str]:
    return re.split(r"\band\b(?:\s+(?:on|ignoring)\s*\([^)]*\))?", " and ".join(alert.exprs))


def _is_volume(clause: str) -> bool:
    """'<requests in the window> > N': a plain number compared with something that is not a ratio."""
    return bool(re.search(r">=?\s*\d+(\.\d+)?\s*\)*\s*$", clause.strip()) and "/" not in _unquote(clause) and
                not re.search(r"(?<![a-z])(ratio|burn|error)", snake(clause)))


def _has_minimum_volume(alert: Alert) -> bool:
    return any(map(_is_volume, _clauses(alert)))


def lint(project: Project) -> List[Finding]:
    findings: List[Finding] = []
    for a in project.alerts:
        a.expanded = " and ".join(expand(e, project.records) for e in a.exprs)
    for slo in project.slos:
        findings += lint_slo(slo, project)
    for a in project.alerts:
        findings += lint_alert(a)
    for d in project.dashboards:
        findings += lint_dashboard(d, project)
    for point, path in project.uncovered:
        findings.append(Finding(ERROR, "SLO-06", point, "critical entry point without its own SLO", path))
    return findings


def summary_table(project: Project) -> str:
    """Markdown, ready for the 'SLOs and alerts per journey' section of the audit report."""
    rows = ["| SLO | Service | Journey | Source metric | Operation | Burn rate alerts |", "|---|---|---|---|---|---|"]
    for slo in project.slos:
        found = selectors(" ; ".join(expand(q, project.records) for q in slo.queries))
        metrics = ", ".join(sorted({f"`{n}`" for n, _ in found})) or "—"
        ops = ", ".join(sorted({"`" + f"{k}={v}".replace("|", "\\|") + "`" for _, labels in found for k, v in _filters(labels, OPERATION_LABELS).items()}))
        alerts = "generated by Sloth" if slo.generated_alerts else ", ".join(a.name for a in burn_alerts(slo, project))
        rows.append(f"| {slo.name} | {slo.service or '—'} | {slo.journey or '—'} | {metrics} | {ops or '— (whole service)'} | "
                    f"{alerts or '— (none)'} |")
    return "\n".join(rows)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="SLO and alert linter (observability skill).")
    ap.add_argument("paths", nargs="+", help="files or folders with SLOs, alert rules and coverage.md")
    ap.add_argument("--summary", action="store_true", help="one row per SLO: journey, source metric, operation, alerts")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    for p in args.paths:
        if not os.path.exists(p):
            ap.error(f"{p} does not exist")

    project, findings = load_project(args.paths)
    findings += lint(project)
    findings.sort(key=lambda f: (f.severity != ERROR, f.code, f.target))
    errors = sum(1 for f in findings if f.severity == ERROR)
    counts = {"slos": len(project.slos), "alerts": len(project.alerts), "dashboards": len(project.dashboards)}
    if args.format == "json":
        print(json.dumps({"errors": errors, "warnings": len(findings) - errors, **counts,
                          "findings": [asdict(f) for f in findings]}, ensure_ascii=False, indent=2))
    else:
        if args.summary:
            print(summary_table(project) + "\n")
        for f in findings:
            print(f.text())
        print(f"\n{counts['slos']} SLO(s), {counts['alerts']} alert(s) and {counts['dashboards']} dashboard(s) read" +
              ("" if any(counts.values()) else " — nothing was validated; check the path"))
        print(f"{errors} error(s), {len(findings) - errors} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
