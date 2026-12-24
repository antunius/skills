#!/usr/bin/env python3
"""Metrics linter for the observability skill — no external dependencies.

Two modes:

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
    codes: List[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        problems = [c for c in self.codes if c != "UNRESOLVED"]
        if problems:
            return ", ".join(problems)
        return "check by hand" if "UNRESOLVED" in self.codes else "ok"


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
                     budget: Optional[Dict[str, Any]], target_override: Optional[str] = None) -> List[Finding]:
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
                keys = sorted(set(re.findall(r"lowCardinalityKeyValue\(\s*\"([^\"]+)\"", calls)))
                complete = not re.search(r"lowCardinalityKeyValues\(|lowCardinalityKeyValue\(\s*[^\"\s]|"
                                         r"observationConvention\(", calls)
            elif regex is _MM_OBSERVED:
                pairs = re.search(r"lowCardinalityKeyValues\s*=\s*\{([^}]*)\}", snippet)
                found_keys = _pair_keys(_split_args(pairs.group(1))) if pairs else []
                keys, complete = sorted(set(found_keys or [])), found_keys is not None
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
                 service: Optional[str] = None) -> Tuple[List[Metric], List[Finding]]:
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


def scan(root: str, target: str) -> List[Finding]:
    return scan_project(root, target)[1]


def inventory_table(metrics: List[Metric]) -> str:
    """Markdown, ready for the 'Metric and tag inventory' section of the audit report."""
    rows = ["| Metric | Type | Unit | Client | Tags present | Non-standard tags | Where | Verdict |",
            "|---|---|---|---|---|---|---|---|"]
    for m in sorted(metrics, key=lambda x: (x.name, x.location)):
        tags = ", ".join(f"`{t}`" for t in m.tags) or "—"
        if not m.tags_complete:
            tags += " (incomplete)"
        bad = ", ".join(f"`{t}`" for t in m.nonstandard_tags) or "—"
        rows.append(f"| `{m.name}` | {m.type} | {m.unit or '—'} | {m.client} | {tags} | {bad} | `{m.location}` | {m.verdict} |")
    return "\n".join(rows)


# --------------------------------------------------------------------------- CLI


def _load_file(path: Optional[str]) -> Optional[Any]:
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return obs_yaml.load(fh.read())


def find_catalog(start: str) -> Optional[str]:
    """Nearest observability/attributes.yaml, from the scanned folder up to the repository root."""
    folder = os.path.abspath(start if os.path.isdir(start) else os.path.dirname(start) or ".")
    while True:
        candidate = os.path.join(folder, "observability", "attributes.yaml")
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
    ap.add_argument("--inventory", action="store_true", help="with --scan: one row per metric, including the ones that are ok")
    ap.add_argument("--service", help="with --scan: service name, to flag it as a metric prefix")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)

    if not args.definitions and not args.scan:
        ap.error("give the definitions file or --scan PATH")

    if args.inventory and not args.scan:
        ap.error("--inventory needs --scan PATH")
    if args.scan and not os.path.exists(args.scan):
        ap.error(f"--scan: {args.scan} does not exist")

    findings: List[Finding] = []
    metrics: List[Metric] = []
    if args.scan:
        try:
            doc = _load_file(args.attributes or find_catalog(args.scan))
        except obs_yaml.YamlError as e:
            print(f"ERROR   CONFIG       attributes catalog: invalid YAML: {e}", file=sys.stderr)
            return 1
        metrics, scanned = scan_project(args.scan, args.target or "otel",
                                        doc.get("attributes") if isinstance(doc, dict) else None, args.service)
        findings += scanned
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
        findings += lint_definitions(defs, catalog, budget if isinstance(budget, dict) else None, args.target)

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
        if args.scan:
            print(f"\n{len(metrics)} metric(s) found in the code" +
                  ("" if metrics else " — nothing was validated; check the path and the languages covered"))
        print(f"\n{errors} error(s), {warnings} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
