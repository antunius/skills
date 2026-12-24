#!/usr/bin/env python3
"""Metrics linter for the observability skill — no external dependencies.

Three modes:

  1. Definitions (recommended):
       python lint_metrics.py observability/metrics.yaml [--attributes A] [--budget B] [--format json]
     Validates names, units, types, buckets, attributes (high cardinality, catalog) and estimates series
     against the budget. The catalog (attributes.yaml) and the budget (budget.yaml) are looked up in the same
     folder as the definitions file when not given.

  2. Heuristic code scan:
       python lint_metrics.py --scan src/ [--inventory] [--attributes A] [--service S] [--target otel|prometheus]
     Looks for the creation of OTel instruments (Python, Go, Java/Kotlin, JS/TS, .NET) and Prometheus clients
     (client_golang, prometheus_client, prom-client, simpleclient) and Micrometer (Counter/Timer/
     DistributionSummary/Gauge.builder, registry.counter/timer/summary/gauge, @Timed, @Counted) and validates
     name, unit, buckets, Summary and labels visible in the code. For Micrometer it also flags a Timer without
     a histogram (MET-10; it considers management.metrics.distribution.percentiles-histogram.* in
     application*.yml|properties) and the same metric with different tag sets (MET-11).
     Every tag key is validated: format for the client in use (ATR-03), high cardinality (MET-01), semconv
     duplicates (ATR-04), different spellings of the same concept across the project (ATR-03) and the catalog,
     read from --attributes or from the nearest observability/attributes.yaml.
     Names and tags the scan cannot read (variables, helpers) become UNRESOLVED: check them by hand, they are
     not approved. --inventory prints one row per metric, including the ones without findings.
     It does not estimate cardinality — use mode 1 for that.

  3. What the application really exports:
       python lint_metrics.py --exposition http://localhost:8080/actuator/prometheus [--scrape-labels job,env]
     Reads the Prometheus text format from a file or URL. It is the only way to check metrics created by libraries
     (Spring, Feign, JDBC…), which do not show up in the code. --scrape-labels lists the labels that the scrape
     config adds and the endpoint therefore does not show. Combines with --scan.

Required tags (ATR-05) are checked in every mode: templates/required-tags.yaml (or the project's
observability/required-tags.yaml) for standard metrics, the attributes declared in observability/metrics.yaml for
the service's own ones. Own metrics that are not declared become UNDECLARED: nobody said which tags they need.

Output: one line per finding (SEVERITY CODE target: message). Codes with the MET/ATR/CST prefix are IDs from
references/anti-patterns.md. Exit code 1 if there is an error, 0 otherwise (warnings do not fail).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, asdict, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import obs_yaml  # noqa: E402

ERROR, WARNING = "ERROR", "WARNING"

VALID_TYPES = {"counter", "updowncounter", "gauge", "histogram"}
OTEL_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
PROM_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
# snake_case; an all-caps segment is accepted because base units may be currency codes (orders_amount_BRL)
PROM_SNAKE = re.compile(r"^[a-z][a-z0-9]*(_([a-z0-9]+|[A-Z]{2,5}))*$")
PROM_NON_BASE_UNIT = re.compile(r"_(ms|millis|milliseconds|micros|microseconds|us|ns|nanoseconds|minutes|hours|kb|mb|gb|kilobytes|megabytes)(_|$)")
UNIT_IN_NAME = re.compile(r"[._](seconds|second|secs|ms|milliseconds|millis|bytes|total|count|percent)$")
NON_UCUM_UNITS = {
    "seconds": "s", "second": "s", "sec": "s", "secs": "s",
    "milliseconds": "ms", "millis": "ms", "bytes": "By", "byte": "By",
    "requests": "{request}", "request": "{request}", "percent": "%", "ratio": "1",
}
HIGH_CARDINALITY = re.compile(
    r"(^|[._])(id|ids|uuid|guid|email|e_mail|user|username|user_name|session|request|token|ip|"
    r"url|uri|path|query|timestamp|ts|message|msg|stacktrace|trace_id|span_id)($|[._])",
    re.IGNORECASE,
)
# legitimate metric attributes that would match the pattern above
LOW_CARDINALITY_ALLOWLIST = {
    "http.route", "url.scheme", "url.template", "server.address", "server.port",
    "http.request.method", "network.protocol.version", "user_agent.name",
}
PATH_KEYS = {"path", "url", "uri", "endpoint", "full_path"}
DOTTED_KEY = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*(\.[a-z][a-z0-9]*(_[a-z0-9]+)*)*$")
SNAKE_KEY = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
# ATR-04: home-made keys that duplicate the semconv, by snake_case form.
SEMCONV_SYNONYMS = {
    "http_status": "http.response.status_code", "http_status_code": "http.response.status_code",
    "http_code": "http.response.status_code", "http_method": "http.request.method", "http_verb": "http.request.method",
    "http_path": "http.route", "db_name": "db.namespace", "database": "db.namespace", "db_system": "db.system.name",
    "db_operation": "db.operation.name", "db_table": "db.collection.name", "queue": "messaging.destination.name",
    "queue_name": "messaging.destination.name", "topic": "messaging.destination.name",
    "topic_name": "messaging.destination.name", "consumer_group": "messaging.consumer.group.name",
    "exception_type": "error.type", "error_class": "error.type", "env": "deployment.environment.name",
    "environment": "deployment.environment.name", "service": "service.name", "app_version": "service.version",
}
# Idiomatic in Micrometer and Prometheus clients, but duplicates of the semconv under the OTel SDK.
SEMCONV_SYNONYMS_OTEL = {
    "method": "http.request.method", "status": "http.response.status_code", "status_code": "http.response.status_code",
    "route": "http.route", "error": "error.type", "exception": "error.type",
}
DEFAULT_OTEL_BOUNDARIES = 15  # OTel SDK: [0,5,10,25,50,75,100,250,500,750,1000,2500,5000,7500,10000]
MAX_BUCKETS = 20
MAX_ERROR_TYPE_VALUES = 20


@dataclass
class Finding:
    severity: str
    code: str
    target: str
    message: str
    location: str = ""

    def text(self) -> str:
        loc = f" [{self.location}]" if self.location else ""
        return f"{self.severity:7} {self.code:12} {self.target}{loc}: {self.message}"


@dataclass
class Metric:
    """One row of the scan inventory."""
    name: str
    type: str
    client: str                 # otel | prometheus | micrometer
    location: str
    unit: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    tags_complete: bool = True  # False: some tag could not be read from the code
    nonstandard_tags: List[str] = field(default_factory=list)
    missing_tags: List[str] = field(default_factory=list)
    codes: List[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        problems = [c for c in self.codes if c not in ("UNRESOLVED", "UNDECLARED")]
        if problems:
            return ", ".join(problems)
        if "UNRESOLVED" in self.codes:
            return "check by hand"
        return "undeclared" if "UNDECLARED" in self.codes else "ok"


# --------------------------------------------------------------------------- checks


def snake(key: str) -> str:
    """userId, user.id and user-id → user_id: one form to compare keys whatever the spelling."""
    key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", key))
    return re.sub(r"[.\-\s]+", "_", key).lower()


_ALLOWLIST_SNAKE = {snake(a) for a in LOW_CARDINALITY_ALLOWLIST}


def is_high_cardinality(key: str) -> bool:
    return snake(key) not in _ALLOWLIST_SNAKE and bool(HIGH_CARDINALITY.search(snake(key)))


def catalog_entry(catalog: Optional[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
    """Catalog lookup that treats '.' and '_' as equal (http_route in Prometheus is http.route in the catalog)."""
    for name, entry in (catalog or {}).items():
        if name.replace(".", "_") == key.replace(".", "_"):
            return entry if isinstance(entry, dict) else {}
    return None


def check_tag_key(name: str, key: str, client: str, catalog: Optional[Dict[str, Any]]) -> List[Finding]:
    """Every check a single tag key goes through, for any client."""
    out: List[Finding] = []
    target = f"{name} → {key}"
    dotted = client in ("otel", "micrometer")
    if not (DOTTED_KEY if dotted else SNAKE_KEY).match(key):
        expected = "lowercase, dots between namespaces, snake_case inside them" if dotted else "snake_case"
        suggestion = ".".join(snake(part) for part in key.split(".")) if dotted else snake(key)
        out.append(Finding(ERROR, "ATR-03", target,
                           f"tag key outside the {client} convention ({expected}); use '{suggestion}'"))
    semconv = SEMCONV_SYNONYMS.get(snake(key)) or (SEMCONV_SYNONYMS_OTEL.get(snake(key)) if client == "otel" else None)
    if semconv and semconv != key and semconv.replace(".", "_") != key:
        out.append(Finding(WARNING, "ATR-04", target,
                           f"duplicates the semconv; use {semconv if dotted else semconv.replace('.', '_')}"))
    elif client == "otel" and "." not in key and DOTTED_KEY.match(key):
        out.append(Finding(WARNING, "ATR-03", target, "custom attribute without a domain namespace (e.g. checkout.payment.method)"))
    entry = catalog_entry(catalog, key)
    allowed = entry is not None and "metric" in (entry.get("allowed_in") or [])
    if snake(key) in PATH_KEYS:
        out.append(Finding(ERROR, "ATR-01", target,
                           "tag with path/URL: if it comes from the raw request (r.URL.Path, getRequestURI()), each ID "
                           "becomes a series; use the route template"))
    elif is_high_cardinality(key) and not allowed:
        out.append(Finding(ERROR, "MET-01", target,
                           "high-cardinality tag (id, user, email, session…); take it off the metric and move it "
                           "to the span/log"))
    elif entry is not None and not allowed:
        out.append(Finding(ERROR, "MET-01", target,
                           f"the catalog does not allow this attribute in metrics (allowed_in: {entry.get('allowed_in') or []})"))
    if catalog is not None and entry is None:
        out.append(Finding(WARNING, "ATR-03", target,
                           "tag outside the attributes.yaml catalog; add it (name, values, where it may go)"))
    return out


_NAME_SUFFIX = re.compile(r"_(total|seconds|milliseconds|bytes|ratio)$")


def base_name(name: str) -> str:
    """http.server.request.duration and http_server_request_duration_seconds → the same name."""
    out = snake(name)
    while _NAME_SUFFIX.search(out):
        out = _NAME_SUFFIX.sub("", out)
    return out


class Requirements:
    """Which tags each metric must have: required-tags.yaml + the project's metrics.yaml."""

    def __init__(self, rules: Any, definitions: Any = None):
        rules = rules if isinstance(rules, dict) else {}
        self.common = [str(x) for x in rules.get("common") or []]
        self.rules = [x for x in rules.get("metrics") or [] if isinstance(x, dict) and x.get("match")]
        self.has_definitions = isinstance(definitions, dict)
        self.declared: Dict[str, List[str]] = {}
        self.names: Dict[str, str] = {}
        for m in (definitions.get("metrics") or []) if self.has_definitions else []:
            if isinstance(m, dict) and m.get("name"):
                attrs = m.get("attributes")
                tags = list(attrs) if isinstance(attrs, dict) else []
                self.names[base_name(str(m["name"]))] = str(m["name"])
                # the Micrometer registry appends the unit to the name (orders.amount in BRL → orders_amount_BRL)
                for name in (str(m["name"]), f"{m['name']}_{m.get('unit') or ''}"):
                    self.declared[base_name(name)] = tags

    def rule(self, name: str) -> Optional[Dict[str, Any]]:
        return next((x for x in self.rules if re.fullmatch(str(x["match"]), base_name(name))), None)

    @staticmethod
    def has(option: str, tags: Iterable[str]) -> bool:
        present = {snake(t) for t in tags}
        return any(snake(o) in present for o in option.split("|"))

    def check(self, metric: Metric, sometimes: Optional[Iterable[str]] = None,
              ignore: Iterable[str] = ()) -> List[Finding]:
        """metric.tags = tags in every series; sometimes = tags seen in at least one (exposition only)."""
        out: List[Finding] = []
        seen = set(metric.tags) | set(sometimes or [])
        rule = self.rule(metric.name)
        if rule:
            required, conditional = rule.get("required") or [], rule.get("conditional") or []
        elif base_name(metric.name) in self.declared:
            declared = self.declared[base_name(metric.name)]
            conditional = [a for a in declared if snake(a) in ("error_type", "error", "exception")]
            required = [a for a in declared if a not in conditional]
            for extra in sorted(t for t in seen if not self.has(t, declared) and t not in ignore):
                out.append(Finding(WARNING, "ATR-03", f"{metric.name} → {extra}",
                                   "tag emitted but not declared in metrics.yaml; declare it or remove it"))
        else:
            if self.has_definitions:
                tags = ", ".join(f"{t}: <n>" for t in metric.tags)
                out.append(Finding(WARNING, "UNDECLARED", metric.name,
                                   "not in observability/metrics.yaml, so its required tags are unknown; declare it "
                                   f"(attributes: {{{tags}}}) with every tag it needs to answer its question"))
            return out
        for option in map(str, required):
            if self.has(option, metric.tags):
                continue
            shown = option.split("|")[0]
            metric.missing_tags.append(shown)
            where = " in part of the series" if self.has(option, seen) else ""
            also = f" (or {', '.join(option.split('|')[1:])})" if "|" in option else ""
            out.append(Finding(ERROR, "ATR-05", f"{metric.name} → {shown}", f"required tag missing{where}{also}"))
        for option in map(str, conditional):
            if not self.has(option, seen):
                out.append(Finding(WARNING, "UNRESOLVED", f"{metric.name} → {option.split('|')[0]}",
                                   "conditional tag never seen; exercise the case (an error, an operation with a table…) "
                                   "and check that it shows up"))
        return out


