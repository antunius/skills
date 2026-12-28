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

'kind: shared' in the YAML (templates/shared-dashboards/) generates, instead, the two dashboards that serve every
microservice without a YAML per service: one with a $service variable and the list of all services
(references/dashboards.md, section 2.1).

'kind: business' (templates/business-dashboard.yaml) generates the business dashboard of one journey: volume, funnel,
refusals by reason, value and status of the SLOs, with links to the services (references/dashboards.md, section 7).

Rows generated for one service (references/dashboards.md, section 2): Health (strip + versions + one table with every
SLO + burn rate) → Inbound (traffic, errors and p99 per endpoint over time; tables of endpoints, failure causes and 4xx) → Consumers ('consumers': table + lag) → Outbound (one table per client, critical ones first) → Saturation
('runtime: jvm', 'kubernetes') → optional 'blocks' (disk, network, circuit_breaker) → free panels ('saturation', 'panels'). A row of consumers, clients or saturation that
does not fit in the panel budget (DSH-01) starts collapsed. Variables $env, $route (+ $version),
deploy annotations (tags deploy + service) and links at the top.

'convention: otel | micrometer' in the YAML sets metric, endpoint labels and what counts as an error; each entry can
override them (metric, endpoint_labels, error_match). A Feign client is 'kind: feign'.

Technical signals only: a free panel with a metric that looks like a business one raises warning DSH-06 (the business
dashboard is separate, 'kind: business'; references/dashboards.md §7). Your own technical prefixes: YAML field 'technical_prefixes'.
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
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import business_presets as business  # noqa: E402
import dashboard_presets as presets  # noqa: E402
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
    # Inbound only. ok_match: the opposite of error_match; failures that answer fast would lower the p99.
    # client_match: 4xx, which is not an error of the service but shows a broken client or authentication.
    ok_match: str = ""
    client_match: str = ""
    client_by: List[str] = field(default_factory=list)


# Micrometer: inbound error = 5xx; outbound = everything that is not 2xx/3xx, including "no response"
# (outcome UNKNOWN / status CLIENT_ERROR). Feign's default keys differ from Spring's (languages/java-kotlin.md §5.1).
CONVENTIONS: Dict[str, Dict[str, Signal]] = {
    "otel": {
        "inbound": Signal("http_server_request_duration_seconds", ["http_request_method", "http_route"],
                          'error_type!=""', ["error_type"], 'error_type=""', 'http_response_status_code=~"4.."',
                          ["http_response_status_code"]),
        "http": Signal("http_client_request_duration_seconds", ["http_request_method", "url_template"], 'error_type!=""'),
        "db": Signal("db_client_operation_duration_seconds", ["db_operation_name", "db_collection_name"], 'error_type!=""'),
        "messaging": Signal("messaging_client_operation_duration_seconds",
                            ["messaging_operation_name", "messaging_destination_name"], 'error_type!=""'),
        "consumer": Signal("messaging_process_duration_seconds",
                           ["messaging_consumer_group_name", "messaging_destination_name"], 'error_type!=""'),
    },
    "micrometer": {
        "inbound": Signal("http_server_requests_seconds", ["method", "uri"], 'status=~"5.."', ["status", "exception"],
                          'status!~"5.."', 'status=~"4.."', ["status"]),
        "http": Signal("http_client_requests_seconds", ["method", "uri"], 'outcome!~"SUCCESS|REDIRECTION|INFORMATIONAL"'),
        "feign": Signal("http_client_requests_seconds", ["http_method", "http_url"], 'http_status_code!~"[123].."'),
        "db": Signal("spring_data_repository_invocations_seconds", ["repository", "method"], 'state="ERROR"'),
        # Timer (name, result) or, with observationEnabled, Observation (spring_kafka_*_id/name, error). A missing label
        # is "", so the pair of matchers works for both.
        "messaging": Signal("spring_kafka_template_seconds", ["name", "spring_kafka_template_name", "messaging_destination_name"],
                            'result!="success",error!="none"'),
        "consumer": Signal("spring_kafka_listener_seconds", ["name", "spring_kafka_listener_id", "messaging_source_name"],
                           'result!="success",error!="none"'),
    },
}
# the OTel agent instruments the HTTP client underneath Feign
CONVENTIONS["otel"]["feign"] = CONVENTIONS["otel"]["http"]
# Without traffic the error rate and the latency are 0/0: a dash with no color, never green
NO_VALUE = [{"type": "special", "options": {"match": "null+nan", "result": {"text": "–", "color": "transparent"}}}]
VIZ = ("timeseries", "stat", "gauge", "table")
MAX_PANELS = 20  # DSH-01
INSTANCES = "Threads, connections and files per instance"
RATE_FUNCS = re.compile(r"\b(rate|irate|increase|delta|idelta|deriv)\s*\(")
# _total and _bucket are always cumulative. _count/_sum only when they come from a histogram (unit suffix before):
# db_client_connection_count (semconv UpDownCounter) is an instantaneous value and must not be flagged.
COUNTER_SERIES = re.compile(
    r"\b[a-zA-Z_:][a-zA-Z0-9_:]*(_total|_bucket|_(seconds|milliseconds|bytes|ratio)_(count|sum))\b")
