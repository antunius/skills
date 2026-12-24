#!/usr/bin/env python3
"""Generates the default Grafana service dashboard (Prometheus/Mimir) with the Grafana Foundation SDK.

Input: a YAML (templates/dashboard.yaml) + the SLOs in OpenSLO (templates/slo.yaml).
Output: dashboard JSON in <YAML dir>/grafana/<uid>.json — loaded by provisioning or by
scripts/grafana_apply.py. The generated JSON is versioned; the YAML is the source of truth.

    python gen_dashboard.py observability/dashboards/checkout.dashboard.yaml          # generates/updates
    python gen_dashboard.py observability/dashboards/checkout.dashboard.yaml --check  # CI: fails if out of date
    python gen_dashboard.py observability/dashboards/checkout.dashboard.yaml --stdout

Requirements: Python >= 3.11 and the SDK at a PINNED version:
    pip install 'grafana-foundation-sdk~=0.0.22'
Do not install it without a version: PyPI has old releases with an epoch (e.g. 1769699998!10.1.0, made for
Grafana 10.1) that pip considers "newer". YAML validation and query linting do not need the SDK.

Rows generated (references/dashboards.md, section 2): SLOs (SLI, remaining budget, burn rate 1h/6h: 4 panels, one series per SLO) →
inbound RED per endpoint (rate, error rate, p95/p99) + errors by type, heatmap, slowest endpoints → one row per
outbound client with the same three signals per endpoint/operation, critical ones first; the ones that do not fit in
the panel budget (DSH-01) start collapsed → saturation → specific panels. Variables $env, $route (+ $version),
deploy annotations (tags deploy + service) and links at the top.

'convention: otel | micrometer' in the YAML sets metric, endpoint labels and what counts as an error; each entry can
override them (metric, endpoint_labels, error_match). A Feign client is 'kind: feign'.

Technical signals only: a free panel with a metric that looks like a business one raises warning DSH-06 (the business
dashboard is separate; references/dashboards.md §7). Your own technical prefixes: YAML field 'technical_prefixes'.
Proxy metrics (HAProxy, NGINX, Envoy, Istio, ALB) and queries that do not filter the service are errors (DSH-07).

With the application running, check that every metric and label exists; and that no Feign client was left out:
    python gen_dashboard.py <yaml> --metrics http://localhost:8080/actuator/prometheus --scan src/main

Exit codes: 0 ok · 1 --check found a difference · 2 configuration error or missing SDK.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lint_metrics  # noqa: E402
import lint_rules  # noqa: E402
import obs_yaml  # noqa: E402

SDK_PIN = "grafana-foundation-sdk~=0.0.22"

@dataclass
class Signal:
    """Where the RED of one direction comes from: histogram, labels of an endpoint and what is an error."""
    metric: str
    endpoint_labels: List[str]
    error_match: str
    error_by: List[str] = field(default_factory=list)


# Micrometer: inbound error = 5xx; outbound = everything that is not 2xx/3xx, including "no response"
# (outcome UNKNOWN / status CLIENT_ERROR). Feign's default keys differ from Spring's (languages/java-kotlin.md §5.1).
CONVENTIONS: Dict[str, Dict[str, Signal]] = {
    "otel": {
        "inbound": Signal("http_server_request_duration_seconds", ["http_request_method", "http_route"],
                          'error_type!=""', ["error_type"]),
        "http": Signal("http_client_request_duration_seconds", ["http_request_method", "url_template"], 'error_type!=""'),
        "db": Signal("db_client_operation_duration_seconds", ["db_operation_name", "db_collection_name"], 'error_type!=""'),
        "messaging": Signal("messaging_client_operation_duration_seconds",
                            ["messaging_operation_name", "messaging_destination_name"], 'error_type!=""'),
    },
    "micrometer": {
        "inbound": Signal("http_server_requests_seconds", ["method", "uri"], 'status=~"5.."', ["status", "exception"]),
        "http": Signal("http_client_requests_seconds", ["method", "uri"], 'outcome!~"SUCCESS|REDIRECTION|INFORMATIONAL"'),
        "feign": Signal("http_client_requests_seconds", ["http_method", "http_url"], 'http_status_code!~"[123].."'),
    },
}
# the OTel agent instruments the HTTP client underneath Feign
CONVENTIONS["otel"]["feign"] = CONVENTIONS["otel"]["http"]
VIZ = ("timeseries", "stat", "gauge", "table")
MAX_PANELS = 20  # DSH-01
RATE_FUNCS = re.compile(r"\b(rate|irate|increase|delta|idelta|deriv)\s*\(")
# _total and _bucket are always cumulative. _count/_sum only when they come from a histogram (unit suffix before):
# db_client_connection_count (semconv UpDownCounter) is an instantaneous value and must not be flagged.
COUNTER_SERIES = re.compile(
    r"\b[a-zA-Z_:][a-zA-Z0-9_:]*(_total|_bucket|_(seconds|milliseconds|bytes|ratio)_(count|sum))\b")
AVG_LATENCY = re.compile(r"_sum\b[^/]*\)\s*/\s*[^/]*_count\b", re.S)
# DSH-06: the service dashboard only has technical signals. A metric whose name matches none of these prefixes
# (technical semconv, runtime, infra) and does not end in a technical unit is treated as a probable business metric.
TECHNICAL_PREFIXES = (
    "http_", "rpc_", "grpc_", "db_", "messaging_", "kafka_", "rabbitmq_", "redis_", "dns_", "tls_",
    "process_", "system_", "container_", "kube_", "k8s_", "node_", "machine_", "cpu_", "memory_",
    "jvm_", "go_", "python_", "nodejs_", "v8js_", "dotnet_", "aspnetcore_", "kestrel_", "ruby_", "beam_",
    "erlang_", "rust_", "hikaricp_", "tomcat_", "executor_", "thread_", "otelcol_", "otel_", "prometheus_",
    "gen_ai_", "faas_", "scrape_",
)
TECHNICAL_SUFFIX = re.compile(r"_(seconds|milliseconds|bytes|ratio|percent)(_bucket|_count|_sum|_total)?$")
METRIC_REF = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\s*[{\[]")
PROMQL_WORDS = {"by", "without", "on", "ignoring", "group_left", "group_right", "offset", "bool"}
TECHNICAL_NAMES = {"up", "scrape_duration_seconds", "scrape_samples_scraped"}
BURN_FAST, BURN_SLOW = 14.4, 6.0


class ConfigError(ValueError):
    pass


@dataclass
class Slo:
    name: str
    title: str
    target: float
    window: str
    good: str
    total: str


@dataclass
class Result:
    dashboard: Dict[str, Any]
    warnings: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------- configuration


def _req(cfg: Dict[str, Any], key: str, where: str = "") -> Any:
    value = cfg.get(key)
    if value in (None, "", []):
        raise ConfigError(f"{where}'{key}' is required")
    return value


def validate(cfg: Any) -> List[str]:
    """Configuration errors (empty list = ok)."""
    if not isinstance(cfg, dict):
        return ["the file must be a YAML mapping"]
    errors: List[str] = []
    for key in ("service", "selector", "env_label", "environments", "inbound"):
        if cfg.get(key) in (None, "", []):
            errors.append(f"'{key}' is required")
    ds = cfg.get("datasource")
    if ds is not None and not (isinstance(ds, dict) and ds.get("uid")):
        errors.append("'datasource' needs type and uid")
    if cfg.get("environments") is not None and not isinstance(cfg.get("environments"), list):
        errors.append("'environments' must be a list (the first one is the default)")
    inbound = cfg.get("inbound")
    convention = cfg.get("convention", "otel")
    if convention not in CONVENTIONS:
        return errors + [f"'convention' must be {' | '.join(CONVENTIONS)}"]
    if isinstance(inbound, dict):
        if inbound.get("metric") and re.search(r"_(bucket|count|sum)$", str(inbound["metric"])):
            errors.append("'inbound.metric' is the histogram base name, without _bucket/_count/_sum")
    elif inbound is not None:
        errors.append("'inbound' must be a mapping")
    for i, dep in enumerate(cfg.get("dependencies") or []):
        where = f"dependencies[{i}]"
        if not isinstance(dep, dict) or not dep.get("name"):
            errors.append(f"{where}: 'name' is required")
            continue
        kinds = [k for k in CONVENTIONS[convention] if k != "inbound"]
        if dep.get("kind") not in kinds and not all(dep.get(k) for k in ("metric", "endpoint_labels", "error_match")):
            errors.append(f"{where} ({dep['name']}): 'kind' must be {' | '.join(kinds)} (convention {convention}), or give "
                          "'metric', 'endpoint_labels' and 'error_match' (DSH-08: rate, errors and latency per endpoint)")
    for where, entry in [("inbound", inbound)] + [
            (f"dependencies[{i}]", x) for i, x in enumerate(cfg.get("dependencies") or [])]:
        if not isinstance(entry, dict):
            continue
        labels = entry.get("endpoint_labels")
        if labels is not None and not (isinstance(labels, list) and labels and all(isinstance(x, str) for x in labels)):
            errors.append(f"{where}: 'endpoint_labels' must be a list of labels, e.g. [method, uri]")
        proxy = lint_rules.is_proxy(str(entry.get("metric") or ""))
        if proxy:
            errors.append(f"{where}: DSH-07: proxy metric ({proxy}); use the metric the service emits. If it does not "
                          "exist, propose the instrumentation instead of replacing it")
    for section in ("saturation", "panels"):
        for i, p in enumerate(cfg.get(section) or []):
            errors.extend(_validate_panel(p, f"{section}[{i}]"))
            errors.extend(_validate_scope(p, f"{section}[{i}]", str(cfg.get("service") or "")))
    tp = cfg.get("technical_prefixes")
    if tp is not None and not (isinstance(tp, list) and all(isinstance(x, str) and x for x in tp)):
        errors.append("'technical_prefixes' must be a list of prefixes (text)")
    for i, link in enumerate(cfg.get("links") or []):
        if not isinstance(link, dict) or not link.get("title") or not link.get("url"):
            errors.append(f"links[{i}]: 'title' and 'url' are required")
    return errors


def _validate_panel(p: Any, where: str) -> List[str]:
    if not isinstance(p, dict):
        return [f"{where}: must be a mapping"]
    errors = []
    title = p.get("title") or "?"
    for key in ("title", "unit", "description"):
        if not p.get(key):
            hint = " (DSH-03: every panel has a unit)" if key == "unit" else \
                " (what to look for)" if key == "description" else ""
            errors.append(f"{where} ({title}): '{key}' is required{hint}")
    if not p.get("expr") and not p.get("queries"):
        errors.append(f"{where} ({title}): give 'expr' or 'queries'")
    if p.get("viz", "timeseries") not in VIZ:
        errors.append(f"{where} ({title}): 'viz' must be {' | '.join(VIZ)}")
    width = p.get("width", 12)
    if not isinstance(width, int) or not 1 <= width <= 24:
        errors.append(f"{where} ({title}): 'width' must be an integer from 1 to 24")
    return errors


def panel_exprs(p: Any) -> List[str]:
    if not isinstance(p, dict):
        return []
    found = [p.get("expr")] + [x.get("expr") for x in p.get("queries") or [] if isinstance(x, dict)]
    return [str(e) for e in found if e]


def _validate_scope(p: Any, where: str, service: str) -> List[str]:
    """DSH-07: a panel of the service dashboard only shows the service, and never through the proxy."""
    errors = []
    title = p.get("title") or "?" if isinstance(p, dict) else "?"
    allowed = str(p.get("service_filter") or "").strip() if isinstance(p, dict) else ""
    for expr in panel_exprs(p):
        proxy = lint_rules.is_proxy(expr)
        if proxy:
            errors.append(f"{where} ({title}): DSH-07: proxy metric ({proxy}) — it covers everything behind the proxy. Use "
                          "the service's metric; the proxy's dashboard goes in 'links'")
            continue
        marked = expr.replace("{{selector}}", 'service_selector="1"')
        for metric, labels in lint_rules.selectors(marked):
            text = " ".join(f'{k}{op}"{v}"' for k, (op, v) in labels.items())
            ours = "service_selector" in labels or (allowed and allowed in text) or any(
                op in ("=", "=~") and service.lower() in v.lower() for op, v in labels.values())
            if not ours:
                errors.append(f"{where} ({title}): DSH-07: {metric} is not filtered by the service; use {{{{selector}}}}, a "
                              f"label with the service's name, or declare which label identifies its resource, e.g. "
                              f"service_filter: queue=\"orders\"")
                break
    return errors


def load_config(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        cfg = obs_yaml.load(fh.read())
    errors = validate(cfg)
    if errors:
        raise ConfigError("; ".join(errors))
    return cfg


def load_slos(paths: List[str]) -> Tuple[List[Slo], List[str]]:
    """Reads OpenSLO SLOs with ratioMetric. Other types become a warning (there is no query for the panel)."""
    slos: List[Slo] = []
    warnings: List[str] = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            docs = obs_yaml.load_all(fh.read())
        for doc in docs:
            if not isinstance(doc, dict) or doc.get("kind") != "SLO":
                continue
            meta, spec = doc.get("metadata") or {}, doc.get("spec") or {}
            name = meta.get("name") or "?"
            indicator = ((spec.get("indicator") or {}).get("spec") or {})
            ratio = indicator.get("ratioMetric") or {}
            try:
                good = ratio["good"]["metricSource"]["spec"]["query"]
                total = ratio["total"]["metricSource"]["spec"]["query"]
            except (KeyError, TypeError):
                warnings.append(f"SLO {name}: only ratioMetric with good/total is supported — panels omitted")
                continue
            objectives = spec.get("objectives") or []
            if not objectives or objectives[0].get("target") is None:
                warnings.append(f"SLO {name}: no objectives[0].target — panels omitted")
                continue
            if len(objectives) > 1:
                warnings.append(f"SLO {name}: only the first objective goes into the dashboard")
            windows = spec.get("timeWindow") or [{}]
            slos.append(Slo(
                name=name,
                title=meta.get("displayName") or name,
                target=float(objectives[0]["target"]),
                window=str(windows[0].get("duration") or "28d"),
                good=" ".join(str(good).split()),
                total=" ".join(str(total).split()),
            ))
    return slos, warnings


# --------------------------------------------------------------------------- PromQL (without the SDK)


def selector(cfg: Dict[str, Any], extra: str = "") -> str:
    parts = [str(cfg["selector"]).strip(), f'{cfg["env_label"]}="$env"']
    if cfg.get("version_label"):
        parts.append(f'{cfg["version_label"]}=~"$version"')
    if extra:
        parts.append(extra.strip())
    return ",".join(p for p in parts if p)


def expand(expr: str, cfg: Dict[str, Any]) -> str:
    return " ".join(str(expr).replace("{{selector}}", selector(cfg)).split())


def _ratio(good: str, total: str) -> str:
    return f"({good}) / ({total})"


def slo_queries(slo: Slo) -> Dict[str, str]:
    def at(q: str, window: str) -> str:
        return q.replace("{{.window}}", window).replace("{{ .window }}", window)

    sli = _ratio(at(slo.good, slo.window), at(slo.total, slo.window))
    allowed = round(1 - slo.target, 10)
    return {
        "sli": sli,
        "budget": f"1 - (1 - {sli}) / {allowed}",
        "burn_1h": f"(1 - {_ratio(at(slo.good, '1h'), at(slo.total, '1h'))}) / {allowed}",
        "burn_6h": f"(1 - {_ratio(at(slo.good, '6h'), at(slo.total, '6h'))}) / {allowed}",
    }


def signal(cfg: Dict[str, Any], dep: Optional[Dict[str, Any]] = None) -> Signal:
    """Convention defaults overridden by what the YAML entry gives. dep=None: inbound."""
    entry = cfg["inbound"] if dep is None else dep
    base = CONVENTIONS[cfg.get("convention", "otel")].get("inbound" if dep is None else str(dep.get("kind")))
    base = base or Signal("", [], "")
    if entry.get("route_label") and not entry.get("endpoint_labels"):       # older YAMLs
        base = Signal(base.metric, [*base.endpoint_labels[:-1], str(entry["route_label"])], base.error_match, base.error_by)
    return Signal(str(entry.get("metric") or base.metric), list(entry.get("endpoint_labels") or base.endpoint_labels),
                  str(entry.get("error_match") or base.error_match), list(entry.get("error_by") or base.error_by))


def endpoint_queries(sig: Signal, sel: str) -> Dict[str, str]:
    """RED per endpoint: rate, error rate, p95 and p99."""
    by = ", ".join(sig.endpoint_labels)
    total = f"sum by ({by}) (rate({sig.metric}_count{{{sel}}}[$__rate_interval]))"
    failed = f"sum by ({by}) (rate({sig.metric}_count{{{sel},{sig.error_match}}}[$__rate_interval]))"
    buckets = f"sum by (le, {by}) (rate({sig.metric}_bucket{{{sel}}}[$__rate_interval]))"
    return {
        "requests": f"topk(10, {total})",
        # "or total * 0": an endpoint without errors shows 0%, which is different from having no data
        "errors": f"topk(10, ({failed} or {total} * 0) / {total})",
        "p95": f"topk(10, histogram_quantile(0.95, {buckets}))",
        "p99": f"topk(10, histogram_quantile(0.99, {buckets}))",
    }


def inbound_selector(cfg: Dict[str, Any]) -> str:
    return selector(cfg, f'{signal(cfg).endpoint_labels[-1]}=~"$route"')


def red_queries(cfg: Dict[str, Any]) -> Dict[str, str]:
    sig, sel = signal(cfg), inbound_selector(cfg)
    by, m = ", ".join(sig.endpoint_labels), sig.metric
    queries = endpoint_queries(sig, sel)
    queries["heatmap"] = f"sum by (le) (increase({m}_bucket{{{sel}}}[$__rate_interval]))"
    queries["slowest"] = f"topk(10, histogram_quantile(0.95, sum by (le, {by}) (rate({m}_bucket{{{sel}}}[$__range]))))"
    if sig.error_by:
        queries["error_types"] = (f"sum by ({', '.join(sig.error_by)}) "
                                  f"(rate({m}_count{{{sel},{sig.error_match}}}[$__rate_interval]))")
    return queries


def dependency_queries(cfg: Dict[str, Any], dep: Dict[str, Any]) -> Dict[str, str]:
    return endpoint_queries(signal(cfg, dep), selector(cfg, str(dep.get("match") or "")))


def lint_expr(expr: str) -> List[str]:
    """Problems the dashboard must not have: DSH-04 (counter without a rate) and MET-03 (average latency)."""
    problems = []
    if COUNTER_SERIES.search(expr) and not RATE_FUNCS.search(expr):
        problems.append("DSH-04: counter/histogram without rate()/increase() — the raw value means nothing")
    if AVG_LATENCY.search(expr):
        problems.append("MET-03: _sum / _count is average latency — use histogram_quantile")
    return problems


def business_warnings(cfg: Dict[str, Any]) -> List[str]:
    """DSH-06: free panels (saturation/panels) that use a metric that looks like a business one.

    Heuristic: a metric is technical if its name starts with a technical prefix (TECHNICAL_PREFIXES +
    technical_prefixes from the YAML) or ends in a technical unit (_seconds, _bytes, _ratio). The rest
    (e.g. checkout_orders_created_total, auth_logins_total) raises a warning: it goes in the business dashboard.
    """
    extra = tuple(str(x) for x in (cfg.get("technical_prefixes") or []))
    prefixes = TECHNICAL_PREFIXES + extra
    warnings = []
    for section in ("saturation", "panels"):
        for p in cfg.get(section) or []:
            if not isinstance(p, dict):
                continue
            exprs = panel_exprs(p)
            names = set()
            for expr in exprs:
                for name in METRIC_REF.findall(str(expr or "").replace("{{selector}}", "")):
                    if name in PROMQL_WORDS or name in TECHNICAL_NAMES or name.startswith(prefixes) or TECHNICAL_SUFFIX.search(name):
                        continue
                    names.add(name)
            if names:
                warnings.append(
                    f"DSH-06: panel '{p.get('title') or '?'}' ({section}) uses {', '.join(sorted(names))}, "
                    f"which looks like a business metric. Move it to the journey's business dashboard and leave only a "
                    f"link here (references/dashboards.md §7). If it is technical, add the prefix to "
                    f"'technical_prefixes'")
    return warnings


def missing_series(cfg: Dict[str, Any], exposition: str) -> List[str]:
    """What the dashboard queries and the application does not export (a panel that would be born empty)."""
    families = lint_metrics.parse_exposition(exposition)
    out = []
    for name, dep in [("inbound", None)] + [(d["name"], d) for d in cfg.get("dependencies") or []]:
        sig = signal(cfg, dep)
        family = families.get(sig.metric)
        if family is None:
            out.append(f"{name}: {sig.metric} is not exported (no call yet, or not instrumented: DSH-08)")
            continue
        matchers = lint_rules.MATCHER.findall(str((dep or {}).get("match") or ""))
        series = [x for x in family.series if all(op != "=" or x.get(k) == v for k, op, v in matchers)]
        if not series:
            out.append(f"{name}: no series of {sig.metric} with {dep['match']}")
            continue
        labels = [*sig.endpoint_labels, *(k for k, _, _ in lint_rules.MATCHER.findall(sig.error_match))]
        absent = [x for x in dict.fromkeys(labels) if not any(x in one for one in series)]
        if absent:
            out.append(f"{name}: {sig.metric} has no label {', '.join(absent)}; it has {', '.join(sorted(series[0]))}")
        if f"{sig.metric}_bucket" not in exposition:
            out.append(f"{name}: {sig.metric} has no buckets: without a histogram there is no p95/p99 (MET-10)")
    for section in ("saturation", "panels"):
        for p in cfg.get(section) or []:
            for expr in panel_exprs(p):
                for metric, labels in lint_rules.selectors(expr.replace("{{selector}}", 'service_selector="1"')):
                    base = re.sub(r"_(bucket|count|sum)$", "", metric)
                    if "service_selector" in labels and metric not in families and base not in families:
                        out.append(f"panel '{p.get('title')}': {metric} is not exported")
    return out


FEIGN = re.compile(r"@FeignClient\s*\(((?:[^()\"]|\"[^\"]*\")*)\)(?:\s|@\w+(?:\([^)]*\))?|public|internal)*interface\s+(\w+)")


def feign_clients(path: str) -> List[Tuple[str, str]]:
    """[(interface, client name)] of every Feign client in the code."""
    out = []
    for folder, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in lint_rules.SKIP_DIRS)
        for n in sorted(names):
            if n.endswith((".java", ".kt")):
                with open(os.path.join(folder, n), encoding="utf-8", errors="replace") as fh:
                    for args, interface in FEIGN.findall(fh.read()):
                        name = re.search(r"\b(?:name|value)\s*=\s*\"([^\"]+)\"", args) or re.match(r"\s*\"([^\"]+)\"", args)
                        out.append((interface, name.group(1) if name else ""))
    return out


def missing_clients(cfg: Dict[str, Any], path: str) -> List[str]:
    text = " ".join(f"{d.get('name')} {d.get('match') or ''}" for d in cfg.get("dependencies") or []).lower()
    return [f"DSH-08: Feign client {interface}{f' ({name})' if name else ''} is in the code and not in 'dependencies'"
            for interface, name in feign_clients(path)
            if interface.lower() not in text and not (name and re.search(rf"\b{re.escape(name.lower())}\b", text))]


# --------------------------------------------------------------------------- dashboard (SDK)


def _import_sdk():
    if sys.version_info < (3, 11):
        raise ConfigError(f"generating the JSON requires Python >= 3.11 (this is {sys.version.split()[0]})")
    try:
        from grafana_foundation_sdk.builders import (dashboard, gauge, heatmap, prometheus, stat,
                                                     table, timeseries, common as cb)
        from grafana_foundation_sdk.cog.encoder import JSONEncoder
        from grafana_foundation_sdk.models import common, dashboard as dm, prometheus as pm
    except ImportError:
        raise ConfigError(f"Grafana Foundation SDK not installed: pip install '{SDK_PIN}'") from None
    return locals()


def _sdk_version_warning() -> Optional[str]:
    try:
        from importlib.metadata import version
        v = version("grafana-foundation-sdk")
    except Exception:  # noqa: BLE001
        return None
    if "!" in v:
        return (f"grafana-foundation-sdk {v} is an old release with an epoch (Grafana 10/11); "
                f"install '{SDK_PIN}'")
    return None


def build(cfg: Dict[str, Any], slos: List[Slo]) -> Result:
    sdk = _import_sdk()
    D, dm, common, cb, pm = sdk["dashboard"], sdk["dm"], sdk["common"], sdk["cb"], sdk["pm"]
    prom = sdk["prometheus"]
    warnings: List[str] = []
    service = cfg["service"]
    ds_cfg = cfg.get("datasource") or {"type": "prometheus", "uid": "prometheus"}
    ds = common.DataSourceRef(type_val=ds_cfg.get("type", "prometheus"), uid=ds_cfg["uid"])
    next_id = iter(range(1, 1000))
    panel_count = 0

    def q(expr: str, legend: str = "", ref: str = "A", exemplar: bool = False):
        for problem in lint_expr(expr):
            warnings.append(f"query {expr[:60]}…: {problem}")
        b = prom.Dataquery().expr(expr).ref_id(ref)
        if legend:
            b = b.legend_format(legend)
        if exemplar:
            b = b.exemplar(True)
        return b

    def thresholds(steps: List[Tuple[Optional[float], str]]):
        return D.ThresholdsConfig().mode(dm.ThresholdsMode.ABSOLUTE).steps(
            [dm.Threshold(value=v, color=c) for v, c in steps])

    def legend():
        return cb.VizLegendOptions().show_legend(True).display_mode(common.LegendDisplayMode.LIST) \
            .placement(common.LegendPlacement.BOTTOM)

    def finish(panel, title: str, desc: str, unit: str, w: int, h: int = 8):
        nonlocal panel_count
        panel_count += 1
        return panel.id(next(next_id)).title(title).description(desc).unit(unit) \
            .datasource(ds).span(w).height(h)

    def ts(title, desc, unit, queries, w=12, steps=None, line=False, h=8):
        p = sdk["timeseries"].Panel().legend(legend()).tooltip(
            cb.VizTooltipOptions().mode(common.TooltipDisplayMode.MULTI).sort(common.SortOrder.DESCENDING))
        for b in queries:
            p = p.with_target(b)
        if steps:
            p = p.thresholds(thresholds(steps))
            if line:
                p = p.thresholds_style(cb.GraphThresholdsStyleConfig().mode(common.GraphThresholdsStyleMode.LINE))
        return finish(p, title, desc, unit, w, h)

    def single(kind, title, desc, unit, queries, w, steps, h=6, **extra):
        p = sdk[kind].Panel().reduce_options(
            cb.ReduceDataOptions().calcs(["lastNotNull"]).values(False))
        for b in queries:
            p = p.with_target(b)
        if steps:
            p = p.thresholds(thresholds(steps))
        for k, v in extra.items():
            p = getattr(p, k)(v)
        return finish(p, title, desc, unit, w, h)

    def row(title):
        return D.Row(title).id(next(next_id))

    env_default = str(cfg["environments"][0])
    question = cfg.get("question") or "Is the service healthy? If not, where?"
    desc_parts = [f"Question: {question}", f"Audience: {cfg.get('audience') or 'on-call'}"]
    if cfg.get("owner"):
        desc_parts.append(f"Owner: {cfg['owner']}")
    desc_parts.append("Generated by scripts/gen_dashboard.py — edit the YAML, not the UI.")

    d = (D.Dashboard(cfg.get("title") or f"{service} — overview")
         .uid(cfg.get("uid") or f"{service}-overview")
         .description(" · ".join(desc_parts))
         .tags([service, "service-overview", "managed-by-code"])
         .timezone("browser").time("now-6h", "now").refresh("1m")
         .tooltip(dm.DashboardCursorSync.CROSSHAIR)
         .with_variable(D.CustomVariable("env").label("Environment")
                        .values(",".join(str(e) for e in cfg["environments"]))
                        .current(dm.VariableOption(text=env_default, value=env_default)))
         .annotation(D.AnnotationQuery().name("Deploys")
                     .datasource(common.DataSourceRef(type_val="grafana", uid="-- Grafana --"))
                     .enable(True).icon_color("blue")
                     .target(_TagsQuery(["deploy", service]))))
    inbound = signal(cfg)
    if cfg.get("version_label"):
        m = inbound.metric
        base = f'{cfg["selector"]},{cfg["env_label"]}="$env"'
        d = d.with_variable(
            D.QueryVariable("version").label("Version").datasource(ds)
            .query(f'label_values({m}_count{{{base}}}, {cfg["version_label"]})')
            .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED)
            .include_all(True).all_value(".*").multi(True)
            .current(dm.VariableOption(text="All", value="$__all")))
    route = inbound.endpoint_labels[-1]
    d = d.with_variable(
        D.QueryVariable("route").label("Endpoint").datasource(ds)
        .query(f'label_values({inbound.metric}_count{{{cfg["selector"]},{cfg["env_label"]}="$env"}}, {route})')
        .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED)
        .include_all(True).all_value(".*").multi(True)
        .current(dm.VariableOption(text="All", value="$__all")))
    for link in cfg.get("links") or []:
        d = d.link(D.DashboardLink(str(link["title"])).type(dm.DashboardLinkType.LINK)
                   .url(str(link["url"])).target_blank(True).keep_time(True))

    # Row 1 — SLOs
    if slos:
        d = d.with_row(row("SLOs"))
        # One panel per question, one series per SLO: with SLOs per journey, panels per SLO would not fit (DSH-01).
        sq = [(slo, slo_queries(slo), chr(65 + i)) for i, slo in enumerate(slos[:26])]
        d = d.with_panel(single(
            "stat", "SLI per SLO", "Compare with the target in the name. SLO queries do not follow $env. A long window is "
            "expensive: prefer recording rules (dashboards.md, section 10).", "percentunit",
            [q(x["sli"], f"{slo.title} (target {slo.target * 100:g}%, {slo.window})", ref) for slo, x, ref in sq],
            12, None, decimals=3))
        d = d.with_panel(single(
            "gauge", "Remaining budget per SLO",
            "Below 25%: follow the SLO's error budget policy. Negative = exhausted.", "percentunit",
            [q(x["budget"], slo.title, ref) for slo, x, ref in sq], 12,
            [(None, "red"), (0, "orange"), (0.25, "green")], max=1))
        for window, key, limit in (("1h", "burn_1h", BURN_FAST), ("6h", "burn_6h", BURN_SLOW)):
            d = d.with_panel(ts(
                f"Burn rate {window} per SLO", f"The line that goes above {limit:g} is the journey that is paging.",
                "x", [q(x[key], slo.title, ref) for slo, x, ref in sq], w=12, h=6,
                steps=[(None, "green"), (limit, "red")], line=True))
    elif cfg.get("slos"):
        warnings.append("no usable SLO found — SLO row omitted")
    else:
        warnings.append("no SLOs: the SLO row (mandatory in the default dashboard) was left out")

    # Row 2 — inbound RED per endpoint
    def endpoint_panels(queries: Dict[str, str], sig: Signal, prefix: str, hints: Tuple[str, str, str],
                        steps=None) -> List[Any]:
        name = " ".join(f"{{{{{x}}}}}" for x in sig.endpoint_labels)
        return [
            ts(f"{prefix}Rate per endpoint", hints[0], "reqps", [q(queries["requests"], name)], w=8),
            ts(f"{prefix}Error rate per endpoint", hints[1], "percentunit", [q(queries["errors"], name)], w=8),
            ts(f"{prefix}Latency p95 / p99 per endpoint", hints[2], "s",
               [q(queries["p95"], f"p95 {name}", "A", exemplar=True), q(queries["p99"], f"p99 {name}", "B")],
               w=8, steps=steps, line=True),
        ]

    rq = red_queries(cfg)
    lat_steps = None
    if cfg["inbound"].get("latency_threshold") is not None:
        lat_steps = [(None, "green"), (float(cfg["inbound"]["latency_threshold"]), "red")]
    d = d.with_row(row("Inbound (RED per endpoint)"))
    for p in endpoint_panels(rq, inbound, "", (
            "Sudden drop on every endpoint = problem before the service (LB, DNS, client).",
            "One endpoint rising alone = localized regression; all of them = dependency or resource.",
            "p99 above the line = latency SLO at risk. Click an exemplar to open the trace."), lat_steps):
        d = d.with_panel(p)
    if "error_types" in rq:
        d = d.with_panel(ts("Errors by type", "A new type right after a deploy (blue annotation) = regression.", "reqps",
                            [q(rq["error_types"], " ".join(f"{{{{{x}}}}}" for x in inbound.error_by))], w=8))
    hm = sdk["heatmap"].Panel().calculate(False).with_target(
        q(rq["heatmap"], "{{le}}").format(pm.PromQueryFormat.HEATMAP))
    d = d.with_panel(finish(hm, "Latency distribution",
                            "Two bands (bimodal) = two paths, e.g. cached and uncached.", "s", 8))
    tb = sdk["table"].Panel().with_target(
        q(rq["slowest"], f"{{{{{route}}}}}").instant().format(pm.PromQueryFormat.TABLE))
    d = d.with_panel(finish(tb, "Slowest endpoints (p95 over the period)",
                            "A new endpoint at the top after a deploy = localized regression.", "s", 8))

    # Row 3 — one row per outbound client (critical ones first). RED per endpoint is mandatory (DSH-08), so what does
    # not fit in the panel budget starts collapsed instead of being left out.
    deps = sorted(cfg.get("dependencies") or [], key=lambda dep: not dep.get("critical"))
    budget = MAX_PANELS - panel_count - sum(len(cfg.get(x) or []) for x in ("saturation", "panels"))
    for i, dep in enumerate(deps):
        before = panel_count
        panels = endpoint_panels(dependency_queries(cfg, dep), signal(cfg, dep), f"{dep['name']} — ", (
            "Drop with stable inbound = open circuit breaker or cache; rise = retries.",
            "Errors here together with inbound errors = probable cause.",
            "Dependency slow before the service becomes slow."))
        r = row(f"Outbound: {dep['name']}{' (critical)' if dep.get('critical') else ''}")
        if dep.get("critical") and 3 * (i + 1) <= budget:
            d = d.with_row(r)
            for p in panels:
                d = d.with_panel(p)
        else:
            for p in panels:
                r = r.with_panel(p)
            d = d.with_row(r.collapsed(True))
            panel_count = before
    if not deps:
        warnings.append("no dependencies: fill in 'dependencies' from coverage.md")

    # Rows 4 and 5 — saturation and specific panels
    for section, title in (("saturation", "Saturation"), ("panels", "Specific")):
        items = cfg.get(section) or []
        if not items:
            continue
        d = d.with_row(row(title))
        for p in items:
            queries = p.get("queries") or [{"expr": p["expr"], "legend": p.get("legend", "")}]
            targets = [q(expand(x["expr"], cfg), str(x.get("legend") or ""), chr(65 + i))
                       for i, x in enumerate(queries)]
            steps = None
            if p.get("thresholds"):
                steps = [(None, "green")] + [(float(t["value"]), str(t["color"])) for t in p["thresholds"]]
            viz, w = p.get("viz", "timeseries"), int(p.get("width", 12))
            if viz == "timeseries":
                d = d.with_panel(ts(p["title"], p["description"], p["unit"], targets, w=w,
                                    steps=steps, line=bool(steps)))
            elif viz in ("stat", "gauge"):
                d = d.with_panel(single(viz, p["title"], p["description"], p["unit"], targets[:1], w, steps))
            else:
                tb = sdk["table"].Panel()
                for t in targets:
                    tb = tb.with_target(t.instant().format(pm.PromQueryFormat.TABLE))
                d = d.with_panel(finish(tb, p["title"], p["description"], p["unit"], w))

    if panel_count > MAX_PANELS:
        warnings.append(f"DSH-01: {panel_count} panels (maximum ~{MAX_PANELS}); move "
                        f"specific panels to component dashboards with a link")
    sdk_warning = _sdk_version_warning()
    if sdk_warning:
        warnings.append(sdk_warning)

    out = json.loads(json.dumps(d.build(), cls=sdk["JSONEncoder"]))
    _strip_placement(out)
    return Result(out, warnings)


class _TagsQuery:
    """Target of Grafana's native annotation by tags (the SDK has no builder for it)."""

    def __init__(self, tags: List[str]):
        self.tags = tags

    def to_json(self) -> Dict[str, Any]:
        return {"type": "tags", "tags": self.tags, "limit": 100, "matchAny": False}

    def build(self) -> "_TagsQuery":  # the SDK only calls build() and then to_json()
        return self