def check_service_prefix(name: str, service: Optional[str]) -> List[Finding]:
    """The service is already in service.name; a one-word service may legitimately equal its domain."""
    if not service:
        return []
    svc = snake(service)
    if ("_" in svc and snake(name).startswith(svc + "_")) or snake(name).startswith(svc + "_service_"):
        return [Finding(WARNING, "NAME", name, f"the service name ({service}) is the prefix; use the domain — the "
                                               "service is already in service.name")]
    return []


def check_name(name: str, mtype: str, unit: Optional[str], target: str) -> List[Finding]:
    out: List[Finding] = []
    if target == "otel":
        if not OTEL_NAME.match(name):
            out.append(Finding(ERROR, "NAME", name,
                               "name outside the OTel convention: lowercase, dot-separated, "
                               "format namespace.noun (e.g. checkout.orders.created)"))
        if UNIT_IN_NAME.search(name):
            out.append(Finding(ERROR, "MET-05", name,
                               "unit or _total in the name; with the OTel SDK the unit goes in the metadata and the "
                               "Prometheus exporter adds the suffixes (avoids checkout_orders_total_total)"))
    else:
        if not PROM_NAME.match(name):
            out.append(Finding(ERROR, "NAME", name, "invalid name for Prometheus ([a-zA-Z_:][a-zA-Z0-9_:]*)"))
        elif not PROM_SNAKE.match(name):
            out.append(Finding(ERROR, "NAME", name, "Prometheus metric names are snake_case, without ':' (reserved for "
                                                    "recording rules)"))
        if mtype == "counter" and not name.endswith("_total"):
            out.append(Finding(WARNING, "MET-08", name, "a Prometheus counter must end in _total"))
        if PROM_NON_BASE_UNIT.search(name):
            out.append(Finding(WARNING, "MET-09", name,
                               "non-base unit in the name (ms, milliseconds, kb…); Prometheus uses base units: "
                               "_seconds, _bytes"))
        elif unit == "s" and not name.endswith(("_seconds", "_seconds_total")) and mtype != "gauge":
            out.append(Finding(WARNING, "MET-09", name, "a metric in seconds must have the _seconds suffix"))
    return out


def check_unit(name: str, unit: Optional[str]) -> List[Finding]:
    if unit is None or str(unit).strip() == "":
        return [Finding(ERROR, "UNIT", name, "missing unit; use UCUM: s, ms, By, 1, {request}, {order}…")]
    u = str(unit).strip()
    if u.lower() in NON_UCUM_UNITS:
        return [Finding(ERROR, "UNIT", name, f"unit '{u}' is not UCUM; use '{NON_UCUM_UNITS[u.lower()]}'")]
    return []