COUNT_SERIES = re.compile(r"\bcount\s*(?:by\s*\([^)]*\)\s*)?\(\s*[a-zA-Z_:][\w:]*\s*\{[^{}]*\}\s*\)")    # how many series, not their value
AVG_LATENCY = re.compile(r"_sum\b[^/]*\)\s*/\s*[^/]*_count\b", re.S)
# DSH-06: the service dashboard only has technical signals. A metric whose name matches none of these prefixes
# (technical semconv, runtime, infra) and does not end in a technical unit is treated as a probable business metric.
TECHNICAL_PREFIXES = (
    "http_", "rpc_", "grpc_", "db_", "messaging_", "kafka_", "rabbitmq_", "redis_", "dns_", "tls_",
    "process_", "system_", "container_", "kube_", "k8s_", "node_", "machine_", "cpu_", "memory_",
    "jvm_", "go_", "python_", "nodejs_", "v8js_", "dotnet_", "aspnetcore_", "kestrel_", "ruby_", "beam_",
    "erlang_", "rust_", "hikaricp_", "tomcat_", "executor_", "thread_", "otelcol_", "otel_", "prometheus_",
    "gen_ai_", "faas_", "scrape_", "spring_",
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
    service: str = ""
    journey: str = ""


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
    required = ["service", "selector", "env_label", "environments"]
    if not cfg.get("consumers"):            # a worker has no HTTP inbound: its inbound is what it consumes
        required.append("inbound")
    for key in required:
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
        kinds = [k for k in CONVENTIONS[convention] if k not in ("inbound", "consumer")]
        if dep.get("kind") not in kinds and not all(dep.get(k) for k in ("metric", "endpoint_labels", "error_match")):
            errors.append(f"{where} ({dep['name']}): 'kind' must be {' | '.join(kinds)} (convention {convention}), or give "
                          "'metric', 'endpoint_labels' and 'error_match' (DSH-08: rate, errors and latency per endpoint)")
    for i, c in enumerate(cfg.get("consumers") or []):
        if not isinstance(c, dict) or not c.get("name"):
            errors.append(f"consumers[{i}]: 'name' is required")
            continue
        lag = c.get("lag")
        if lag is not None and not (isinstance(lag, dict) and lag.get("expr") and lag.get("unit")):
            errors.append(f"consumers[{i}] ({c['name']}): 'lag' needs expr and unit")
        elif lag:
            errors.extend(_validate_scope(dict(lag, title="lag"), f"consumers[{i}]", str(cfg.get("service") or "")))
    if cfg.get("runtime") is not None and cfg["runtime"] not in presets.RUNTIMES:
        errors.append(f"'runtime' must be {' | '.join(presets.RUNTIMES)}; for another runtime use 'saturation'")
    blocks = cfg.get("blocks")
    if blocks is not None and not (isinstance(blocks, list) and all(b in presets.BLOCKS for b in blocks)):
        errors.append(f"'blocks' must be a list with {' | '.join(presets.BLOCKS)}")
    elif not cfg.get("kubernetes") and {"disk", "network"} & set(blocks or []):
        errors.append("'blocks' disk and network need 'kubernetes': they come from the kubelet and cAdvisor")
    k8s = cfg.get("kubernetes")
    if k8s is not None and not isinstance(k8s, bool) and not (
            isinstance(k8s, dict) and all(k in presets.KUBERNETES_DEFAULTS and v for k, v in k8s.items())):
        errors.append(f"'kubernetes' must be true or a mapping with {', '.join(presets.KUBERNETES_DEFAULTS)}")
    for where, entry in [("inbound", inbound)] + [
            (f"{section}[{i}]", x) for section in ("consumers", "dependencies")
            for i, x in enumerate(cfg.get(section) or [])]:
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
    if is_shared(cfg):
        cfg = shared_config(cfg)
    errors = business.validate(cfg) if is_business(cfg) else validate(cfg)
    if is_business(cfg):
        for i, p in enumerate(cfg.get("panels") or []):
            errors.extend(_validate_panel(p, f"panels[{i}]"))
    if errors:
        raise ConfigError("; ".join(errors))
    return cfg


def is_shared(cfg: Any) -> bool:
    return isinstance(cfg, dict) and cfg.get("kind") == "shared"


def is_business(cfg: Any) -> bool:
    return isinstance(cfg, dict) and cfg.get("kind") == "business"


# Health checks and scrapes would dominate the rate of a quiet service
SHARED_INBOUND_MATCH = {"otel": 'http_route!~"/(actuator|health|metrics|ready|live).*"', "micrometer": 'uri!~"/actuator.*"'}


def shared_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Configuration of one service in which the service is the $service variable: the rest of the generator is the same."""
    if not cfg.get("service_label"):
        raise ConfigError("'service_label' is required with kind: shared (e.g. job, application, service_name)")
    for key in ("service", "selector", "slos", "dependencies", "consumers"):
        if cfg.get(key):
            raise ConfigError(f"'{key}' is specific to one service: it does not go in a kind: shared dashboard")
    convention = str(cfg.get("convention") or "otel")
    out = dict(cfg, service="$service", selector=f'{cfg["service_label"]}="$service"', convention=convention)
    out["inbound"] = {"match": SHARED_INBOUND_MATCH.get(convention, ""), **(cfg.get("inbound") or {})}
    out["consumers"] = [{"name": "queues"}]
    http: Dict[str, Any] = {"name": "HTTP", "kind": "http", "critical": True}
    if convention == "otel":
        http["endpoint_labels"] = ["server_address", "http_request_method", "url_template"]
        db_labels = ["db_system_name", "db_operation_name", "db_collection_name"]
    else:
        # Spring's clients and Feign's default keys share the metric with different labels; a missing label is "",
        # so each matcher only rules on its own client (languages/java-kotlin.md §5.1)
        http["endpoint_labels"] = ["client_name", "method", "uri", "clientName", "http_method", "http_url"]
        http["error_match"] = 'outcome!~"SUCCESS|REDIRECTION|INFORMATIONAL",http_status_code!~"[123].."'
        db_labels = ["repository", "method"]
    out["dependencies"] = [http, {"name": "database", "kind": "db", "critical": True, "endpoint_labels": db_labels},
                           {"name": "producers", "kind": "messaging"}]
    return out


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
                service=str(spec.get("service") or ""),
                journey=str((meta.get("annotations") or {}).get("observability/journey") or ""),
            ))
    return slos, warnings


# --------------------------------------------------------------------------- PromQL (without the SDK)


def selector(cfg: Dict[str, Any], extra: str = "") -> str:
    parts = [str(cfg.get("selector") or "").strip(), f'{cfg["env_label"]}="$env"']
    if is_business(cfg):
        return business.selector(cfg, {"match": extra})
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


def signal(cfg: Dict[str, Any], dep: Optional[Dict[str, Any]] = None, kind: str = "") -> Signal:
    """Convention defaults overridden by what the YAML entry gives. dep=None: inbound."""
    entry = cfg["inbound"] if dep is None else dep
    base = CONVENTIONS[cfg.get("convention", "otel")].get(kind or ("inbound" if dep is None else str(dep.get("kind"))))
    base = base or Signal("", [], "")
    if entry.get("route_label") and not entry.get("endpoint_labels"):       # older YAMLs
        base = replace(base, endpoint_labels=[*base.endpoint_labels[:-1], str(entry["route_label"])])
    return Signal(str(entry.get("metric") or base.metric), list(entry.get("endpoint_labels") or base.endpoint_labels),
                  str(entry.get("error_match") or base.error_match), list(entry.get("error_by") or base.error_by),
                  # they only hold for the default error and metric; with another one, a wrong 0% would be worse than nothing
                  str(entry.get("ok_match") or ("" if entry.get("error_match") else base.ok_match)),
                  str(entry.get("client_error_match") or ("" if entry.get("metric") else base.client_match)), base.client_by)


def _and(sel: str, match: str) -> str:
    return f"{sel},{match}" if match else sel


def endpoint_queries(sig: Signal, sel: str) -> Dict[str, str]:
    """RED per endpoint: rate, error rate, p50, p95 and p99. all_*: every endpoint, for the tables; the charts are top 10."""
    by = ", ".join(sig.endpoint_labels)
    total = f"sum by ({by}) (rate({sig.metric}_count{{{sel}}}[$__rate_interval]))"
    failed = f"sum by ({by}) (rate({sig.metric}_count{{{sel},{sig.error_match}}}[$__rate_interval]))"
    buckets = f"sum by (le, {by}) (rate({sig.metric}_bucket{{{_and(sel, sig.ok_match)}}}[$__rate_interval]))"
    every = {
        "requests": total,
        # "or total * 0": an endpoint without errors shows 0%, which is different from having no data
        "errors": f"({failed} or {total} * 0) / {total}",
        "p50": f"histogram_quantile(0.50, {buckets})",
        "p95": f"histogram_quantile(0.95, {buckets})",
        "p99": f"histogram_quantile(0.99, {buckets})",
    }
    if sig.client_match:
        refused = f"sum by ({by}) (rate({sig.metric}_count{{{sel},{sig.client_match}}}[$__rate_interval]))"
        every["refused"] = f"({refused} or {total} * 0) / {total}"
    return {**{k: f"topk(10, {v})" for k, v in every.items()}, **{f"all_{k}": v for k, v in every.items()}}


def one_label(expr: str, labels: List[str], name: str = "endpoint") -> str:
    """Joins the labels of an endpoint ("POST" + "/checkout") into a single one: one column in the table."""
    joined = f'label_join({expr}, "{name}", " ", {", ".join(chr(34) + x + chr(34) for x in labels)})'
    return f"sum by ({name}) ({joined})"


def inbound_selector(cfg: Dict[str, Any]) -> str:
    route = f'{signal(cfg).endpoint_labels[-1]}=~"$route"'
    return selector(cfg, ",".join(x for x in (str(cfg["inbound"].get("match") or ""), route) if x))


def red_queries(cfg: Dict[str, Any]) -> Dict[str, str]:
    sig, sel = signal(cfg), inbound_selector(cfg)
    total = f"sum(rate({sig.metric}_count{{{sel}}}[$__rate_interval]))"
    return {**endpoint_queries(sig, sel), "total": total}


def last_week(expr: str) -> str:
    return expr.replace("[$__rate_interval]", "[$__rate_interval] offset 1w")


# "@ end()": a trend is a range query, and without it each instant would choose its own top
PERIOD = "[$__range] @ end()"


def _per_endpoint(sig: Signal, sel: str, func: str, window: str, keep: Tuple[str, ...] = (), suffix: str = "_count",
                  **names: List[str]) -> str:
    """Rate or increase with the labels of the endpoint joined in 'endpoint', and those of each name in 'names' in it."""
    names = {"endpoint": sig.endpoint_labels, **names}
    labels = [*keep, *(x for found in names.values() for x in found)]
    expr = f"sum by ({', '.join(labels)}) ({func}({sig.metric}{suffix}{{{sel}}}{window}))"
    for name, found in names.items():
        expr = f'label_join({expr}, "{name}", " ", {", ".join(chr(34) + x + chr(34) for x in found)})'
    return f"sum by ({', '.join([*keep, *names])}) ({expr})"


def _keyed(expr: str, labels: List[str], keep: bool = False) -> str:
    """'id', the key that joins the columns of a table with more than one label. keep: the labels are columns too."""
    joined = f'label_join({expr}, "id", " ", {", ".join(chr(34) + x + chr(34) for x in labels)})'
    return joined if keep else f"sum by (id) ({joined})"


def breakdown_queries(sig: Signal, sel: str, match: str, name: str, labels: List[str]) -> Dict[str, str]:
    """Requests that match (failures, or 4xx) per endpoint and per 'labels', which become the column 'name'."""
    names, sel = ({name: labels} if labels else {}), _and(sel, match)
    keys = ["endpoint", *names]
    top = f"topk(10, {_per_endpoint(sig, sel, 'increase', PERIOD, **names)} > 0)"
    buckets = _per_endpoint(sig, sel, "rate", PERIOD, ("le",), "_bucket", **names)
    return {"count": _keyed(top, keys, keep=True),
            "share": _keyed(f"({top} / on() group_left() sum(increase({sig.metric}_count{{{sel}}}{PERIOD})))", keys),
            "trend": _keyed(f"({_per_endpoint(sig, sel, 'rate', '[$__rate_interval]', **names)} and {top})", keys),
            "p99": _keyed(f"(histogram_quantile(0.99, {buckets}) and {top})", keys)}


def dependency_queries(cfg: Dict[str, Any], dep: Dict[str, Any]) -> Dict[str, str]:
    return endpoint_queries(signal(cfg, dep), selector(cfg, str(dep.get("match") or "")))


def consumer_queries(cfg: Dict[str, Any], consumer: Dict[str, Any]) -> Dict[str, str]:
    return endpoint_queries(signal(cfg, consumer, "consumer"), selector(cfg, str(consumer.get("match") or "")))


def lag_panel(cfg: Dict[str, Any], consumer: Dict[str, Any]) -> Dict[str, Any]:
    return presets.lag_panel(cfg.get("convention", "otel"), "{{selector}}", consumer.get("lag") or {},
                             f"{consumer['name']} — ")


def saturation_panels(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    return presets.saturation_panels(cfg, "{{selector}}")


def instance_columns(cfg: Dict[str, Any]) -> List[Tuple[str, str, str, Any]]:
    return presets.instance_columns(cfg, selector(cfg))


def headline_queries(cfg: Dict[str, Any], base: str, by: str = "", window: str = "$__rate_interval") -> Dict[str, str]:
    """One number per service (or for the service). Rate and p99: HTTP inbound or, for a worker without HTTP, what it
    consumes. Errors: the worst of the two, otherwise a queue that only fails is hidden behind a healthy HTTP."""
    group = f" by ({by})" if by else ""
    le = f" by (le, {by})" if by else " by (le)"
    out: Dict[str, List[str]] = {"rate": [], "errors": [], "p99": [], "refused": []}
    sources = [(signal(cfg), str(cfg["inbound"].get("match") or ""))] if cfg.get("inbound") is not None else []
    # all the queues of the service, not only the first one
    sources += [(signal(cfg, c, "consumer"), "") for c in (cfg.get("consumers") or [])[:1]]
    for sig, match in sources:
        sel = ",".join(x for x in (base, match) if x)
        total = f"sum{group} (rate({sig.metric}_count{{{sel}}}[{window}]))"
        failed = f"sum{group} (rate({sig.metric}_count{{{sel},{sig.error_match}}}[{window}]))"
        out["rate"].append(total)
        out["errors"].append(f"(({failed} or {total} * 0) / {total})")
        out["p99"].append(f"histogram_quantile(0.99, sum{le} (rate({sig.metric}_bucket{{{_and(sel, sig.ok_match)}}}[{window}])))")
        if sig.client_match:
            refused = f"sum{group} (rate({sig.metric}_count{{{sel},{sig.client_match}}}[{window}]))"
            out["refused"].append(f"(({refused} or {total} * 0) / {total})")
    if len(out["errors"]) > 1:
        either = " or ".join(f'label_replace({e}, "from", "{i}", "", "")' for i, e in enumerate(out["errors"]))
        out["errors"] = [f"max{group} ({either})"]
    return {k: " or ".join(v) for k, v in out.items() if v}


FAILING_ENDPOINTS = 20


def failing_endpoint_queries(cfg: Dict[str, Any], base: str, by: str) -> Dict[str, str]:
    """The endpoints and queues that failed most in the selected period, in every service. Ordered by the number of
    failures and not by the rate: one failed call in an endpoint nobody uses is 100%. 'id' is the key that joins the
    columns, because two services can have the same endpoint."""
    sources = [(signal(cfg), str(cfg["inbound"].get("match") or ""))] if cfg.get("inbound") is not None else []
    sources += [(signal(cfg, c, "consumer"), "") for c in (cfg.get("consumers") or [])[:1]]

    def per_endpoint(func: str, window: str, failed: bool = False) -> str:
        return "(" + " or ".join(_per_endpoint(sig, _and(_and(base, match), sig.error_match if failed else ""), func, window, (by,))
                                 for sig, match in sources) + ")"
    keys = [by, "endpoint"]
    total = per_endpoint("increase", PERIOD)
    failed = f"topk({FAILING_ENDPOINTS}, {per_endpoint('increase', PERIOD, True)} > 0)"
    now, failed_now = (per_endpoint("rate", "[$__rate_interval]", x) for x in (False, True))
    return {"failures": _keyed(failed, keys, keep=True),
            "errors": _keyed(f"({failed} / {total})", keys),
            "trend": _keyed(f"(({failed_now} or {now} * 0) / {now} and {failed})", keys),
            "requests": _keyed(f"({total} and {failed})", keys)}


QUESTION = re.compile(r"[^.?]*\?")


def asks(description: Any) -> bool:
    """DSH-09: the description of a panel starts with the question it answers."""
    return bool(QUESTION.match(str(description or "")))


def question_warnings(cfg: Dict[str, Any]) -> List[str]:
    """DSH-09 in what the YAML describes; the ready-made panels are checked by the tests."""
    found = [(p.get("title"), p.get("description")) for x in ("saturation", "panels") for p in cfg.get(x) or []]
    found += [(f"{c['name']}: lag", c["lag"]["description"]) for c in cfg.get("consumers") or [] if (c.get("lag") or {}).get("description")]
    return [f"DSH-09: panel '{title}': start the description with the question it answers, and say how to read the answer"
            for title, description in found if not asks(description)]


def lint_expr(expr: str) -> List[str]:
    """Problems the dashboard must not have: DSH-04 (counter without a rate) and MET-03 (average latency)."""
    problems = []
    if COUNTER_SERIES.search(COUNT_SERIES.sub("", expr)) and not RATE_FUNCS.search(expr):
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
    if is_business(cfg):
        return technical_warnings(cfg)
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


def technical_warnings(cfg: Dict[str, Any]) -> List[str]:
    """DSH-06, the other way around: a technical metric in the business dashboard."""
    used = [(name, metric) for name, metric, _ in business.series(cfg)]
    used += [(p.get("title"), m) for p in cfg.get("panels") or [] for e in panel_exprs(p)
             for m in METRIC_REF.findall(e.replace("{{selector}}", ""))]
    return [f"DSH-06: '{name}' uses {metric}, a technical metric. Count the business fact in the code (metrics.md §8), or "
            "leave it in the service dashboard" for metric, name in {m: n for n, m in reversed(used)}.items() if metric.startswith(TECHNICAL_PREFIXES)]


def missing_business(cfg: Dict[str, Any], exposition: str) -> List[str]:
    families, out = lint_metrics.parse_exposition(exposition), []
    for name, metric, labels in business.series(cfg):
        family = families.get(metric) or families.get(re.sub(r"_count$", "", metric))
        if family is None:
            out.append(f"{name}: {metric} is not exported (no event yet, or not instrumented: metrics.md §8)")
            continue
        absent = [x for x in labels if not any(x in one for one in family.series)]
        if absent:
            out.append(f"{name}: {metric} has no label {', '.join(absent)}; it has {', '.join(sorted(family.series[0])) or 'none'}")
    if cfg.get("value") and f"{cfg['value']['metric']}_bucket" not in exposition:
        out.append(f"{cfg['value']['name']}: {cfg['value']['metric']} has no buckets: without a histogram there is no median (MET-10)")
    return out


def missing_series(cfg: Dict[str, Any], exposition: str) -> List[str]:
    """What the dashboard queries and the application does not export (a panel that would be born empty)."""
    if is_business(cfg):
        return missing_business(cfg, exposition)
    families = lint_metrics.parse_exposition(exposition)
    out = []
    entries: List[Tuple[str, Any, str]] = [("inbound", None, "")] if cfg.get("inbound") is not None else []
    entries += [(c["name"], c, "consumer") for c in cfg.get("consumers") or []]
    entries += [(d["name"], d, "") for d in cfg.get("dependencies") or []]
    for name, dep, kind in entries:
        sig = signal(cfg, dep, kind)
        family = families.get(sig.metric)
        if family is None:
            out.append(f"{name}: {sig.metric} is not exported (no call yet, or not instrumented: DSH-08)")
            continue
        matchers = lint_rules.MATCHER.findall(str((dep or {}).get("match") or ""))
        series = [x for x in family.series if all(op != "=" or x.get(k) == v for k, op, v in matchers)]
        if not series:
            out.append(f"{name}: no series of {sig.metric} with {dep['match']}")
            continue
        labels = [*sig.endpoint_labels, *(k for k, _, _ in lint_rules.MATCHER.findall(f"{sig.error_match},{sig.client_match}"))]
        absent = [x for x in dict.fromkeys(labels) if not any(x in one for one in series)]
        if absent:
            out.append(f"{name}: {sig.metric} has no label {', '.join(absent)}; it has {', '.join(sorted(series[0]))}")
        if f"{sig.metric}_bucket" not in exposition:
            out.append(f"{name}: {sig.metric} has no buckets: without a histogram there is no p95/p99 (MET-10)")
    # pods are left out: cAdvisor and kube-state-metrics are not in the application's /metrics
    ready = [lag_panel(cfg, c) for c in cfg.get("consumers") or []] + saturation_panels(dict(cfg, kubernetes=None))
    for title, columns in [(INSTANCES, presets.instance_columns(cfg, "{{selector}}"))] + [
            (b["title"], b["columns"]) for b in presets.block_panels(cfg, "{{selector}}")]:
        # the same metric is in the value and in its trend
        ready.append({"title": title, "queries": [{"expr": e} for e in dict.fromkeys(c[1] for c in columns)]})
    for panels in (ready, cfg.get("saturation") or [], cfg.get("panels") or []):
        for p in panels:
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
        from grafana_foundation_sdk.builders import (dashboard, gauge, prometheus, stat,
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


class _Kit:
    """Panel factory: every panel comes out with unit, description, data source and unique id."""

    def __init__(self, cfg: Dict[str, Any]):
        self.sdk = _import_sdk()
        self.warnings: List[str] = []
        self.panel_count = 0
        self._ids = iter(range(1, 1000))
        # shared dashboards are imported in Grafanas we do not know: the data source is a variable, unless given
        self.ds_variable = is_shared(cfg) and not cfg.get("datasource")
        ds = cfg.get("datasource") or {"type": "prometheus", "uid": "${datasource}" if self.ds_variable else "prometheus"}
        self.ds = self.sdk["common"].DataSourceRef(type_val=ds.get("type", "prometheus"), uid=ds["uid"])

    def q(self, expr: str, legend: str = "", ref: str = "A", exemplar: bool = False):
        for problem in lint_expr(expr):
            self.warnings.append(f"query {expr[:60]}…: {problem}")
        b = self.sdk["prometheus"].Dataquery().expr(expr).ref_id(ref)
        if legend:
            b = b.legend_format(legend)
        if exemplar:
            b = b.exemplar(True)
        return b

    def table_q(self, expr: str, legend: str = "", ref: str = "A"):
        return self.q(expr, legend, ref).instant().format(self.sdk["pm"].PromQueryFormat.TABLE)

    def thresholds(self, steps: List[Tuple[Optional[float], str]]):
        D, dm = self.sdk["dashboard"], self.sdk["dm"]
        return D.ThresholdsConfig().mode(dm.ThresholdsMode.ABSOLUTE).steps(
            [dm.Threshold(value=v, color=c) for v, c in steps])

    def finish(self, panel, title: str, desc: str, unit: str, w: int, h: int = 8, no_data: str = ""):
        self.panel_count += 1
        if no_data:
            panel = panel.no_value(no_data)
        return panel.id(next(self._ids)).title(title).description(desc).unit(unit) \
            .datasource(self.ds).span(w).height(h)

    def ts(self, title, desc, unit, queries, w=12, steps=None, line=False, h=9, no_data="", styles=None, stack=False):
        """styles: {series name: {property: value}}, e.g. the dashed reference line of last week."""
        cb, common, dm = self.sdk["cb"], self.sdk["common"], self.sdk["dm"]
        p = self.sdk["timeseries"].Panel().legend(
            cb.VizLegendOptions().show_legend(True).display_mode(common.LegendDisplayMode.TABLE)
            .placement(common.LegendPlacement.BOTTOM).calcs(["lastNotNull", "max"])).tooltip(
            cb.VizTooltipOptions().mode(common.TooltipDisplayMode.MULTI).sort(common.SortOrder.DESCENDING))
        p = p.line_width(2).show_points(common.VisibilityMode.NEVER).axis_grid_show(True)
        p = p.fill_opacity(35 if stack else 8).gradient_mode(common.GraphGradientMode.OPACITY)
        if stack:
            p = p.stacking(cb.StackingConfig().mode(common.StackingMode.NORMAL))
        for name, props in (styles or {}).items():
            p = p.override_by_name(name, [dm.DynamicConfigValue(id_val=k, value=v) for k, v in props.items()])
        for b in queries:
            p = p.with_target(b)
        p = p.axis_soft_min(0)          # an axis that starts at the minimum turns noise into an incident
        if unit == "percentunit":       # a flat 0% would otherwise get an axis up to 10000%
            p = p.axis_soft_max(0.01)
        if steps:
            p = p.thresholds(self.thresholds(steps))
            if line:
                p = p.thresholds_style(cb.GraphThresholdsStyleConfig().mode(common.GraphThresholdsStyleMode.LINE))
        return self.finish(p, title, desc, unit, w, h, no_data)

    def single(self, kind, title, desc, unit, queries, w, steps, h=6, no_data="", **extra):
        p = self.sdk[kind].Panel().reduce_options(
            self.sdk["cb"].ReduceDataOptions().calcs(["lastNotNull"]).values(False))
        for b in queries:
            p = p.with_target(b)
        if steps:
            p = p.thresholds(self.thresholds(steps))
        for k, v in extra.items():
            p = getattr(p, k)(v)
        return self.finish(p, title, desc, unit, w, h, no_data)

    def strip(self, title, desc, items, h=4, no_data="", instant=False, extra=None):
        """One panel with the numbers that are read together. items: (name, query, unit, thresholds or None).
        instant: one value for the whole period, without a trend. extra: {name: {property: value}}."""
        common, dm, cb = self.sdk["common"], self.sdk["dm"], self.sdk["cb"]
        p = self.sdk["stat"].Panel().reduce_options(cb.ReduceDataOptions().calcs(["lastNotNull"]).values(False)) \
            .color_mode(common.BigValueColorMode.BACKGROUND).graph_mode(
                common.BigValueGraphMode.NONE if instant else common.BigValueGraphMode.AREA) \
            .justify_mode(common.BigValueJustifyMode.CENTER).text_mode(common.BigValueTextMode.VALUE_AND_NAME) \
            .orientation(common.VizOrientation.VERTICAL)
        for i, (name, expr, unit, steps) in enumerate(items):
            target = self.q(expr, name, chr(65 + i))
            p = p.with_target(target.instant() if instant else target)
            p = p.override_by_name(name, [dm.DynamicConfigValue(id_val=k, value=v)
                                          for k, v in {"unit": unit, **self.whole(unit), **self.colors(steps), **(extra or {}).get(name, {})}.items()])
        return self.finish(p, title, desc, "short", 24, h, no_data)

    @staticmethod
    def whole(unit: str) -> Dict[str, int]:
        """Counts have no decimals: increase() extrapolates and would show 2.02 restarts."""
        return {"decimals": 0} if unit in ("short", "locale") else {}

    @staticmethod
    def colors(steps) -> Dict[str, Any]:
        """Thresholds, or a neutral blue: color only where it means good or bad."""
        if not steps:
            return {"mappings": NO_VALUE, "color": {"mode": "fixed", "fixedColor": "semi-dark-blue"}}
        return {"mappings": NO_VALUE, "color": {"mode": "thresholds"},
                "thresholds": {"mode": "absolute", "steps": [{"value": v, "color": c} for v, c in steps]}}

    def grid(self, title, desc, key: str, columns, w=24, h=8, no_data="", sort="", key_props=None, instant=(),
             gauges=(), desc_sort=True, labels=None, from_zero=()):
        """One table row per endpoint, pod, SLO or service. columns: (name, query, unit, thresholds or None).
        Each cell has the value and its trend; those in 'instant' have only the value, in the color of the threshold
        (Grafana draws a sparkline in gray when the color comes from thresholds). 'gauges': proportions drawn as a bar.
        'labels': {label of the first query: column name}, shown in place of the key, which then only joins the columns.
        'from_zero': trends drawn from zero; with the automatic scale a constant 100% is drawn at the bottom, like a zero."""
        dm, cb = self.sdk["dm"], self.sdk["cb"]
        p, trends, renames = self.sdk["table"].Panel(), {}, {}
        for i, (name, expr, unit, steps) in enumerate(columns):
            ref = chr(65 + i)
            if name in instant:
                p = p.with_target(self.table_q(expr, ref=ref))
                renames[f"Value #{ref}"] = name
                cell = {"type": "color-background", "mode": "basic"} if steps else {"type": "auto"}
                if name in gauges:
                    cell = {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}
            else:
                p = p.with_target(self.q(expr, ref=ref))
                trends[ref] = {"stat": "lastNotNull"}
                renames[f"Trend #{ref}"] = name
                cell = {"type": "sparkline", "drawStyle": "line", "lineInterpolation": "smooth", "lineWidth": 1,
                        "fillOpacity": 18, "gradientMode": "opacity", "showPoints": "never", "hideValue": name.endswith(" trend")}
            p = p.override_by_name(name, [dm.DynamicConfigValue(id_val=k, value=v) for k, v in {
                "unit": unit, **({"custom.minWidth": 220, "min": 0, "max": 1} if name in gauges else
                                 {"custom.width": max(100, 8 * len(name) + 32)} if name in instant else {"custom.minWidth": 110}), "custom.cellOptions": cell,
                **({"min": 0} if name in from_zero else {}), **self.whole(unit), **self.colors(steps)}.items()])
        if len(instant) == 1:           # Grafana only numbers the value when there is more than one table query
            renames = {k2: v for k, v in renames.items() for k2 in ([k, "Value"] if k.startswith("Value") else [k])}
        order = [*(labels or [key]), *renames]
        steps_ = []
        if instant and trends:
            # Grafana takes an instant result with one row (or none) for a time series; without its Time it does not
            refs = "|".join(chr(65 + i) for i, c in enumerate(columns) if c[0] in instant)
            steps_.append(("filterFieldsByName", {"exclude": {"names": ["Time"]}},
                           dm.MatcherConfig(id_val="byRefId", options=f"/^(?:{refs})$/")))
        if trends:
            steps_.append(("timeSeriesTable", trends, None))
        # joined by the row's key, not "merge": with merge, one metric that does not exist breaks the whole table
        steps_ += [("joinByField", {"byField": key, "mode": "outer"}, None),
                   ("organize", {"excludeByName": {**{f"Time{n}": True for n in ("", *(f" {i + 1}" for i in range(len(columns))))},
                                                   **({key: True} if labels else {})},
                                 "indexByName": {x: i for i, x in enumerate(order)},
                                 "renameByName": {**(labels or {key: key.capitalize()}), **renames}}, None)]
        for id_val, options, only in steps_:
            p = p.with_transformation(dm.DataTransformerConfig(id_val=id_val, options=options, filter_val=only))
        p = p.override_by_name(next(iter(labels.values())) if labels else key.capitalize(), [dm.DynamicConfigValue(id_val=k, value=v) for k, v in {
            "custom.minWidth": 190, **(key_props or {})}.items()])
        if sort:
            p = p.sort_by([cb.TableSortByFieldState().display_name(sort).desc(desc_sort)])
        return self.finish(p, title, desc, "short", w, h, no_data)

    def red_grid(self, title, desc, queries: Dict[str, str], sig: Signal, limit=None, key="endpoint", median=False, **extra):
        """Rate, errors and latency per endpoint in a single table (DSH-08). A narrow one leaves the trends out."""
        slow = [(None, "green"), (float(limit), "red")] if limit is not None else None
        columns = [("Rate", "requests", "reqps", None), ("Error rate", "errors", "percentunit", _error_steps()),
                   ("p95", "p95", "s", None), ("p99", "p99", "s", slow)]
        if "all_refused" in queries:
            columns.insert(2, ("4xx", "refused", "percentunit", None))
        if median:                      # only p99 high = a few slow requests; p50 too = all of them
            columns.insert(-2, ("p50", "p50", "s", None))
        if extra.get("w", 24) >= 16:
            columns[2:2] = [("Error trend", "errors", "percentunit", None)]
            columns.append(("p99 trend", "p99", "s", None))
        return self.grid(title, desc, key, [
            (name, one_label(queries[f"all_{q}"], sig.endpoint_labels, key), unit, steps) for name, q, unit, steps in columns],
            sort="Error rate", instant=[c[0] for c in columns if c[0] in ("Error rate", "4xx", "p50", "p95", "p99")],
            from_zero=("Error trend",), **extra)

    def breakdown(self, title, desc, sig: Signal, sel: str, match: str, column: str, labels: List[str], count: str, h: int,
                  no_data: str, failures: bool):
        """Which requests, in which endpoint: one row per endpoint and cause (failures) or status (4xx)."""
        x = breakdown_queries(sig, sel, match, column.lower(), labels)
        columns = [(count, x["count"], "short", None), ("Trend", x["trend"], "reqps", None)]
        if failures:
            columns = [columns[0], ("Share", x["share"], "percentunit", None), columns[1], ("p99", x["p99"], "s", None)]
        return self.grid(title, desc, "id", columns, h=h, sort=count, no_data=no_data, from_zero=("Trend",),
                         instant=[c[0] for c in columns if c[0] != "Trend"],
                         labels={"endpoint": "Endpoint", **({column.lower(): column} if labels else {})})

    def traffic(self, title, desc, expr: str, no_data=""):
        return self.ts(title, desc, "reqps", [self.q(expr, "now"), self.q(last_week(expr), "last week", "B")], w=8, no_data=no_data,
                       styles={"last week": {"custom.lineStyle": {"fill": "dash", "dash": [6, 6]}, "custom.fillOpacity": 0,
                                             "custom.lineWidth": 1, "color": {"mode": "fixed", "fixedColor": "gray"}},
                               "now": {"color": {"mode": "fixed", "fixedColor": "blue"}}})

    def free(self, p: Dict[str, Any], cfg: Dict[str, Any]):
        """Panel in the format of 'saturation' (YAML or dashboard_presets.py)."""
        queries = p.get("queries") or [{"expr": p["expr"], "legend": p.get("legend", "")}]
        targets = [self.q(expand(x["expr"], cfg), str(x.get("legend") or ""), chr(65 + i)) for i, x in enumerate(queries)]
        steps = None
        if p.get("thresholds"):
            steps = [(None, "green")] + [(float(t["value"]), str(t["color"])) for t in p["thresholds"]]
        viz, w, no_data = p.get("viz", "timeseries"), int(p.get("width", 12)), str(p.get("no_data") or "")
        h = int(p.get("height", 9))
        if viz == "timeseries":
            return self.ts(p["title"], p["description"], p["unit"], targets, w=w, steps=steps, line=bool(steps),
                           no_data=no_data, h=h)
        if viz in ("stat", "gauge"):
            return self.single(viz, p["title"], p["description"], p["unit"], targets[:1], w, steps, no_data=no_data)
        tb = self.sdk["table"].Panel()
        for t in targets:
            tb = tb.with_target(t.instant().format(self.sdk["pm"].PromQueryFormat.TABLE))
        return self.finish(tb, p["title"], p["description"], p["unit"], w, no_data=no_data)

    def row(self, title):
        return self.sdk["dashboard"].Row(title).id(next(self._ids))

    def with_variables(self, d, cfg: Dict[str, Any]):
        """$datasource (shared) and $env, common to every dashboard."""
        D, dm = self.sdk["dashboard"], self.sdk["dm"]
        if self.ds_variable:
            d = d.with_variable(D.DatasourceVariable("datasource").label("Data source").type("prometheus")
                                .current(dm.VariableOption(text="default", value="default")))
        env = str(cfg["environments"][0])
        return d.with_variable(D.CustomVariable("env").label("Environment")
                               .values(",".join(str(e) for e in cfg["environments"]))
                               .current(dm.VariableOption(text=env, value=env)))


def build(cfg: Dict[str, Any], slos: List[Slo]) -> Result:
    kit = _Kit(cfg)
    sdk, q, ts, row = kit.sdk, kit.q, kit.ts, kit.row
    D, dm, common, ds, warnings = sdk["dashboard"], sdk["dm"], sdk["common"], kit.ds, kit.warnings
    warnings += question_warnings(cfg)
    service, shared = cfg["service"], is_shared(cfg)
    convention = cfg.get("convention", "otel")

    def no_data(kind: str) -> str:
        return presets.NO_DATA.get((convention, kind), "") if shared else ""

    question = cfg.get("question") or "Is the service healthy? If not, where?"
    desc_parts = [f"Question: {question}", f"Audience: {cfg.get('audience') or 'on-call'}"]
    if cfg.get("owner"):
        desc_parts.append(f"Owner: {cfg['owner']}")
    desc_parts.append("Generated by scripts/gen_dashboard.py — edit the YAML, not the UI.")

    title, uid, tag = (f"Microservice — standard ({convention})", shared_uids(cfg)[0], "microservice") if shared else (
        f"{service} — overview", f"{service}-overview", service)
    d = (D.Dashboard(cfg.get("title") or title)
         .uid(cfg.get("uid") or uid)
         .description(" · ".join(desc_parts))
         .tags([tag, "service-overview", "managed-by-code"])
         .timezone("browser").time("now-6h", "now").refresh("1m")
         .tooltip(dm.DashboardCursorSync.CROSSHAIR)
         .annotation(D.AnnotationQuery().name("Deploys")
                     .datasource(common.DataSourceRef(type_val="grafana", uid="-- Grafana --"))
                     .enable(True).icon_color("blue")
                     .target(_TagsQuery(["deploy", service]))))
    d = kit.with_variables(d, cfg)
    inbound = signal(cfg) if cfg.get("inbound") is not None else None
    main = inbound or signal(cfg, cfg["consumers"][0], "consumer")
    if shared:
        # any of the two metrics: a worker has no HTTP inbound and must be in the list too
        names = "|".join(f"{s.metric}_count" for s in (main, signal(cfg, cfg["consumers"][0], "consumer")))
        d = d.with_variable(
            D.QueryVariable("service").label("Service").datasource(ds)
            .query(f'label_values({{__name__=~"{names}",{cfg["env_label"]}="$env"}}, {cfg["service_label"]})')
            .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED).sort(dm.VariableSort.ALPHABETICAL_ASC)
            .include_all(False).multi(False))
    if cfg.get("version_label"):
        m = main.metric
        base = f'{cfg["selector"]},{cfg["env_label"]}="$env"'
        d = d.with_variable(
            D.QueryVariable("version").label("Version").datasource(ds)
            .query(f'label_values({m}_count{{{base}}}, {cfg["version_label"]})')
            .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED)
            .include_all(True).all_value(".*").multi(True)
            .current(dm.VariableOption(text="All", value="$__all")))
    if inbound:
        route = inbound.endpoint_labels[-1]
        d = d.with_variable(
            D.QueryVariable("route").label("Endpoint").datasource(ds)
            .query(f'label_values({inbound.metric}_count{{{cfg["selector"]},{cfg["env_label"]}="$env"}}, {route})')
            .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED)
            .include_all(True).all_value(".*").multi(True)
            .current(dm.VariableOption(text="All", value="$__all")))
    if shared:
        d = d.link(_dashboard_link(D, dm, "All services", f"/d/{shared_uids(cfg)[1]}"))
        d = d.link(_dashboard_link(D, dm, "Service detail (SLOs, critical dependencies)", "/d/${service}-overview"))
    for link in cfg.get("links") or []:
        d = d.link(D.DashboardLink(str(link["title"])).type(dm.DashboardLinkType.LINK)
                   .url(str(link["url"])).target_blank(True).keep_time(True))

    # Row 1 — is it healthy? One strip, and for a service with SLOs, one table
    d = d.with_row(row("Health"))
    d = d.with_panel(_health_strip(kit, cfg))
    if cfg.get("version_label"):
        d = d.with_panel(_versions(kit, cfg))
    if slos:
        d = _slo_panels(d, kit, slos)
    elif cfg.get("slos"):
        warnings.append("no usable SLO found — SLO row omitted")
    elif not shared:
        warnings.append("no SLOs: the SLO row (mandatory in the default dashboard) was left out")

    # Row 2 — inbound: the service as a whole, then per endpoint
    if inbound:
        rq = red_queries(cfg)
        limit = cfg["inbound"].get("latency_threshold")
        lat_steps = [(None, "green"), (float(limit), "red")] if limit is not None else None
        missing = no_data("inbound")
        d = d.with_row(row("Inbound (RED per endpoint)"))
        d = d.with_panel(kit.traffic(
            "Traffic, now and last week", "Is this a normal amount of traffic? A drop against last week on every endpoint = "
            "problem before the service (LB, DNS, client).", rq["total"], missing))
        name = " ".join(f"{{{{{x}}}}}" for x in inbound.endpoint_labels)
        d = d.with_panel(ts("Error rate per endpoint", "When did the errors start, and where? Right after a deploy (blue "
                            "annotation) = roll back. The cause is in the table of failures.", "percentunit",
                            [q(rq["errors"], name)], w=8, no_data=missing))
        d = d.with_panel(ts("Latency p99 per endpoint", "When did it get slow, and where? Above the line = latency SLO at risk. "
                            "Click an exemplar to open the trace.", "s",
                            [q(rq["p99"], name, exemplar=True)], w=8, steps=lat_steps, line=True, no_data=missing))
        d = d.with_panel(kit.red_grid(
            "Endpoints", "Which endpoint is unhealthy? Worst error rate first. One alone = localized regression; all of them = "
            "dependency or resource. Only p99 high = a few slow requests (lock, GC, one dependency); p50 too = all of them.",
            rq, inbound, limit, median=True, no_data=missing))
        d = d.with_panel(kit.breakdown(
            "Failure causes", "Why are requests failing? Most failures in the period first. One cause in several endpoints = a "
            "dependency or a resource; a new one after a deploy = regression. Here p99 is of the failures: near a round number "
            "= a timeout, a few ms = refused at once. Trend at zero = it already stopped.", inbound, inbound_selector(cfg),
            inbound.error_match, "Cause", inbound.error_by, "Failures", 8, "No HTTP request failed in this period. Messages: see the Consumers row", True))
        if inbound.client_match and inbound.client_by:
            d = d.with_panel(kit.breakdown(
                "Refused requests (4xx)", "Who is being refused, and where? Not a failure of the service, but a jump in 401/403 = "
                "broken authentication; in 400/404 = a client or a contract that changed.", inbound, inbound_selector(cfg),
                inbound.client_match, "Status", inbound.client_by, "Requests", 6, "No HTTP request was refused in this period", False))

    # Rows 3 to 5 — consumers, outbound clients and saturation. RED per endpoint is mandatory (DSH-08), so what does
    # not fit in the panel budget starts collapsed instead of being left out.
    reserved = sum(len(cfg.get(x) or []) for x in ("saturation", "panels"))

    def add_row(d, title: str, panels: List[Any], before: int):
        r = row(title)
        if before + len(panels) + reserved <= MAX_PANELS:
            d = d.with_row(r)
            for p in panels:
                d = d.with_panel(p)
            return d
        for p in panels:
            r = r.with_panel(p)
        kit.panel_count = before
        return d.with_row(r.collapsed(True))

    def critical_first(section: str) -> List[Dict[str, Any]]:
        return sorted(cfg.get(section) or [], key=lambda x: not x.get("critical"))

    def named(x: Dict[str, Any]) -> str:
        return f"{x['name']}{' (critical)' if x.get('critical') and not shared else ''}"

    before, panels = kit.panel_count, []
    for c in critical_first("consumers"):
        panels.append(kit.red_grid(
            named(c), "Are messages being processed? Rate at zero with lag = stuck consumer; zero without lag = nobody is publishing. Errors together with "
            "an outbound row = that dependency.", consumer_queries(cfg, c), signal(cfg, c, "consumer"), key="destination", w=16, h=7,
            no_data=no_data("consumer")))
        panels.append(kit.free(dict(lag_panel(cfg, c), width=8, height=7), cfg))
    if panels:
        d = add_row(d, "Consumers", panels, before)
    before, panels = kit.panel_count, []
    deps = critical_first("dependencies")
    for dep in deps:
        half = dep.get("kind") in ("db", "messaging") if shared else len(deps) > 1 and not dep.get("critical")
        panels.append(kit.red_grid(
            named(dep), "Is a dependency the cause? Errors or latency here together with inbound = probable cause. Rate falling with stable inbound = "
            "open circuit breaker or cache; rising = retries.", dependency_queries(cfg, dep), signal(cfg, dep),
            w=12 if half else 24, h=6, no_data=no_data(str(dep.get("kind")))))
    if panels:
        d = add_row(d, "Outbound (RED per dependency)", panels, before)
    else:
        warnings.append("no dependencies: fill in 'dependencies' from coverage.md")
    before = kit.panel_count
    panels = [kit.free(p, cfg) for p in saturation_panels(cfg)]
    if instance_columns(cfg):
        columns = instance_columns(cfg)
        panels.append(kit.grid(
            INSTANCES, "Are requests waiting for a thread or a connection? Threads or connections at the maximum with a low CPU = waiting for something slow: see the outbound row. "
            "Timeouts (in the period) = requests that gave up waiting for a connection. A missing column = metric turned "
            "off (Tomcat threads: languages/java-kotlin.md).", "instance", columns, h=6, sort="Connections",
            instant=[c[0] for c in columns if not c[0].endswith(" trend")],
            no_data="No thread or pool metric: turn on the runtime metrics, HikariCP and Tomcat"))
    if cfg.get("kubernetes"):
        panels.append(kit.grid(
            "Pods", "Is it one pod or all of them? One pod bad = that instance (node, hot partition); all of them = load or a leak. A restart outside a "
            "deploy deserves a look.", "pod", presets.pod_columns(cfg), h=6, sort="Memory of the limit",
            instant=[c[0] for c in presets.pod_columns(cfg)],
            no_data="No cAdvisor or kube-state-metrics for this service: check 'kubernetes' in the YAML"))
    if panels:
        d = add_row(d, "Saturation", panels, before)
    before = kit.panel_count
    blocks = presets.block_panels(cfg, selector(cfg))
    panels = [kit.grid(b["title"], b["description"], b["key"], b["columns"], w=24, h=6, sort=b["sort"], no_data=b["no_data"],
                       instant=[c[0] for c in b["columns"] if c[0] not in b.get("trends", ())],
                       key_props={"displayName": b["label"]}) for b in blocks]
    if panels:
        d = add_row(d, " · ".join(b["title"] for b in blocks), panels, before)

    # Rows 6 and 7 — what the ready-made blocks do not cover
    for section, title in (("saturation", "Other resources"), ("panels", "Specific")):
        items = cfg.get(section) or []
        if items:
            d = d.with_row(row(title))
        for p in items:
            d = d.with_panel(kit.free(p, cfg))

    if kit.panel_count > MAX_PANELS:
        warnings.append(f"DSH-01: {kit.panel_count} panels (maximum ~{MAX_PANELS}); move "
                        f"specific panels to component dashboards with a link")
    sdk_warning = _sdk_version_warning()
    if sdk_warning:
        warnings.append(sdk_warning)

    out = json.loads(json.dumps(d.build(), cls=sdk["JSONEncoder"]))
    _strip_placement(out)
    return Result(out, warnings)


def shared_uids(cfg: Dict[str, Any]) -> Tuple[str, str]:
    """(one service, all services). The convention is in the UID: both can live in the same Grafana."""
    convention = cfg.get("convention", "otel")
    return (str(cfg.get("uid") or f"microservice-{convention}"),
            str(cfg.get("overview_uid") or f"microservices-overview-{convention}"))


def _dashboard_link(D, dm, title: str, url: str):
    return D.DashboardLink(title).type(dm.DashboardLinkType.LINK).url(url).keep_time(True).include_vars(True)


def _error_steps() -> List[Tuple[Optional[float], str]]:
    return [(None, "green"), (0.01, "orange"), (0.05, "red")]


def _slow_steps(cfg: Dict[str, Any]):
    limit = (cfg.get("inbound") or {}).get("latency_threshold")
    return [(None, "green"), (float(limit), "red")] if limit is not None else None


def _health_strip(kit: _Kit, cfg: Dict[str, Any]):
    base = selector(cfg)
    h = headline_queries(cfg, base)
    sources = ([signal(cfg)] if cfg.get("inbound") is not None else []) + [
        signal(cfg, c, "consumer") for c in (cfg.get("consumers") or [])[:1]]
    reporting = " or ".join(f"count(count by (instance) ({x.metric}_count{{{base}}}))" for x in sources)
    items = [("Rate", h["rate"], "reqps", None), ("Error rate", h["errors"], "percentunit", _error_steps()),
             *([("4xx", h["refused"], "percentunit", None)] if "refused" in h else []),
             ("Latency p99", h["p99"], "s", _slow_steps(cfg)), ("Instances reporting", reporting, "short", None)]
    if cfg.get("kubernetes"):
        replicas, columns = presets.replica_queries(cfg), {c[0]: c for c in presets.pod_columns(cfg)}
        items += [("Replicas missing", f"{replicas['desired']} - {replicas['available']}", "short", [(None, "green"), (1, "red")]),
                  ("Restarts", f"sum({columns['Restarts'][1]})", "short", columns["Restarts"][3])]
    return kit.strip("Now", "Is the service healthy right now? Rate and latency are of HTTP or, in a worker without HTTP, of the messages. Error rate: the "
                     "worst of HTTP and messages. 4xx is not an error of this service, but a jump is worth a look. "
                     "Restarts: in the period of the dashboard.", items,
                     no_data="No HTTP or consumer metric for this service")


def _versions(kit: _Kit, cfg: Dict[str, Any]):
    """Canary or rollout: the same signals side by side. Ignores $version, otherwise there would be nothing to compare."""
    label = str(cfg["version_label"])
    base = f'{selector(dict(cfg, version_label=None))},{label}!=""'
    h = headline_queries(cfg, base, label)
    sources = ([signal(cfg)] if cfg.get("inbound") is not None else []) + [
        signal(cfg, c, "consumer") for c in (cfg.get("consumers") or [])[:1]]
    instances = " or ".join(f"count by ({label}) (count by ({label}, instance) ({x.metric}_count{{{base}}}))" for x in sources)
    columns = [("Instances", instances, "short", None), ("Rate", h["rate"], "reqps", None),
               ("Error rate", h["errors"], "percentunit", _error_steps()), ("Error trend", h["errors"], "percentunit", None)]
    if "refused" in h:
        columns.append(("4xx", h["refused"], "percentunit", None))
    columns += [("Latency p99", h["p99"], "s", _slow_steps(cfg)), ("p99 trend", h["p99"], "s", None)]
    return kit.grid(
        "Versions", "Is the new version worse? Two rows = rollout or canary in progress. The new version worse than the old one, with the same traffic = "
        "roll back.", label, columns, h=5, from_zero=("Error trend",), sort="Error rate", key_props={"displayName": "Version"},
        instant=("Instances", "Error rate", "4xx", "Latency p99"),
        no_data=f"No metric with the label {label}: promote service.version, or remove 'version_label' from the YAML")


def _slo_panels(d, kit: _Kit, slos: List[Slo]):
    """One row per SLO: with SLOs per journey, panels per SLO would not fit (DSH-01)."""
    queries = [(slo, slo_queries(slo)) for slo in slos]

    def column(key: str) -> str:
        return " or ".join(f'label_replace({x[key]}, "slo", "{slo.title}", "", "")' for slo, x in queries)

    target = " or ".join(f'label_replace(vector({slo.target}), "slo", "{slo.title}", "", "")' for slo in slos)
    names = ("Target", "SLI", "Budget left", "Burn 1h", "Burn 6h")
    d = d.with_panel(kit.grid(
        "SLOs", "How much error budget is left? Budget below 25% = follow the error budget policy; negative = exhausted. SLO queries do not follow $env. A "
        "long window is expensive: prefer recording rules (dashboards.md, section 10).", "slo", [
            ("Target", target, "percentunit", None), ("SLI", column("sli"), "percentunit", None),
            ("Budget left", column("budget"), "percentunit", [(None, "red"), (0, "orange"), (0.25, "green")]),
            ("Burn 1h", column("burn_1h"), "x", [(None, "green"), (BURN_FAST, "red")]),
            ("Burn 6h", column("burn_6h"), "x", [(None, "green"), (BURN_SLOW, "red")])],
        w=16, h=7, sort="Burn 1h", instant=names))
    return d.with_panel(kit.ts(
        "Burn rate 1h per SLO", f"Which journey is burning its budget? The line that goes above {BURN_FAST:g} is the journey that is paging.", "x",
        [kit.q(x["burn_1h"], slo.title, f"A{i}") for i, (slo, x) in enumerate(queries)], w=8, h=7,
        steps=[(None, "green"), (BURN_FAST, "red")], line=True))


def build_overview(cfg: Dict[str, Any]) -> Result:
    """All services, one row each: where to look first. A click opens the shared dashboard of the service."""
    kit = _Kit(cfg)
    D, dm, common = kit.sdk["dashboard"], kit.sdk["dm"], kit.sdk["common"]
    label, base = cfg["service_label"], f'{cfg["env_label"]}="$env"'
    uid, overview_uid = shared_uids(cfg)
    d = (D.Dashboard(cfg.get("overview_title") or f"Microservices — all services ({cfg['convention']})")
         .uid(overview_uid)
         .description("Question: which service is unhealthy? · Audience: on-call · "
                      "Generated by scripts/gen_dashboard.py — edit the YAML, not the UI.")
         .tags(["services-list", "managed-by-code"]).timezone("browser").time("now-1h", "now").refresh("1m")
         .tooltip(dm.DashboardCursorSync.CROSSHAIR)
         .annotation(D.AnnotationQuery().name("Deploys")
                     .datasource(common.DataSourceRef(type_val="grafana", uid="-- Grafana --"))
                     .enable(True).icon_color("blue").target(_TagsQuery(["deploy"]))))
    d = kit.with_variables(d, cfg)
    now = headline_queries(cfg, base, label)
    total = headline_queries(cfg, base)
    slow = _slow_steps(cfg)
    columns = [("Rate", now["rate"], "reqps", None), ("Error rate", now["errors"], "percentunit", _error_steps()),
               *([("4xx", now["refused"], "percentunit", None)] if "refused" in now else []),
               ("Latency p99", now["p99"], "s", slow),
               ("Error trend", now["errors"], "percentunit", None)]
    names = presets.kubernetes_labels(cfg)
    namespace = names["namespace"]
    # the label that carries the name of the service: the container or, when it is always the same ("app"), the pod
    source = "container" if names["container"].count("$service") == 1 else "pod"
    # one namespace per service: the list has no $service to filter it, and without a filter it would mix environments
    if cfg.get("kubernetes") and names[source].count("$service") == 1 and "$service" not in namespace:
        only = "" if source == "container" else f',container="{names["container"]}"'
        restarts = f'increase(kube_pod_container_status_restarts_total{{namespace="{namespace}"{only}}}[$__range])'
        named = f'label_replace({restarts}, "{label}", "$1", "{source}", "{names[source].replace("$service", "(.+)")}")'
        # only containers that are one of the services: sidecars and jobs stay out
        columns.append(("Restarts", f"sum by ({label}) ({named}) and on ({label}) ({now['rate']})", "short",
                        [(None, "green"), (1, "orange"), (3, "red")]))
    items = [("Services", f"count({now['rate']})", "short", None),
             ("With errors above 1%", f"count(({now['errors']}) > 0.01) or vector(0)", "short", [(None, "green"), (1, "red")])]
    if slow:
        items.append(("Slow (p99)", f"count(({now['p99']}) > {slow[1][0]:g}) or vector(0)", "short",
                      [(None, "green"), (1, "red")]))
    items += [("Total rate", total["rate"], "reqps", None)]
    d = d.with_panel(kit.strip("Now", "How many services need attention? The table says which.", items,
                               no_data="No service reports the standard metrics in this environment"))
    source_var = "&var-datasource=${datasource}" if kit.ds_variable else ""
    link = {"title": "Open the service", "targetBlank": False,
            "url": f"/d/{uid}?var-service=${{__value.raw}}&var-env=$env{source_var}&${{__url_time_range}}"}
    d = d.with_panel(kit.grid(
        "Services", "Which service is unhealthy? Worst error rate first, of HTTP or messages. Click the service to see which endpoint or dependency it is. A service missing "
        "here emits no HTTP or consumer metric.", label, columns, h=12, sort="Error rate", from_zero=("Error trend",), instant=("Error rate", "4xx", "Latency p99", "Restarts"),
        key_props={"links": [link], "displayName": "Service"},
        no_data="No service reports the standard metrics in this environment"))
    failing = failing_endpoint_queries(cfg, base, label)
    d = d.with_panel(kit.grid(
        "Endpoints with the most errors", f"Which endpoints fail most? The {FAILING_ENDPOINTS} endpoints and queues with the most failures in the selected "
        "period, of every service. Many failures with a low rate = a busy endpoint; few with a high rate = a broken one. Click "
        "the service for the detail. Trend back at zero = it already stopped.", "id",
        [("Failures", failing["failures"], "short", None), ("Error rate", failing["errors"], "percentunit", _error_steps()),
         ("Error trend", failing["trend"], "percentunit", None), ("Requests", failing["requests"], "short", None)], h=10, sort="Failures",
        instant=("Failures", "Error rate", "Requests"), labels={label: "Service", "endpoint": "Endpoint"},
        from_zero=("Error trend",),
        key_props={"links": [link]}, no_data="No endpoint failed in this period"))
    trend = headline_queries(cfg, base, label)
    d = d.with_panel(kit.traffic(
        "Traffic of all services, now and last week", "Is the problem before the services? All the traffic dropping against last "
        "week = gateway, DNS or client. HTTP requests; messages only where there is no HTTP.", total["rate"]))
    for title, key, unit, desc in (
            ("Error rate per service", "errors", "percentunit", "Which service failed first? It is usually the cause; the others call it. "
             "Which endpoint: the table above."),
            ("Latency p99 per service", "p99", "s", "Which service got slow first? It is usually the cause; the others wait for it.")):
        d = d.with_panel(kit.ts(title, f"{desc} 10 highest.", unit, [kit.q(f"topk(10, {trend[key]})", f"{{{{{label}}}}}")], w=8))
    out = json.loads(json.dumps(d.build(), cls=kit.sdk["JSONEncoder"]))
    _strip_placement(out)
    return Result(out, kit.warnings)


def build_business(cfg: Dict[str, Any], slos: List[Slo]) -> Result:
    """Is the journey working for the business? One dashboard per journey, for product (references/dashboards.md §7)."""
    kit = _Kit(cfg)
    D, dm, common, q, ts = kit.sdk["dashboard"], kit.sdk["dm"], kit.sdk["common"], kit.q, kit.ts
    journey, services = str(cfg["journey"]), [str(x) for x in cfg.get("services") or []]
    title = journey.replace("-", " ").capitalize()
    question = cfg.get("question") or f"Is {title.lower()} working for the business?"
    d = (D.Dashboard(cfg.get("title") or f"{title} — business")
         .uid(cfg.get("uid") or f"{journey}-business")
         .description(f"Question: {question} · Audience: {cfg.get('audience') or 'product, business'} · Owner: {cfg['owner']} · "
                      "Generated by scripts/gen_dashboard.py — edit the YAML, not the UI.")
         .tags(["business", journey, "managed-by-code"]).timezone("browser").time("now-24h", "now").refresh("5m")
         .tooltip(dm.DashboardCursorSync.CROSSHAIR))
    for service in services or [""]:
        d = d.annotation(D.AnnotationQuery().name(f"Deploys {service}" if len(services) > 1 else "Deploys")
                         .datasource(common.DataSourceRef(type_val="grafana", uid="-- Grafana --"))
                         .enable(True).icon_color("blue").target(_TagsQuery([x for x in ("deploy", service) if x])))
    d = kit.with_variables(d, cfg)
    first, last = cfg["steps"][0], cfg["steps"][-1]
    if cfg.get("region_label"):
        d = d.with_variable(
            D.QueryVariable("region").label("Region").datasource(kit.ds)
            .query(f'label_values({first["metric"]}{{{cfg["env_label"]}="$env"}}, {cfg["region_label"]})')
            .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED).include_all(True).all_value(".*").multi(True)
            .current(dm.VariableOption(text="All", value="$__all")))
    service_url = str(cfg.get("service_url") or "/d/{service}-overview")
    for service in services:
        d = d.link(_dashboard_link(D, dm, f"Service — {service}", service_url.replace("{service}", service)))
    for link in cfg.get("links") or []:
        d = d.link(D.DashboardLink(str(link["title"])).type(dm.DashboardLinkType.LINK)
                   .url(str(link["url"])).target_blank(True).keep_time(True))

    done, value, refusals = business.Counter(cfg, last), cfg.get("value"), cfg.get("refusals") or []
    target = cfg.get("conversion_target")
    target_steps = [(None, "red"), (float(target), "green")] if target else None
    funnel = len(cfg["steps"]) > 1
    past = {"custom.lineStyle": {"fill": "dash", "dash": [6, 6]}, "custom.fillOpacity": 0, "custom.lineWidth": 1,
            "color": {"mode": "fixed", "fixedColor": "gray"}}
    blue = {"color": {"mode": "fixed", "fixedColor": "blue"}}

    items = [(last["name"], done.period(), "locale", None),
             ("Against last week", done.change(), "percentunit", business.FALLING)]
    if funnel:
        items += [("Conversion", business.conversion_of_period(cfg), "percentunit", target_steps),
                  # the average of the day hides a drop that has just started
                  (f"Conversion, last {done.window}", business.conversion(cfg), "percentunit", target_steps)]
    if value:
        money = business.Counter(cfg, value, "_sum")
        if value.get("total"):
            items.append((str(value["total"]), money.period(), value["unit"], None))
        items.append((f"{value['name']} (median)", business.quantile(cfg, 0.5, "$__range"), value["unit"], None))
    for x in refusals:
        items.append((x["name"], f"{business.Counter(cfg, x).period()} / {business.attempts(cfg, x).period()}", "percentunit", None))
    d = d.with_row(kit.row("Summary"))
    d = d.with_panel(kit.strip(
        "In the period", "Totals of the period chosen at the top, against the same period of last week. From telemetry, so "
        "approximate: not for accounting.", items, h=5, instant=True,
        no_data="No business metric in this environment: see references/metrics.md §8"))

    d = d.with_row(kit.row("Volume and conversion"))
    d = d.with_panel(ts(
        f"{last['name']} per hour, now and last week", "Drop against last week while people keep starting = something in the "
        "journey; both dropping = fewer people arriving.", business.PER_HOUR,
        [q(done.hourly(), "now"), q(done.hourly(ago="1w"), "last week", "B")], w=12 if funnel else 24, h=10,
        styles={"now": blue, "last week": past}, no_data=f"No {last['metric']} in this environment"))
    if funnel:
        d = d.with_panel(ts(
            "Conversion, now and last week", f"{last['name']} ÷ {first['name']}. A drop right after a deploy (blue annotation) "
            "= look at the service. The two are counted in the same hour, not per person: a slow journey shifts it.",
            "percentunit", [q(business.conversion(cfg), "now"), q(business.conversion(cfg, "1w"), "last week", "B")], w=12, h=10,
            steps=target_steps, line=bool(target_steps), styles={"now": blue, "last week": past},
            no_data="Needs the first and the last step"))
        f = business.funnel(cfg)
        d = d.with_panel(kit.grid(
            "Funnel", "The step with the lowest share of the previous one is where people are lost. Above 100% = the step is "
            "counted more than once, or people enter in the middle.", "step", [
                ("Total", f["total"], "locale", None), ("Of the first", f["of_first"], "percentunit", None),
                ("Of the previous", f["of_previous"], "percentunit", None),
                ("Against last week", f["change"], "percentunit", business.FALLING), ("Per hour", f["trend"], business.PER_HOUR, None)],
            h=3 + len(cfg["steps"]), sort="Step", desc_sort=False, instant=("Total", "Of the first", "Of the previous", "Against last week"),
            gauges=("Of the first",), no_data="No step is exported in this environment"))

    if refusals:
        d = d.with_row(kit.row("Refusals by reason"))
    for x in refusals:
        c, of, by = business.Counter(cfg, x), business.attempts(cfg, x), str(x["by"])
        none = f"None in the period, or {x['metric']} is not exported"
        d = d.with_panel(ts(
            f"{x['name']}, share by reason", "It is a result of the business, not an error of the service. One reason growing "
            "alone = a partner or a rule that changed.", "percentunit",
            [q(f"topk(10, {c.rate(by)} / on () group_left () {of.rate()})", f"{{{{{by}}}}}")], w=12, no_data=none, stack=True))
        d = d.with_panel(kit.grid(
            f"{x['name']} by reason", "Most frequent first.", by, [
                ("Total", c.period(by), "locale", None),
                ("Of the attempts", f"{c.period(by)} / on () group_left () {of.period()}", "percentunit", None),
                ("Against last week", c.change(by), "percentunit", None), ("Per hour", c.hourly(by), business.PER_HOUR, None)],
            w=12, h=9, sort="Total", instant=("Total", "Of the attempts", "Against last week"),
            key_props={"displayName": "Reason", "custom.minWidth": 130}, no_data=none))

    segments = cfg.get("breakdowns") or []
    if value or segments:
        d = d.with_row(kit.row("Value and segments"))
    if value:
        none = f"No {value['metric']}: it has to be a histogram"
        if value.get("total"):
            d = d.with_panel(ts(
                f"{value['total']} per hour, now and last week", "Falling with a stable volume = people are buying less each "
                "time.", value["unit"], [q(money.hourly(), "now"), q(money.hourly(ago="1w"), "last week", "B")], w=12,
                styles={"now": blue, "last week": past}, no_data=none))
        d = d.with_panel(ts(
            value["name"], "Median = the common case; p95 = the largest ones. A jump = wrong price, promotion or fraud.",
            value["unit"], [q(business.quantile(cfg, 0.5, done.window), "median"), q(business.quantile(cfg, 0.95, done.window), "p95", "B")],
            w=12, no_data=none, styles={"median": blue, "p95": {"color": {"mode": "fixed", "fixedColor": "purple"}}}))
    half = (2 if value and value.get("total") else 1 if value else 0) % 2
    for i, x in enumerate(segments):
        by = str(x["by"])
        d = d.with_panel(kit.grid(
            f"{last['name']} by {x['name'].lower()}", "One segment falling alone = its partner, channel or rule.", by, [
                ("Total", done.period(by), "locale", None),
                ("Share", f"{done.period(by)} / on () group_left () {done.period()}", "percentunit", None),
                ("Against last week", done.change(by), "percentunit", business.FALLING), ("Per hour", done.hourly(by), business.PER_HOUR, None)],
            # two per line; the one left alone takes the whole line
            w=24 if i == len(segments) - 1 and (half + i) % 2 == 0 else 12, sort="Total",
            instant=("Total", "Share", "Against last week"), key_props={"displayName": x["name"], "custom.minWidth": 130},
            no_data=f"No {last['metric']} with the label {by}"))

    slos = [x for x in slos if x.journey in ("", journey)]        # the folder has the SLOs of every journey
    if slos:
        d = d.with_row(kit.row("Technical status"))
        d = d.with_panel(kit.strip(
            "Journey SLOs", "At risk or exhausted = the technical side is failing more than agreed: click to open the service. "
            "Green here with a drop above = the cause is not technical.",
            [(x.title, slo_queries(x)["budget"], "percentunit", [(None, "red"), (0, "orange"), (0.25, "green")]) for x in slos],
            instant=True, no_data="No SLO data", extra={x.title: {
                "mappings": NO_VALUE + business.SLO_STATUS,
                **({"links": [{"title": f"Open {x.service}", "targetBlank": False,
                               "url": service_url.replace("{service}", x.service) + ("&" if "?" in service_url else "?")
                               + "var-env=$env&${__url_time_range}"}]} if x.service else {})} for x in slos}))
    elif cfg.get("slos"):
        kit.warnings.append(f"no usable SLO with observability/journey: {journey} — status row omitted")
    if cfg.get("panels"):
        d = d.with_row(kit.row("Specific"))
        for p in cfg["panels"]:
            d = d.with_panel(kit.free(p, cfg))
    if not services:
        kit.warnings.append("no 'services': the dashboard has no link to the technical side")
    if kit.panel_count > MAX_PANELS:
        kit.warnings.append(f"DSH-01: {kit.panel_count} panels (maximum ~{MAX_PANELS}); one journey per dashboard")
    out = json.loads(json.dumps(d.build(), cls=kit.sdk["JSONEncoder"]))
    _strip_placement(out)
    return Result(out, kit.warnings)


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


def render(dash: Any) -> str:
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
    ap = argparse.ArgumentParser(description="Generates the standard Grafana dashboards with the Foundation SDK.")
    ap.add_argument("config", help="YAML in the format of templates/dashboard.yaml, business-dashboard.yaml or shared-dashboards/*.yaml")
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
        if args.scan and not is_business(cfg):
            warnings += missing_clients(cfg, args.scan)
        if args.metrics:
            warnings += missing_series(cfg, lint_metrics.read_exposition(args.metrics))
        elif not args.check:
            print("note: metrics and labels not checked against the application; use --metrics <file or URL of /metrics>",
                  file=sys.stderr)
        results = [build_business(cfg, slos)] if is_business(cfg) else [build(cfg, slos)] + ([build_overview(cfg)] if is_shared(cfg) else [])
        if args.out and len(results) > 1:
            raise ConfigError("--out takes one file and kind: shared generates two dashboards; use --stdout or the default")
    except (ConfigError, obs_yaml.YamlError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for w in dict.fromkeys([*warnings, *(w for x in results for w in x.warnings)]):
        print(f"warning: {w}", file=sys.stderr)

    if args.stdout:
        dashboards = [x.dashboard for x in results]
        sys.stdout.write(render(dashboards[0] if len(dashboards) == 1 else dashboards))
        return 0
    folder = os.path.join(os.path.dirname(os.path.abspath(args.config)), "grafana")
    return max(_write(x.dashboard, args.out or os.path.join(folder, f"{x.dashboard['uid']}.json"), args.check)
               for x in results)


def _write(dash: Dict[str, Any], out: str, check: bool) -> int:
    text, current = render(dash), None
    if os.path.exists(out):
        with open(out, encoding="utf-8") as fh:
            current = fh.read()
    if check:
        if current == text:
            print(f"ok: {out} up to date")
            return 0
        print(f"out of date: {out} — run gen_dashboard.py without --check and version the result", file=sys.stderr)
        return 1
    if current == text:
        print(f"UNCHANGED {out}")
        return 0
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    n = sum(1 for p in all_panels(dash) if p.get("type") != "row")
    print(f"{'UPDATE' if current else 'CREATE'} {out} ({n} panels)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