def _strip_placement(dash: Dict[str, Any]) -> None:
    """The SDK sets links and annotations to placement=inControlsMenu (hidden in a menu). We want them visible."""
    for item in dash.get("links") or []:
        item.pop("placement", None)
    for item in (dash.get("annotations") or {}).get("list") or []:
        item.pop("placement", None)


def all_panels(dash: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Panels, including the ones inside collapsed rows."""
    return [x for p in dash.get("panels") or [] for x in [p, *(p.get("panels") or [])]]


def render(dash: Dict[str, Any]) -> str:
    return json.dumps(dash, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- CLI


def _slo_paths(cfg: Dict[str, Any], config_path: str, cli: Optional[List[str]]) -> List[str]:
    if cli:
        return cli
    base = os.path.dirname(os.path.abspath(config_path))
    paths = []
    for entry in cfg.get("slos") or []:
        path = os.path.normpath(os.path.join(base, str(entry)))
        if os.path.isdir(path):
            paths.extend(sorted(os.path.join(path, f) for f in os.listdir(path) if f.endswith((".yaml", ".yml"))))
        elif os.path.exists(path):
            paths.append(path)
        else:
            raise ConfigError(f"SLO not found: {entry} (relative to {base})")
    return paths


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Generates the default Grafana service dashboard with the Foundation SDK.")
    ap.add_argument("config", help="YAML in the format of templates/dashboard.yaml")
    ap.add_argument("--slo", action="append", help="OpenSLO file (repeatable); default: 'slos' field of the YAML")
    ap.add_argument("--out", help="output file; default: <YAML dir>/grafana/<uid>.json")
    ap.add_argument("--check", action="store_true", help="does not write; exits with 1 if the versioned JSON is out of date")
    ap.add_argument("--metrics", metavar="FILE|URL", help="/metrics or /actuator/prometheus: checks that every metric and label exists")
    ap.add_argument("--scan", metavar="DIR", help="source code: checks that every Feign client has its row")
    ap.add_argument("--stdout", action="store_true", help="prints the JSON instead of writing it")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        slos, warnings = load_slos(_slo_paths(cfg, args.config, args.slo))
        warnings += business_warnings(cfg)
        if args.scan:
            warnings += missing_clients(cfg, args.scan)
        if args.metrics:
            warnings += missing_series(cfg, lint_metrics.read_exposition(args.metrics))
        elif not args.check:
            print("note: metrics and labels not checked against the application; use --metrics <file or URL of /metrics>",
                  file=sys.stderr)
        result = build(cfg, slos)
    except (ConfigError, obs_yaml.YamlError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for w in warnings + result.warnings:
        print(f"warning: {w}", file=sys.stderr)

    text = render(result.dashboard)
    if args.stdout:
        sys.stdout.write(text)
        return 0
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.config)), "grafana",
                                   f"{result.dashboard['uid']}.json")
    current = None
    if os.path.exists(out):
        with open(out, encoding="utf-8") as fh:
            current = fh.read()
    if args.check:
        if current == text:
            print(f"ok: {out} up to date")
            return 0
        print(f"out of date: {out} — run gen_dashboard.py without --check and version the result", file=sys.stderr)
        return 1
    if current == text:
        print(f"UNCHANGED {out}")
        return 0
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    n = sum(1 for p in all_panels(result.dashboard) if p.get("type") != "row")
    print(f"{'UPDATE' if current else 'CREATE'} {out} ({n} panels)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