def check_buckets(name: str, mtype: str, unit: Optional[str], buckets: Optional[List[float]],
                  has_bucket_hint: bool = False) -> List[Finding]:
    if mtype != "histogram":
        return []
    out: List[Finding] = []
    if not buckets:
        if unit == "s" and not has_bucket_hint:
            out.append(Finding(WARNING, "MET-02", name,
                               "histogram in seconds without explicit buckets: the OTel SDK's default buckets are "
                               "for milliseconds (0…10000) — define [0.005 … 10] through advice or a View"))
        return out
    try:
        values = [float(b) for b in buckets]
    except (TypeError, ValueError):
        return [Finding(ERROR, "BUCKETS", name, "buckets must be numbers")]
    if values != sorted(values):
        out.append(Finding(ERROR, "BUCKETS", name, "buckets must be in ascending order"))
    if unit == "s" and max(values) > 100:
        out.append(Finding(ERROR, "MET-02", name,
                           f"buckets look like milliseconds (max. {max(values):g}) with unit 's'"))
    if unit == "ms" and max(values) < 1:
        out.append(Finding(WARNING, "MET-02", name,
                           f"buckets look like seconds (max. {max(values):g}) with unit 'ms'"))
    if len(values) > MAX_BUCKETS:
        out.append(Finding(WARNING, "CST-02", name,
                           f"{len(values)} buckets; each bucket is a series — use ~10–15 aligned with the SLO "
                           "or an exponential histogram"))
    return out


def _is_unbounded(card: Any) -> bool:
    return isinstance(card, str) and card.strip().lower() in ("unbounded", "ilimitado", "inf", "infinite")


def check_attributes(name: str, attributes: Dict[str, Any], catalog: Optional[Dict[str, Any]]) -> List[Finding]:
    out: List[Finding] = []
    for attr, card in (attributes or {}).items():
        target = f"{name} → {attr}"
        entry = (catalog or {}).get(attr) if catalog is not None else None
        if _is_unbounded(card):
            code = "ATR-01" if attr == "http.route" else ("ATR-02" if attr == "error.type" else "MET-01")
            out.append(Finding(ERROR, code, target, "unbounded attribute on a metric; it goes on the span/log"))
            continue
        if attr == "error.type" and isinstance(card, (int, float)) and card > MAX_ERROR_TYPE_VALUES:
            out.append(Finding(ERROR, "ATR-02", target,
                               f"error.type with {int(card)} values; use a closed list (status, class, timeout, _OTHER)"))
        if is_high_cardinality(attr):
            allowed = entry and "metric" in (entry.get("allowed_in") or [])
            if not allowed:
                out.append(Finding(ERROR, "MET-01", target,
                                   "the name suggests high cardinality (id, user, email, url, path…); "
                                   "use a bounded version (e.g. tenant.tier) and leave the identifier on the span"))
                continue
        if catalog is not None:
            if entry is None:
                out.append(Finding(WARNING, "ATR-03", target,
                                   "attribute missing from the attributes.yaml catalog; add it (name, values, where it may go)"))
                continue
            allowed_in = entry.get("allowed_in") or []
            if "metric" not in allowed_in:
                out.append(Finding(ERROR, "MET-01", target,
                                   f"the catalog does not allow this attribute on metrics (allowed_in: {allowed_in})"))
            values = entry.get("values")
            if isinstance(values, list) and isinstance(card, (int, float)) and card > len(values):
                out.append(Finding(WARNING, "ATR-03", target,
                                   f"declared cardinality ({int(card)}) greater than the catalog's values ({len(values)})"))
    return out


def estimate_series(mtype: str, attributes: Dict[str, Any], instances: int, buckets: Optional[list]) -> Optional[int]:
    total = max(int(instances or 1), 1)
    for card in (attributes or {}).values():
        if _is_unbounded(card):
            return None
        try:
            total *= max(int(card), 1)
        except (TypeError, ValueError):
            return None
    if mtype == "histogram":
        boundaries = len(buckets) if buckets else DEFAULT_OTEL_BOUNDARIES
        total *= boundaries + 3  # boundaries+1 buckets (includes +Inf) + _sum + _count
    return total


def check_budget(defs: Dict[str, Any], budget: Optional[Dict[str, Any]], estimates: Dict[str, Optional[int]]) -> List[Finding]:
    budget = budget or {}
    defaults = budget.get("defaults") or {}
    per_metric = int(defaults.get("max_series_per_metric", 1000))
    per_service = int(defaults.get("max_series_per_service", 10000))
    exceptions = budget.get("exceptions") or {}
    out: List[Finding] = []
    total = 0
    for name, est in estimates.items():
        if est is None:
            continue
        total += est
        limit = per_metric
        if name in exceptions and isinstance(exceptions[name], dict):
            limit = int(exceptions[name].get("max_series", per_metric))
        if est > limit:
            out.append(Finding(ERROR, "CST-04", name,
                               f"~{est:,} estimated series above the budget of {limit:,} per metric; "
                               "reduce attributes/buckets/instances or record a justified exception in budget.yaml"))
    service = defs.get("service") or "service"
    if total > per_service:
        out.append(Finding(ERROR, "CST-04", str(service),
                           f"~{total:,} estimated series in the service, above the budget of {per_service:,}"))
    return out


# --------------------------------------------------------------------------- definitions mode


def lint_definitions(defs: Dict[str, Any], catalog: Optional[Dict[str, Any]],
                     budget: Optional[Dict[str, Any]], target_override: Optional[str] = None,
                     requirements: Optional[Requirements] = None) -> List[Finding]:
    findings: List[Finding] = []
    target = (target_override or defs.get("target") or "otel").lower()
    if target not in ("otel", "prometheus"):
        findings.append(Finding(ERROR, "CONFIG", "target", f"invalid target: {target} (use otel or prometheus)"))
        target = "otel"
    instances = defs.get("instances") or 1
    metrics = defs.get("metrics") or []
    if not isinstance(metrics, list) or not metrics:
        return findings + [Finding(ERROR, "CONFIG", "metrics", "no metric defined ('metrics' list)")]
    seen = set()
    estimates: Dict[str, Optional[int]] = {}
    for m in metrics:
        name = str(m.get("name") or "")
        if not name:
            findings.append(Finding(ERROR, "CONFIG", "metrics", "metric without 'name'"))
            continue
        if name in seen:
            findings.append(Finding(ERROR, "CONFIG", name, "metric defined twice"))
        seen.add(name)
        mtype = str(m.get("type") or "").lower()
        if mtype not in VALID_TYPES:
            findings.append(Finding(ERROR, "TYPE", name, f"invalid type '{mtype}'; use {sorted(VALID_TYPES)}"))
        unit = m.get("unit")
        unit = None if unit is None else str(unit)
        findings += check_name(name, mtype, unit, target)
        findings += check_unit(name, unit)
        findings += check_buckets(name, mtype, unit, m.get("buckets"))
        attrs = m.get("attributes") or {}
        if not isinstance(attrs, dict):
            findings.append(Finding(ERROR, "CONFIG", name, "'attributes' must be a map attribute → cardinality"))
            attrs = {}
        findings += check_attributes(name, attrs, catalog)
        if requirements and requirements.rule(name):
            findings += [f for f in requirements.check(Metric(name, mtype, target, "", unit, list(attrs)))
                         if f.code == "ATR-05"]
        if not m.get("description"):
            findings.append(Finding(WARNING, "DESCRIPTION", name, "no description (it shows in the backend and helps whoever queries it)"))
        estimates[name] = estimate_series(mtype, attrs, int(m.get("instances") or instances), m.get("buckets"))
    findings += check_budget(defs, budget, estimates)
    return findings


# --------------------------------------------------------------------------- scan mode

SOURCE_EXT = {".py", ".go", ".java", ".kt", ".kts", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".cs"}
SKIP_DIRS = {".git", "node_modules", "vendor", ".venv", "venv", "build", "dist", "target", "bin", "obj", "__pycache__"}

_PATTERNS = [
    # Python: meter.create_histogram("name", unit="s", ...)
    (re.compile(r"create_(counter|up_down_counter|histogram|gauge|observable_counter|observable_up_down_counter|observable_gauge)\(\s*[\"']([^\"']+)[\"']"),
     {"counter": "counter", "up_down_counter": "updowncounter", "histogram": "histogram", "gauge": "gauge",
      "observable_counter": "counter", "observable_up_down_counter": "updowncounter", "observable_gauge": "gauge"}),
    # Go: meter.Float64Histogram("name", metric.WithUnit("s"))
    (re.compile(r"(?:Int64|Float64)(Counter|UpDownCounter|Histogram|Gauge|ObservableCounter|ObservableUpDownCounter|ObservableGauge)\(\s*\"([^\"]+)\""),
     {"Counter": "counter", "UpDownCounter": "updowncounter", "Histogram": "histogram", "Gauge": "gauge",
      "ObservableCounter": "counter", "ObservableUpDownCounter": "updowncounter", "ObservableGauge": "gauge"}),
    # Java/Kotlin: meter.histogramBuilder("name").setUnit("s")
    (re.compile(r"(counter|upDownCounter|histogram|gauge)Builder\(\s*\"([^\"]+)\""),
     {"counter": "counter", "upDownCounter": "updowncounter", "histogram": "histogram", "gauge": "gauge"}),
    # JS/TS: meter.createHistogram('name', { unit: 's' })
    (re.compile(r"create(Counter|UpDownCounter|Histogram|Gauge|ObservableCounter|ObservableUpDownCounter|ObservableGauge)\(\s*[\"'`]([^\"'`]+)[\"'`]"),
     {"Counter": "counter", "UpDownCounter": "updowncounter", "Histogram": "histogram", "Gauge": "gauge",
      "ObservableCounter": "counter", "ObservableUpDownCounter": "updowncounter", "ObservableGauge": "gauge"}),
    # .NET: meter.CreateHistogram<double>("name", unit: "s")
    (re.compile(r"Create(Counter|UpDownCounter|Histogram|Gauge|ObservableCounter|ObservableUpDownCounter|ObservableGauge)<\w+>\(\s*\"([^\"]+)\""),
     {"Counter": "counter", "UpDownCounter": "updowncounter", "Histogram": "histogram", "Gauge": "gauge",
      "ObservableCounter": "counter", "ObservableUpDownCounter": "updowncounter", "ObservableGauge": "gauge"}),
]
_UNIT = re.compile(r"(?:unit\s*[=:]\s*|WithUnit\(\s*|setUnit\(\s*|with_unit\(\s*)[\"'`]([^\"'`]*)[\"'`]")
_BUCKET_HINT = re.compile(r"bucket|Bucket|boundaries|Boundaries")


def _iter_sources(root: str) -> Iterable[str]:
    if os.path.isfile(root):
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            if os.path.splitext(f)[1] in SOURCE_EXT:
                yield os.path.join(dirpath, f)


def _call_extent(text: str, open_paren: int, max_len: int = 1500) -> int:
    """Index right after the ')' that closes the '(' at open_paren, plus any builder chaining
    (.setUnit(...).build(), .with_unit(...)) that follows. Ignores parentheses inside strings."""
    def close_of(start: int) -> int:
        depth, quote, i = 0, None, start
        end = min(len(text), start + max_len)
        while i < end:
            ch = text[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "\"'`":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
        return end

    pos = close_of(open_paren)
    # builder-style chaining: ).setUnit("s").setExplicitBucketBoundariesAdvice(...).build()
    chain = re.compile(r"\s*\.\s*[A-Za-z_]\w*\s*(?=\()")
    while True:
        m = chain.match(text, pos)
        if not m:
            return pos
        pos = close_of(m.end())


# Prometheus clients (the name follows the Prometheus convention; labels are visible in the code)
_PROM_GO = re.compile(r"\b(?:promauto|prometheus)\.New(Counter|Gauge|Histogram|Summary)(Vec)?\s*\(")
_PROM_PY = re.compile(r"(?<![\w.])(Counter|Gauge|Histogram|Summary)\(\s*[\"']([^\"']+)[\"']")
_PROM_JS = re.compile(r"new\s+(?:\w+\.)?(Counter|Gauge|Histogram|Summary)\s*\(\s*\{")
_PROM_JAVA = re.compile(r"\b(Counter|Gauge|Histogram|Summary)\.build\(\s*\)")
_QUOTED = re.compile(r"[\"'`]([^\"'`]+)[\"'`]")


def _labels_from(snippet: str, pattern: str) -> List[str]:
    m = re.search(pattern, snippet, re.S)
    return _QUOTED.findall(m.group(1)) if m else []


def check_prometheus_client(name: str, kind: str) -> List[Finding]:
    mtype = {"Counter": "counter", "Gauge": "gauge", "Histogram": "histogram", "Summary": "summary"}[kind]
    out = check_name(name, mtype, None, "prometheus")
    if kind == "Summary":
        out.append(Finding(WARNING, "MET-04", name,
                           "Summary does not aggregate across instances and fixes the percentiles; use a Histogram (in seconds)"))
    return out


def _scan_prometheus(text: str) -> List[tuple]:
    """Returns (position, name, type, labels, complete) for Prometheus client metrics."""
    found = []
    for m in _PROM_GO.finditer(text):
        snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
        nm = re.search(r"Name:\s*\"([^\"]+)\"", snippet)
        if nm:
            labels = _labels_from(snippet, r"\[\]string\s*\{([^}]*)\}") if m.group(2) else []
            # a Vec always has labels: none read means they come from a variable
            found.append((m.start(), nm.group(1), m.group(1), labels, bool(labels) or not m.group(2)))
    if "prometheus_client" in text:
        for m in _PROM_PY.finditer(text):
            snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
            labels = _labels_from(snippet, r"labelnames\s*=\s*[\[(]([^\])]*)[\])]") or \
                _labels_from(snippet, r"^[^,]+,[^,\[]+,\s*[\[(]([^\])]*)[\])]")
            opaque = not labels and re.search(r"labelnames\s*=\s*(?![\[(]\s*[\])])", snippet)
            found.append((m.start(), m.group(2), m.group(1), labels, not opaque))
    if "prom-client" in text:
        for m in _PROM_JS.finditer(text):
            snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
            nm = re.search(r"name\s*:\s*[\"'`]([^\"'`]+)[\"'`]", snippet)
            if nm:
                labels = _labels_from(snippet, r"labelNames\s*:\s*\[([^\]]*)\]")
                opaque = not labels and re.search(r"labelNames\b(?!\s*:\s*\[\s*\])", snippet)
                found.append((m.start(), nm.group(1), m.group(1), labels, not opaque))
    if "io.prometheus" in text:
        for m in _PROM_JAVA.finditer(text):
            snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
            nm = re.search(r"\.name\(\s*\"([^\"]+)\"", snippet)
            if nm:
                labels = _labels_from(snippet, r"\.labelNames\(([^)]*)\)")
                found.append((m.start(), nm.group(1), m.group(1), labels, bool(labels) or ".labelNames(" not in snippet))
    return found


# Micrometer (Spring Boot, Quarkus, Micronaut). Lowercase dotted names; the Prometheus registry
# converts "." → "_" and adds _total / _seconds by itself.
_MM_BUILDER = re.compile(r"\b(Counter|Timer|DistributionSummary|Gauge|LongTaskTimer|FunctionCounter|FunctionTimer)"
                         r"\.builder\(\s*\"([^\"]+)\"")
_MM_REGISTRY = re.compile(r"\b\w+\.(counter|timer|summary|gauge|more\(\)\.longTaskTimer)\(\s*\"([^\"]+)\"")
_MM_ANNOTATION = re.compile(r"@(Timed|Counted)\(\s*(?:value\s*=\s*)?\"([^\"]+)\"")
_MM_OBSERVATION = re.compile(r"\bObservation\.(createNotStarted|start)\(\s*\"([^\"]+)\"")
_MM_OBSERVED = re.compile(r"@(Observed)\(\s*(?:name\s*=\s*)?\"([^\"]+)\"")
_MM_KIND = {"createNotStarted": "Timer", "start": "Timer", "Observed": "Timer",
            "counter": "Counter", "timer": "Timer", "summary": "DistributionSummary", "gauge": "Gauge",
            "more().longTaskTimer": "LongTaskTimer", "Timed": "Timer", "Counted": "Counter"}
_MM_DISTRIBUTION = {"Timer", "DistributionSummary"}
_MM_HISTOGRAM_INLINE = re.compile(r"publishPercentileHistogram\(\s*(?:true)?\s*\)|histogram\s*=\s*true|"
                                  r"serviceLevelObjectives\(|\.sla\(")
_MM_CLIENT_PERCENTILES = re.compile(r"publishPercentiles\(|percentiles\s*=\s*\{")
_MM_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
_MM_SUFFIX = re.compile(r"[._](total|count|seconds|second|secs|ms|millis|milliseconds|bytes|sum|max|bucket)$")
_STRING_LIT = re.compile(r"^\s*\"([^\"]*)\"\s*$")
_SPRING_CONFIG = re.compile(r"^application.*\.(ya?ml|properties)$")


def _split_args(s: str) -> List[str]:
    """Splits an argument list at level-0 commas (respects strings and parentheses)."""
    args, depth, quote, cur, i = [], 0, None, [], 0
    while i < len(s):
        ch = s[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    if "".join(cur).strip():
        args.append("".join(cur))
    return args


def _call_args(text: str, open_paren: int) -> List[str]:
    end = _call_extent(text, open_paren)
    # only the first call, without the chaining
    depth, i = 0, open_paren
    while i < end:
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                break
        i += 1
    return _split_args(text[open_paren + 1:i])


def _pair_keys(args: List[str]) -> Optional[List[str]]:
    """Keys of an alternating key, value list. None if any key is not a literal."""
    keys = []
    for k in args[0::2]:
        m = _STRING_LIT.match(k)
        if not m:
            return None
        keys.append(m.group(1))
    return keys


def _mm_tag_keys(snippet: str, extra_args: Optional[List[str]]) -> tuple:
    """(keys, complete). 'complete' = every tag was read as a literal."""
    keys: List[str] = []
    complete = True

    def from_args(args: List[str]) -> None:
        nonlocal complete
        if not args:
            return
        first = args[0].strip()
        if first.startswith(("Tags.of(", "Tags.empty(")) or first.startswith("listOf(Tag"):
            for m in re.finditer(r"Tags\.of\(", first):
                inner = _call_args(first, m.end() - 1)
                ks = _pair_keys(inner)
                if ks is None:
                    complete = False
                else:
                    keys.extend(ks)
            return
        ks = _pair_keys(args)
        if ks is None:
            complete = False
        else:
            keys.extend(ks)

    if extra_args is not None:
        from_args(extra_args)
    for m in re.finditer(r"\.tag\(\s*\"([^\"]+)\"", snippet):
        keys.append(m.group(1))
    for m in re.finditer(r"Tag\.of\(\s*\"([^\"]+)\"", snippet):
        keys.append(m.group(1))
    for m in re.finditer(r"\.tags\(", snippet):
        from_args(_call_args(snippet, m.end() - 1))
    for m in re.finditer(r"extraTags\s*=\s*\{([^}]*)\}", snippet):
        ks = _pair_keys(_split_args(m.group(1)))
        if ks is None:
            complete = False
        else:
            keys.extend(ks)
    if re.search(r"\.tag\(\s*[^\"\s]", snippet):
        complete = False
    return sorted(set(keys)), complete


def _spring_histogram_config(root: str) -> List[str]:
    """Prefixes with management.metrics.distribution.percentiles-histogram.<prefix>=true
    in application*.yml|properties. 'all' covers everything."""
    prefixes: List[str] = []
    start = root if os.path.isdir(root) else os.path.dirname(root)
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            if not _SPRING_CONFIG.match(f):
                continue
            try:
                with open(os.path.join(dirpath, f), encoding="utf-8", errors="replace") as fh:
                    lines = fh.read().splitlines()
            except OSError:
                continue
            for m in re.finditer(r"percentiles-histogram\.([\w.\-\[\]]+)\s*[=:]\s*true", "\n".join(lines)):
                prefixes.append(m.group(1).strip("[]"))
            for i, line in enumerate(lines):  # nested YAML
                if re.match(r"^\s*percentiles-histogram:\s*$", line):
                    indent = len(line) - len(line.lstrip())
                    for nxt in lines[i + 1:]:
                        if not nxt.strip() or nxt.lstrip().startswith("#"):
                            continue
                        if len(nxt) - len(nxt.lstrip()) <= indent:
                            break
                        km = re.match(r"^\s*[\"'\[]*([\w.\-]+)[\"'\]]*\s*:\s*true\b", nxt)
                        if km:
                            prefixes.append(km.group(1))
    return prefixes


def _histogram_configured(name: str, prefixes: List[str]) -> bool:
    return any(p == "all" or name == p or name.startswith(p + ".") for p in prefixes)


def check_micrometer(name: str, kind: str, has_histogram: bool,
                     client_percentiles: bool) -> List[Finding]:
    out: List[Finding] = []
    if not _MM_NAME.match(name):
        out.append(Finding(ERROR, "NAME", name,
                           "Micrometer uses lowercase dot-separated names (checkout.orders.created); "
                           "the registry converts to each backend's format"))
    elif "." not in name:
        out.append(Finding(WARNING, "NAME", name,
                           "no domain namespace; use domain.noun (e.g. checkout.orders.created)"))
    if _MM_SUFFIX.search(name):
        out.append(Finding(ERROR, "MET-05", name,
                           "unit/type suffix in the name; the Prometheus registry adds _total, _seconds, "
                           "_count, _sum, _max (avoids checkout_orders_total_total)"))
    if kind in _MM_DISTRIBUTION and not has_histogram:
        out.append(Finding(WARNING, "MET-10", name,
                           f"{kind} without a histogram: by default Micrometer only exports count, sum and max — without "
                           "_bucket there is no p95/p99 or latency SLO. Use .publishPercentileHistogram(), "
                           "@Timed(histogram = true) or management.metrics.distribution.percentiles-histogram."
                           f"{name}=true, and .serviceLevelObjectives(<SLO threshold>)"))
    if client_percentiles:
        out.append(Finding(WARNING, "MET-04", name,
                           "percentiles computed in the application (publishPercentiles/percentiles) do not aggregate "
                           "across instances; prefer the histogram"))
    return out


def _scan_micrometer(text: str) -> List[tuple]:
    """Returns (position, name, type, tag keys, complete, has_histogram, client_percentiles)."""
    if "io.micrometer" not in text:
        return []
    found = []
    for regex, registry in ((_MM_BUILDER, False), (_MM_REGISTRY, True), (_MM_ANNOTATION, False),
                            (_MM_OBSERVATION, False), (_MM_OBSERVED, False)):
        for m in regex.finditer(text):
            kind = m.group(1) if regex is _MM_BUILDER else _MM_KIND[m.group(1)]
            open_paren = text.rindex("(", m.start(), m.start(2))  # the '(' right before the name
            snippet = text[m.start(): _call_extent(text, open_paren)]
            args = _call_args(text, open_paren)
            if registry and kind == "Gauge":
                # gauge(name, [tags,] object, function): only an explicit Tags.of(...) counts as tags
                tag_arg = args[1:2] if args[1:2] and args[1].strip().startswith("Tags.") else None
                keys, complete = _mm_tag_keys("", tag_arg)
                # gauge(name, tags, object): a variable that looks like tags is not readable
                complete = complete and (bool(tag_arg) or not re.search(r"[tT]ags?\b", args[1] if args[1:] else ""))
            elif regex is _MM_OBSERVATION:
                var = _assigned_variable(text, m.start())
                calls = snippet
                if var:
                    for use in re.finditer(rf"\b{re.escape(var)}\s*\.\s*lowCardinalityKeyValues?\(", text):
                        calls += text[use.start(): _call_extent(text, use.end() - 1)]
                # DefaultMeterObservationHandler adds "error" to every Observation timer
                keys = sorted(set(re.findall(r"lowCardinalityKeyValue\(\s*\"([^\"]+)\"", calls)) | {"error"})
                complete = not re.search(r"lowCardinalityKeyValues\(|lowCardinalityKeyValue\(\s*[^\"\s]|"
                                         r"observationConvention\(", calls)
            elif regex is _MM_OBSERVED:
                pairs = re.search(r"lowCardinalityKeyValues\s*=\s*\{([^}]*)\}", snippet)
                found_keys = _pair_keys(_split_args(pairs.group(1))) if pairs else []
                keys, complete = sorted(set(found_keys or []) | {"error"}), found_keys is not None
            else:
                keys, complete = _mm_tag_keys(snippet, args[1:] if registry else None)
            found.append((m.start(), m.group(2), kind, keys, complete,
                          bool(_MM_HISTOGRAM_INLINE.search(snippet)), bool(_MM_CLIENT_PERCENTILES.search(snippet))))
    return found


# Names and tags kept in constants: resolved before the scan, so MetricNames.ORDERS reads like a literal.
_CONSTANTS = [
    re.compile(r"\bString\s+(\w+)\s*=\s*\"([^\"\n]*)\"\s*;"),                                  # Java, C#
    re.compile(r"\bconst\s+val\s+(\w+)\s*(?::\s*String)?\s*=\s*\"([^\"\n]*)\""),              # Kotlin
    re.compile(r"\bconst\s+string\s+(\w+)\s*=\s*\"([^\"\n]*)\""),                             # C#
    re.compile(r"\bconst\s+(\w+)\s*(?:string|:\s*string)?\s*=\s*[\"'`]([^\"'`\n]*)[\"'`]"),    # Go, JS/TS
    re.compile(r"^([A-Z][A-Z0-9_]+)\s*(?::\s*\w+)?\s*=\s*[\"']([^\"'\n]*)[\"']", re.M),        # Python
]


def _constants(text: str) -> Dict[str, str]:
    return {m.group(1): m.group(2) for rx in _CONSTANTS for m in rx.finditer(text)}


def _inline_constants(text: str, shared: Dict[str, str]) -> str:
    """Replaces constants used as an argument or map key by their literal. Line numbers do not change."""
    known = {**shared, **_constants(text)}
    if not known:
        return text
    names = "|".join(sorted(map(re.escape, known), key=len, reverse=True))
    rx = re.compile(rf"(?<=[(,{{\[\s])(?:[A-Za-z_]\w*\.)*({names})(?=\s*[,)}}\]:])(?!\s*:=)")
    return rx.sub(lambda m: f'"{known[m.group(1)]}"', text)


def _assigned_variable(text: str, pos: int) -> Optional[str]:
    """Variable or field that receives the expression starting at pos."""
    head = re.split(r"[;{}]|\n\s*\n", text[max(0, pos - 300):pos])[-1]
    m = re.search(r"([A-Za-z_]\w*)\s*(?:,\s*\w+\s*)?(?::\s*[\w.<>\[\]]+\s*)?(?::=|=|:)\s*[\w.()\s]*$", head)
    return m.group(1) if m else None


_OTEL_KEYS = [
    re.compile(r"attribute\.\w+\(\s*\"([^\"]+)\""),                       # Go
    re.compile(r"Key(?:\.\w+)?\(\s*\"([^\"]+)\""),                        # Java/Kotlin AttributeKey.stringKey("k")
    re.compile(r"\.put\(\s*\"([^\"]+)\""),                                # Java AttributesBuilder
    re.compile(r"(?:new|KeyValuePair(?:<[^>]*>)?)\s*\(\s*\"([^\"]+)\""),  # .NET
    re.compile(r"[{,]\s*[\"']([^\"']+)[\"']\s*:"),                        # Python dict, JS object
    re.compile(r"[{,]\s*([A-Za-z_]\w*)\s*:(?!:)"),                        # JS object with bare keys
]


def _otel_tags(var: Optional[str], own: Tuple[str, str], sources: List[Tuple[str, str]]) -> Tuple[List[str], bool]:
    """(keys, complete) from the add/record calls on the instrument's variable: same file, else same language."""
    if not var:
        return [], False
    call = re.compile(rf"\b{re.escape(var)}\s*\.\s*(?:add|record|set|Add|Record|Set)\(")
    ext = os.path.splitext(own[0])[1]
    texts = [own[1]] if call.search(own[1]) else [t for p, t in sources if os.path.splitext(p)[1] == ext]
    keys, complete, used = set(), True, False
    for text in texts:
        for m in call.finditer(text):
            used = True
            args = _call_args(text, m.end() - 1)
            skip = 2 if ext == ".go" else 1        # Go: ctx, value, options
            extra = ",".join(args[skip:])
            if not extra.strip():
                continue
            found = {k for rx in _OTEL_KEYS for k in rx.findall(extra)}
            keys |= found
            # a variable, a spread or a helper brings keys the scan does not see
            opaque = re.search(r"\*\*|\.\.\.|semconv\.|\.toBuilder\(|\.merge\(", extra)
            if not found or opaque:
                complete = False
    return sorted(keys), complete and used


# Creation calls whose name is not a literal.
_UNRESOLVED_NAME = [
    ("otel", None, re.compile(r"\.create_(?:counter|up_down_counter|histogram|gauge|observable_\w+)\(\s*(?:name\s*=\s*)?([^\"'\s)][^,)\n]*)")),
    ("otel", None, re.compile(r"\.(?:Int64|Float64)(?:Observable)?(?:Counter|UpDownCounter|Histogram|Gauge)\(\s*([^\"`\s)][^,)\n]*)")),
    ("otel", "opentelemetry", re.compile(r"\.(?:counter|upDownCounter|histogram|gauge)Builder\(\s*([^\"\s)][^,)\n]*)")),
    ("otel", None, re.compile(r"\.[cC]reate(?:Observable)?(?:Counter|UpDownCounter|Histogram|Gauge)(?:<\w+>)?\(\s*([^\"'`\s)][^,)\n]*)")),
    ("micrometer", "io.micrometer", re.compile(r"\b(?:Counter|Timer|DistributionSummary|Gauge|LongTaskTimer|FunctionCounter|FunctionTimer)\.builder\(\s*([^\"\s)][^,)\n]*)")),
    ("micrometer", "io.micrometer", re.compile(r"\b\w*[rR]egistry\.(?:counter|timer|summary|gauge)\(\s*([^\"\s)][^,)\n]*)")),
    ("micrometer", "io.micrometer", re.compile(r"\bObservation\.(?:createNotStarted|start)\(\s*([^\"\s)][^,)\n]*)")),
    ("prometheus", None, re.compile(r"\bprometheus\.(?:Counter|Gauge|Histogram|Summary)Opts\s*\{[^}]*?\bName:\s*([^\"`\s][^,}\n]*)")),
    ("prometheus", "prometheus_client", re.compile(r"(?<![\w.])(?:Counter|Gauge|Histogram|Summary)\(\s*([^\"'\s)][^,)\n]*)")),
    ("prometheus", "io.prometheus", re.compile(r"\.build\(\s*\)\s*\.name\(\s*([^\"\s)][^,)\n]*)")),
]


def _unresolved(target: str, what: str) -> Finding:
    return Finding(WARNING, "UNRESOLVED", target, f"{what}; read the code and give the verdict by hand")


def scan_project(root: str, target: str = "otel", catalog: Optional[Dict[str, Any]] = None,
                 service: Optional[str] = None,
                 requirements: Optional[Requirements] = None) -> Tuple[List[Metric], List[Finding]]:
    """Inventory of every metric created in the code + findings."""
    base = root if os.path.isdir(root) else os.path.dirname(root)
    spring_histograms = _spring_histogram_config(root)
    raw: List[Tuple[str, str]] = []
    for path in _iter_sources(root):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                raw.append((path, fh.read()))
        except OSError:
            continue
    # constants of other files: only UPPER_CASE names with a single value in the project
    values: Dict[str, set] = {}
    for _, text in raw:
        for k, v in _constants(text).items():
            values.setdefault(k, set()).add(v)
    shared = {k: next(iter(v)) for k, v in values.items() if len(v) == 1 and re.match(r"^[A-Z][A-Z0-9_]+$", k)}
    sources = [(p, _inline_constants(t, shared)) for p, t in raw]

    # Global MeterFilter with DistributionStatisticConfig.builder().percentilesHistogram(true): there is no way to
    # know which metrics it applies to, so MET-10 becomes just a reminder to check.
    mm_filter = next((os.path.relpath(p, base) for p, t in sources
                      if "io.micrometer" in t and re.search(r"percentilesHistogram\(\s*true\s*\)", t)), None)
    metrics: List[Metric] = []
    findings: List[Finding] = []

    def add(metric: Metric, local: List[Finding]) -> None:
        for key in metric.tags:
            tag_findings = check_tag_key(metric.name, key, metric.client, catalog)
            if tag_findings:
                metric.nonstandard_tags.append(key)
            local = local + tag_findings
        local = local + check_service_prefix(metric.name, service)
        if not metric.tags_complete:
            local = local + [_unresolved(metric.name, "not every tag could be read from the code")]
        elif requirements:
            local = local + requirements.check(metric)
        for f in local:
            f.location = metric.location
        metric.codes = sorted({f.code for f in local})
        metrics.append(metric)
        findings.extend(local)

    for path, text in sources:
        def loc(pos: int) -> str:
            return f"{os.path.relpath(path, base)}:{text.count(chr(10), 0, pos) + 1}"

        for pattern, kinds in _PATTERNS:
            for match in pattern.finditer(text):
                name, mtype = match.group(2), kinds.get(match.group(1), "")
                snippet = text[match.start(): _call_extent(text, text.index("(", match.start()))]
                unit_match = _UNIT.search(snippet)
                unit = unit_match.group(1) if unit_match else None
                tags, complete = _otel_tags(_assigned_variable(text, match.start()), (path, text), sources)
                add(Metric(name, mtype, "otel", loc(match.start()), unit, tags, complete),
                    check_name(name, mtype, unit, target) + check_unit(name, unit) +
                    check_buckets(name, mtype, unit, None, has_bucket_hint=bool(_BUCKET_HINT.search(snippet))))
        for pos, name, kind, labels, complete in _scan_prometheus(text):
            add(Metric(name, kind.lower(), "prometheus", loc(pos), None, labels, complete),
                check_prometheus_client(name, kind))
        for pos, name, kind, keys, complete, inline_hist, client_pct in _scan_micrometer(text):
            has_hist = inline_hist or _histogram_configured(name, spring_histograms)
            local = check_micrometer(name, kind, has_hist, client_pct)
            if mm_filter:
                for f in local:
                    if f.code == "MET-10":
                        f.message += f" (there is a MeterFilter with percentilesHistogram(true) in {mm_filter}: check whether it covers this metric)"
            add(Metric(name, kind.lower(), "micrometer", loc(pos), None, keys, complete), local)
        for client, marker, rx in _UNRESOLVED_NAME:
            if marker and marker not in text:
                continue
            for m in rx.finditer(text):
                expr = " ".join(m.group(1).split())
                metric = Metric(f"<{expr}>", "?", client, loc(m.start()), None, [], False, codes=["UNRESOLVED"])
                f = _unresolved(metric.name, "metric name is not a literal")
                f.location = metric.location
                metrics.append(metric)
                findings.append(f)

    findings += _check_tag_sets(metrics) + _check_spellings(metrics)
    if requirements and not requirements.has_definitions and any(not requirements.rule(m.name) for m in metrics):
        findings.append(Finding(WARNING, "UNDECLARED", "observability/metrics.yaml",
                                "file not found: the required tags of the service's own metrics are unknown; create it "
                                "from templates/metrics.yaml, with the tags each metric must have"))
    return metrics, findings


def _check_tag_sets(metrics: List[Metric]) -> List[Finding]:
    out: List[Finding] = []
    by_name: Dict[str, List[Metric]] = {}
    for m in metrics:
        if m.client == "micrometer" and m.tags_complete:
            by_name.setdefault(m.name, []).append(m)
    for name, group in by_name.items():
        sets: Dict[tuple, str] = {}
        for m in group:
            sets.setdefault(tuple(m.tags), m.location)
        if len(sets) > 1:
            desc = "; ".join(f"{loc}: {{{', '.join(k) or '—'}}}" for k, loc in sets.items())
            out.append(Finding(ERROR, "MET-11", name,
                               "same metric registered with different tag sets — the Prometheus registry "
                               f"rejects or drops series. Use the same keys everywhere: {desc}",
                               group[0].location))
            for m in group:
                m.codes = sorted(set(m.codes) | {"MET-11"})
    return out


def _check_spellings(metrics: List[Metric]) -> List[Finding]:
    """The same concept written in more than one way in the project (paymentMethod × payment_method)."""
    out: List[Finding] = []
    groups: Dict[str, List[Tuple[Metric, str]]] = {}
    for m in metrics:
        for key in m.tags:
            groups.setdefault(snake(key).replace("_", ""), []).append((m, key))
    for uses in groups.values():
        per_client: Dict[str, set] = {}
        for m, key in uses:
            per_client.setdefault(m.client, set()).add(key)
        # payment.method in OTel and payment_method in Prometheus are the same key after translation
        if all(len(v) == 1 for v in per_client.values()) and len({k.replace(".", "_") for _, k in uses}) == 1:
            continue
        places: Dict[str, List[str]] = {}
        for m, key in uses:
            places.setdefault(key, []).append(f"{m.name} [{m.location}]")
            m.codes = sorted(set(m.codes) | {"ATR-03"})
            if key not in m.nonstandard_tags:
                m.nonstandard_tags.append(key)
        out.append(Finding(ERROR, "ATR-03", " × ".join(sorted(places)),
                           "same concept with different spellings; pick one and record it in attributes.yaml: " +
                           "; ".join(f"{k} in {', '.join(v)}" for k, v in sorted(places.items()))))
    return out


# --------------------------------------------------------------------------- exposition mode

_SAMPLE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{((?:[^\"{}]|\"(?:[^\"\\]|\\.)*\")*)\})?\s+(\S+)")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')
_NOT_AN_ERROR = {"", "none"}
# Metrics created by runtimes and libraries: their names and tags are not the team's choice. Without a rule in
# required-tags.yaml they are listed in the inventory as "library".
LIBRARY_PREFIXES = (
    "jvm_", "process_", "system_", "go_", "python_", "nodejs_", "v8js_", "dotnet_", "aspnetcore_", "kestrel_",
    "ruby_", "tomcat_", "jetty_", "undertow_", "reactor_", "netty_", "logback_", "log4j2_", "executor_", "disk_",
    "application_", "hikaricp_", "jdbc_", "hibernate_", "spring_", "kafka_", "rabbitmq_", "lettuce_", "redis_",
    "cache_", "resilience4j_", "http_", "rpc_", "grpc_", "db_", "messaging_", "gen_ai_", "feign_", "otel_",
    "otlp_", "promhttp_", "prometheus_", "scrape_", "tasks_", "r2dbc_", "mongodb_", "target_info", "threads_",
)
# a segment that is an identifier (number, UUID, long hash) or a query string
_RAW_PATH = re.compile(r"/(\d+|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}|[0-9a-fA-F]{16,})(?=/|$|\?)|\?")
_PATH_LABELS = {"uri", "http_url", "http_route", "url_template", "path", "route", "url"}
MAX_LABEL_VALUES = 100


@dataclass
class Family:
    type: str
    series: List[Dict[str, str]] = field(default_factory=list)


def parse_exposition(text: str) -> Dict[str, Family]:
    """Prometheus/OpenMetrics text format → one entry per metric, with _bucket/_count/_sum folded into the base."""
    types = dict(re.findall(r"^# TYPE (\S+) (\S+)", text, re.M))
    families: Dict[str, Family] = {}
    for line in text.splitlines():
        m = _SAMPLE.match(line) if line and not line.startswith("#") else None
        if not m:
            continue
        name = m.group(1)  # what comes after the value (timestamp, exemplar) is ignored
        for suffix in ("_bucket", "_count", "_sum", "_created", "_max"):
            base = name[: -len(suffix)]
            if name.endswith(suffix) and types.get(base) in ("histogram", "summary", "gaugehistogram"):
                name = base
                break
        labels = {k: v for k, v in _LABEL.findall(m.group(2) or "") if k not in ("le", "quantile")}
        kind = types.get(name) or types.get(re.sub(r"_total$", "", name)) or "untyped"
        family = families.setdefault(name, Family(kind))
        if labels not in family.series[-1:]:
            family.series.append(labels)
    return families


def lint_exposition(text: str, requirements: Requirements, catalog: Optional[Dict[str, Any]] = None,
                    scrape_labels: Optional[List[str]] = None, service: Optional[str] = None,
                    source: str = "exposition") -> Tuple[List[Metric], List[Finding]]:
    metrics: List[Metric] = []
    findings: List[Finding] = []
    families = parse_exposition(text)
    # tags present in every series of every metric come from the resource or from common tags: checked once
    everywhere = [set(x) for n, fam in families.items() for x in fam.series if n != "target_info"]
    shared = set.intersection(*everywhere) if everywhere else set()
    for key in sorted(shared):
        for f in check_tag_key("every metric", key, "prometheus", catalog):
            f.location = source
            findings.append(f)
    for name, family in families.items():
        every = set.intersection(*(set(x) for x in family.series))
        some = set.union(*(set(x) for x in family.series))
        values = {k: {x[k] for x in family.series if k in x} for k in some}
        empty = {k for k in every if values[k] == {""}}
        metric = Metric(name, family.type, "prometheus", source, None, sorted(every - empty))
        rule = requirements.rule(name)
        library = name.startswith(LIBRARY_PREFIXES) and base_name(name) not in requirements.declared
        local: List[Finding] = []
        # "none" is how Micrometer says "there was no error": it does not prove the error case works
        seen = {k for k in some if not (snake(k) in ("error", "exception", "error_type")
                                        and {v.lower() for v in values[k]} <= _NOT_AN_ERROR)}
        if rule or not library:
            metric.tags = [t for t in metric.tags if t in seen] if not rule else metric.tags
            probe = Metric(name, metric.type, metric.client, source, None, [t for t in metric.tags if t in seen])
            local += requirements.check(probe, seen, shared)
            metric.missing_tags = probe.missing_tags
        if not library:
            local += check_name(name, family.type if family.type == "counter" else "", None, "prometheus")
            local += check_service_prefix(name, service)
            for key in sorted(some - shared):
                tag_findings = check_tag_key(name, key, "prometheus", catalog)
                if tag_findings:
                    metric.nonstandard_tags.append(key)
                local += tag_findings
        for key in sorted(some):
            target = f"{name} → {key}"
            raw = sorted(v for v in values[key] if _RAW_PATH.search(v)) if snake(key) in _PATH_LABELS else []
            entry = None if library else catalog_entry(catalog, key)
            allowed = entry.get("values") if entry else None
            if raw:
                local.append(Finding(ERROR, "ATR-01", target, f"raw path in the value ({raw[0]}); use the route template"))
            elif len(values[key]) > MAX_LABEL_VALUES:
                local.append(Finding(WARNING, "MET-01", target, f"{len(values[key])} distinct values already"))
            if isinstance(allowed, list):
                extra = sorted(values[key] - {str(v) for v in allowed} - {""})
                if extra:
                    local.append(Finding(WARNING, "ATR-03", target, f"values outside the catalog: {', '.join(extra[:5])}"))
        for f in local:
            f.location = source
        metric.codes = sorted({f.code for f in local}) or (["library"] if library and not rule else [])
        metrics.append(metric)
        findings += local
    known = {k for x in (families["target_info"].series if "target_info" in families else []) for k in x}
    known |= set(scrape_labels or []) | shared
    exported = {base_name(n) for n in families}
    for base, name in requirements.names.items():
        if families and not any(e == base or e.startswith(base + "_") for e in exported):
            findings.append(Finding(WARNING, "UNRESOLVED", name,
                                    "declared in metrics.yaml but not exported; exercise the operation or remove it", source))
    for option in requirements.common:
        if families and not requirements.has(option, known):
            shown = option.split("|")[0]
            if scrape_labels is None:
                findings.append(Finding(WARNING, "UNRESOLVED", f"every metric → {shown}",
                                        "not in the endpoint nor in target_info; if the scrape config adds it, pass "
                                        "--scrape-labels, otherwise it is missing", source))
            else:
                findings.append(Finding(ERROR, "ATR-05", f"every metric → {shown}",
                                        "required tag missing: neither a resource attribute, a common tag nor a scrape "
                                        "label; without it services, environments or deploys mix", source))
    return metrics, findings


def read_exposition(source: str) -> str:
    if re.match(r"^https?://", source):
        from urllib.request import Request, urlopen
        with urlopen(Request(source, headers={"Accept": "text/plain"}), timeout=10) as resp:
            return resp.read().decode("utf-8", errors="replace")
    with open(source, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def scan(root: str, target: str) -> List[Finding]:
    return scan_project(root, target)[1]


def inventory_table(metrics: List[Metric]) -> str:
    """Markdown, ready for the 'Metric and tag inventory' section of the audit report."""
    rows = ["| Metric | Type | Unit | Client | Tags present | Missing tags | Non-standard tags | Where | Verdict |",
            "|---|---|---|---|---|---|---|---|---|"]
    for m in sorted(metrics, key=lambda x: (x.name, x.location)):
        tags = ", ".join(f"`{t}`" for t in m.tags) or "—"
        if not m.tags_complete:
            tags += " (incomplete)"
        bad = ", ".join(f"`{t}`" for t in m.nonstandard_tags) or "—"
        missing = ", ".join(f"`{t}`" for t in m.missing_tags) or "—"
        rows.append(f"| `{m.name}` | {m.type} | {m.unit or '—'} | {m.client} | {tags} | {missing} | {bad} | `{m.location}` | {m.verdict} |")
    return "\n".join(rows)


# --------------------------------------------------------------------------- CLI


def _load_file(path: Optional[str]) -> Optional[Any]:
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return obs_yaml.load(fh.read())


DEFAULT_REQUIRED_TAGS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                     "templates", "required-tags.yaml")


def find_project_file(start: str, filename: str) -> Optional[str]:
    """Nearest observability/<filename>, from the scanned folder up to the repository root."""
    folder = os.path.abspath(start if os.path.isdir(start) else os.path.dirname(start) or ".")
    while True:
        candidate = os.path.join(folder, "observability", filename)
        if os.path.exists(candidate):
            return candidate
        parent = os.path.dirname(folder)
        if os.path.exists(os.path.join(folder, ".git")) or parent == folder:
            return None
        folder = parent


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Metrics linter (observability skill).")
    ap.add_argument("definitions", nargs="?", help="definitions file (observability/metrics.yaml)")
    ap.add_argument("--attributes", help="catalog (default: attributes.yaml next to the definitions; with --scan, "
                                         "the nearest observability/attributes.yaml)")
    ap.add_argument("--budget", help="budget (default: budget.yaml next to the definitions)")
    ap.add_argument("--target", choices=["otel", "prometheus"], help="overrides the definitions' 'target'")
    ap.add_argument("--scan", metavar="PATH", help="scans source code instead of reading definitions")
    ap.add_argument("--inventory", action="store_true", help="with --scan or --exposition: one row per metric, including the ones that are ok")
    ap.add_argument("--exposition", metavar="FILE|URL", help="validates what the application exports (/metrics, /actuator/prometheus)")
    ap.add_argument("--scrape-labels", help="labels added by the scrape config, comma-separated (job,env)")
    ap.add_argument("--required-tags", help="required tags (default: observability/required-tags.yaml, else the skill's template)")
    ap.add_argument("--service", help="with --scan: service name, to flag it as a metric prefix")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)

    if not args.definitions and not args.scan and not args.exposition:
        ap.error("give the definitions file, --scan PATH or --exposition FILE|URL")
    if args.inventory and not (args.scan or args.exposition):
        ap.error("--inventory needs --scan PATH or --exposition FILE|URL")
    if args.scan and not os.path.exists(args.scan):
        ap.error(f"--scan: {args.scan} does not exist")

    findings: List[Finding] = []
    metrics: List[Metric] = []
    start = args.scan or os.getcwd()
    try:
        doc = _load_file(args.attributes or find_project_file(start, "attributes.yaml"))
        project_catalog = doc.get("attributes") if isinstance(doc, dict) else None
        rules = _load_file(args.required_tags or find_project_file(start, "required-tags.yaml") or DEFAULT_REQUIRED_TAGS)
        requirements = Requirements(rules, _load_file(args.definitions or find_project_file(start, "metrics.yaml")))
    except (obs_yaml.YamlError, ValueError) as e:
        print(f"ERROR   CONFIG       invalid YAML: {e}", file=sys.stderr)
        return 1
    if args.scan:
        found, scanned = scan_project(args.scan, args.target or "otel", project_catalog, args.service, requirements)
        metrics += found
        findings += scanned
        if not args.exposition:
            findings.append(Finding(WARNING, "UNRESOLVED", "library metrics and common tags",
                                    "metrics created by libraries (HTTP server, Feign, JDBC…) and the service, environment "
                                    "and version tags do not show in the code; run --exposition against /metrics"))
    if args.exposition:
        try:
            text = read_exposition(args.exposition)
        except OSError as e:
            print(f"ERROR   CONFIG       --exposition {args.exposition}: {e}", file=sys.stderr)
            return 1
        labels = [x.strip() for x in args.scrape_labels.split(",") if x.strip()] if args.scrape_labels is not None else None
        found, exported = lint_exposition(text, requirements, project_catalog, labels, args.service)
        if not found:
            print(f"ERROR   CONFIG       --exposition {args.exposition}: no metric found (is it the Prometheus text format?)",
                  file=sys.stderr)
            return 1
        metrics += found
        findings += exported
    if args.definitions:
        try:
            defs = _load_file(args.definitions)
        except obs_yaml.YamlError as e:
            print(f"ERROR   CONFIG       {args.definitions}: invalid YAML: {e}", file=sys.stderr)
            return 1
        if not isinstance(defs, dict):
            print(f"ERROR   CONFIG       {args.definitions}: empty file or not a map", file=sys.stderr)
            return 1
        base = os.path.dirname(os.path.abspath(args.definitions))
        attrs_doc = _load_file(args.attributes or os.path.join(base, "attributes.yaml"))
        catalog = attrs_doc.get("attributes") if isinstance(attrs_doc, dict) else None
        budget = _load_file(args.budget or os.path.join(base, "budget.yaml"))
        findings += lint_definitions(defs, catalog, budget if isinstance(budget, dict) else None, args.target, requirements)

    findings.sort(key=lambda f: (f.severity != ERROR, f.code, f.target))
    errors = sum(1 for f in findings if f.severity == ERROR)
    warnings = len(findings) - errors
    if args.format == "json":
        doc = {"errors": errors, "warnings": warnings, "findings": [asdict(f) for f in findings]}
        if args.inventory:
            doc["inventory"] = [{**asdict(m), "verdict": m.verdict} for m in metrics]
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        if args.inventory:
            print(inventory_table(metrics) + "\n")
        for f in findings:
            print(f.text())
        if args.scan or args.exposition:
            print(f"\n{len(metrics)} metric(s) found" +
                  ("" if metrics else " — nothing was validated; check the path and the languages covered"))
        print(f"\n{errors} error(s), {warnings} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
