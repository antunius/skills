#!/usr/bin/env python3
"""Lint de métricas para a skill observability — sem dependências externas.

Dois modos:

  1. Definições (recomendado):
       python lint_metrics.py observability/metrics.yaml [--attributes A] [--budget B] [--format json]
     Valida nomes, unidades, tipos, buckets, atributos (alta cardinalidade, catálogo) e estima séries
     contra o orçamento. O catálogo (attributes.yaml) e o orçamento (budget.yaml) são procurados na mesma
     pasta do arquivo de definições quando não informados.

  2. Varredura heurística de código:
       python lint_metrics.py --scan src/ [--target otel|prometheus]
     Procura criação de instrumentos OTel (Python, Go, Java/Kotlin, JS/TS, .NET) e de clientes Prometheus
     (client_golang, prometheus_client, prom-client, simpleclient) e valida nome, unidade, buckets, Summary
     e labels visíveis no código. Não estima cardinalidade — use o modo 1 para isso.

Saída: uma linha por achado (SEVERIDADE CÓDIGO alvo: mensagem). Códigos com prefixo MET/ATR/CST são IDs de
references/anti-patterns.md. Código de saída 1 se houver erro, 0 caso contrário (avisos não falham).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, asdict
from typing import Any, Dict, Iterable, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import obs_yaml  # noqa: E402

ERROR, WARNING = "ERROR", "WARNING"

VALID_TYPES = {"counter", "updowncounter", "gauge", "histogram"}
OTEL_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
PROM_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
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
# atributos legítimos em métrica que casariam o padrão acima
LOW_CARDINALITY_ALLOWLIST = {
    "http.route", "url.scheme", "url.template", "server.address", "server.port",
    "http.request.method", "network.protocol.version", "user_agent.name",
}
DEFAULT_OTEL_BOUNDARIES = 15  # SDK OTel: [0,5,10,25,50,75,100,250,500,750,1000,2500,5000,7500,10000]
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


# --------------------------------------------------------------------------- checagens


def check_name(name: str, mtype: str, unit: Optional[str], target: str) -> List[Finding]:
    out: List[Finding] = []
    if target == "otel":
        if not OTEL_NAME.match(name):
            out.append(Finding(ERROR, "NAME", name,
                               "nome fora da convenção OTel: minúsculas, separado por ponto, "
                               "formato namespace.substantivo (ex.: checkout.orders.created)"))
        if UNIT_IN_NAME.search(name):
            out.append(Finding(ERROR, "MET-05", name,
                               "unidade ou _total no nome; com SDK OTel a unidade vai no metadado e o exporter "
                               "Prometheus acrescenta os sufixos (evita checkout_orders_total_total)"))
    else:
        if not PROM_NAME.match(name):
            out.append(Finding(ERROR, "NAME", name, "nome inválido para Prometheus ([a-zA-Z_:][a-zA-Z0-9_:]*)"))
        if mtype == "counter" and not name.endswith("_total"):
            out.append(Finding(WARNING, "MET-08", name, "counter Prometheus deve terminar em _total"))
        if PROM_NON_BASE_UNIT.search(name):
            out.append(Finding(WARNING, "MET-09", name,
                               "unidade fora da base no nome (ms, milliseconds, kb…); Prometheus usa unidades base: "
                               "_seconds, _bytes"))
        elif unit == "s" and not name.endswith(("_seconds", "_seconds_total")) and mtype != "gauge":
            out.append(Finding(WARNING, "MET-09", name, "métrica em segundos deve ter o sufixo _seconds"))
    return out


def check_unit(name: str, unit: Optional[str]) -> List[Finding]:
    if unit is None or str(unit).strip() == "":
        return [Finding(ERROR, "UNIT", name, "unidade ausente; use UCUM: s, ms, By, 1, {request}, {order}…")]
    u = str(unit).strip()
    if u.lower() in NON_UCUM_UNITS:
        return [Finding(ERROR, "UNIT", name, f"unidade '{u}' não é UCUM; use '{NON_UCUM_UNITS[u.lower()]}'")]
    return []


def check_buckets(name: str, mtype: str, unit: Optional[str], buckets: Optional[List[float]],
                  has_bucket_hint: bool = False) -> List[Finding]:
    if mtype != "histogram":
        return []
    out: List[Finding] = []
    if not buckets:
        if unit == "s" and not has_bucket_hint:
            out.append(Finding(WARNING, "MET-02", name,
                               "histograma em segundos sem buckets explícitos: os buckets padrão do SDK OTel são "
                               "para milissegundos (0…10000) — defina [0.005 … 10] via advice ou View"))
        return out
    try:
        values = [float(b) for b in buckets]
    except (TypeError, ValueError):
        return [Finding(ERROR, "BUCKETS", name, "buckets precisam ser números")]
    if values != sorted(values):
        out.append(Finding(ERROR, "BUCKETS", name, "buckets precisam estar em ordem crescente"))
    if unit == "s" and max(values) > 100:
        out.append(Finding(ERROR, "MET-02", name,
                           f"buckets parecem milissegundos (máx. {max(values):g}) com unidade 's'"))
    if unit == "ms" and max(values) < 1:
        out.append(Finding(WARNING, "MET-02", name,
                           f"buckets parecem segundos (máx. {max(values):g}) com unidade 'ms'"))
    if len(values) > MAX_BUCKETS:
        out.append(Finding(WARNING, "CST-02", name,
                           f"{len(values)} buckets; cada bucket é uma série — use ~10–15 alinhados ao SLO "
                           "ou histograma exponencial"))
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
            out.append(Finding(ERROR, code, target, "atributo ilimitado em métrica; vai para span/log"))
            continue
        if attr == "error.type" and isinstance(card, (int, float)) and card > MAX_ERROR_TYPE_VALUES:
            out.append(Finding(ERROR, "ATR-02", target,
                               f"error.type com {int(card)} valores; use lista fechada (status, classe, timeout, _OTHER)"))
        if attr not in LOW_CARDINALITY_ALLOWLIST and HIGH_CARDINALITY.search(attr):
            allowed = entry and "metric" in (entry.get("allowed_in") or [])
            if not allowed:
                out.append(Finding(ERROR, "MET-01", target,
                                   "nome sugere alta cardinalidade (id, user, email, url, path…); "
                                   "use uma versão limitada (ex.: tenant.tier) e deixe o identificador no span"))
                continue
        if catalog is not None:
            if entry is None:
                out.append(Finding(WARNING, "ATR-03", target,
                                   "atributo fora do catálogo attributes.yaml; acrescente (nome, valores, onde pode ir)"))
                continue
            allowed_in = entry.get("allowed_in") or []
            if "metric" not in allowed_in:
                out.append(Finding(ERROR, "MET-01", target,
                                   f"o catálogo não permite este atributo em métricas (allowed_in: {allowed_in})"))
            values = entry.get("values")
            if isinstance(values, list) and isinstance(card, (int, float)) and card > len(values):
                out.append(Finding(WARNING, "ATR-03", target,
                                   f"cardinalidade declarada ({int(card)}) maior que os valores do catálogo ({len(values)})"))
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
        total *= boundaries + 3  # boundaries+1 buckets (inclui +Inf) + _sum + _count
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
                               f"~{est:,} séries estimadas acima do orçamento de {limit:,} por métrica; "
                               "reduza atributos/buckets/instâncias ou registre exceção justificada em budget.yaml"))
    service = defs.get("service") or "serviço"
    if total > per_service:
        out.append(Finding(ERROR, "CST-04", str(service),
                           f"~{total:,} séries estimadas no serviço, acima do orçamento de {per_service:,}"))
    return out


# --------------------------------------------------------------------------- modo definições


def lint_definitions(defs: Dict[str, Any], catalog: Optional[Dict[str, Any]],
                     budget: Optional[Dict[str, Any]], target_override: Optional[str] = None) -> List[Finding]:
    findings: List[Finding] = []
    target = (target_override or defs.get("target") or "otel").lower()
    if target not in ("otel", "prometheus"):
        findings.append(Finding(ERROR, "CONFIG", "target", f"target inválido: {target} (use otel ou prometheus)"))
        target = "otel"
    instances = defs.get("instances") or 1
    metrics = defs.get("metrics") or []
    if not isinstance(metrics, list) or not metrics:
        return findings + [Finding(ERROR, "CONFIG", "metrics", "nenhuma métrica definida (lista 'metrics')")]
    seen = set()
    estimates: Dict[str, Optional[int]] = {}
    for m in metrics:
        name = str(m.get("name") or "")
        if not name:
            findings.append(Finding(ERROR, "CONFIG", "metrics", "métrica sem 'name'"))
            continue
        if name in seen:
            findings.append(Finding(ERROR, "CONFIG", name, "métrica definida duas vezes"))
        seen.add(name)
        mtype = str(m.get("type") or "").lower()
        if mtype not in VALID_TYPES:
            findings.append(Finding(ERROR, "TYPE", name, f"tipo inválido '{mtype}'; use {sorted(VALID_TYPES)}"))
        unit = m.get("unit")
        unit = None if unit is None else str(unit)
        findings += check_name(name, mtype, unit, target)
        findings += check_unit(name, unit)
        findings += check_buckets(name, mtype, unit, m.get("buckets"))
        attrs = m.get("attributes") or {}
        if not isinstance(attrs, dict):
            findings.append(Finding(ERROR, "CONFIG", name, "'attributes' deve ser um mapa atributo → cardinalidade"))
            attrs = {}
        findings += check_attributes(name, attrs, catalog)
        if not m.get("description"):
            findings.append(Finding(WARNING, "DESCRIPTION", name, "sem descrição (aparece no backend e ajuda quem consulta)"))
        estimates[name] = estimate_series(mtype, attrs, int(m.get("instances") or instances), m.get("buckets"))
    findings += check_budget(defs, budget, estimates)
    return findings


# --------------------------------------------------------------------------- modo varredura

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
    """Índice logo após o ')' que fecha o '(' em open_paren, mais o encadeamento de builders
    (.setUnit(...).build(), .with_unit(...)) que vier em seguida. Ignora parênteses dentro de strings."""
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
    # encadeamento estilo builder: ).setUnit("s").setExplicitBucketBoundariesAdvice(...).build()
    chain = re.compile(r"\s*\.\s*[A-Za-z_]\w*\s*(?=\()")
    while True:
        m = chain.match(text, pos)
        if not m:
            return pos
        pos = close_of(m.end())


# Clientes Prometheus (o nome segue a convenção Prometheus; labels ficam visíveis no código)
_PROM_GO = re.compile(r"\b(?:promauto|prometheus)\.New(Counter|Gauge|Histogram|Summary)(Vec)?\s*\(")
_PROM_PY = re.compile(r"(?<![\w.])(Counter|Gauge|Histogram|Summary)\(\s*[\"']([^\"']+)[\"']")
_PROM_JS = re.compile(r"new\s+(?:\w+\.)?(Counter|Gauge|Histogram|Summary)\s*\(\s*\{")
_PROM_JAVA = re.compile(r"\b(Counter|Gauge|Histogram|Summary)\.build\(\s*\)")
_QUOTED = re.compile(r"[\"'`]([^\"'`]+)[\"'`]")


def _labels_from(snippet: str, pattern: str) -> List[str]:
    m = re.search(pattern, snippet, re.S)
    return _QUOTED.findall(m.group(1)) if m else []


def check_prometheus_client(name: str, kind: str, labels: List[str]) -> List[Finding]:
    mtype = {"Counter": "counter", "Gauge": "gauge", "Histogram": "histogram", "Summary": "summary"}[kind]
    out = check_name(name, mtype, None, "prometheus")
    if kind == "Summary":
        out.append(Finding(WARNING, "MET-04", name,
                           "Summary não agrega entre instâncias e fixa os percentis; use Histogram (em segundos)"))
    for label in labels:
        target = f"{name} → {label}"
        if label.lower() in ("path", "url", "uri", "endpoint", "full_path"):
            out.append(Finding(ERROR, "ATR-01", target,
                               "label com path/URL: se vier de r.URL.Path/request.path, cada ID vira série; use o template da rota"))
        elif label not in LOW_CARDINALITY_ALLOWLIST and HIGH_CARDINALITY.search(label):
            out.append(Finding(ERROR, "MET-01", target,
                               "label de alta cardinalidade (id, user, email, session…); tire da métrica e leve para span/log"))
    return out


def _scan_prometheus(text: str) -> List[tuple]:
    """Retorna (posição, nome, tipo, labels) para métricas de clientes Prometheus."""
    found = []
    for m in _PROM_GO.finditer(text):
        snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
        nm = re.search(r"Name:\s*\"([^\"]+)\"", snippet)
        if nm:
            labels = _labels_from(snippet, r"\[\]string\s*\{([^}]*)\}") if m.group(2) else []
            found.append((m.start(), nm.group(1), m.group(1), labels))
    if "prometheus_client" in text:
        for m in _PROM_PY.finditer(text):
            snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
            labels = _labels_from(snippet, r"labelnames\s*=\s*[\[(]([^\])]*)[\])]") or \
                _labels_from(snippet, r"^[^,]+,[^,\[]+,\s*[\[(]([^\])]*)[\])]")
            found.append((m.start(), m.group(2), m.group(1), labels))
    if "prom-client" in text:
        for m in _PROM_JS.finditer(text):
            snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
            nm = re.search(r"name\s*:\s*[\"'`]([^\"'`]+)[\"'`]", snippet)
            if nm:
                found.append((m.start(), nm.group(1), m.group(1), _labels_from(snippet, r"labelNames\s*:\s*\[([^\]]*)\]")))
    if "io.prometheus" in text:
        for m in _PROM_JAVA.finditer(text):
            snippet = text[m.start(): _call_extent(text, text.index("(", m.start()))]
            nm = re.search(r"\.name\(\s*\"([^\"]+)\"", snippet)
            if nm:
                found.append((m.start(), nm.group(1), m.group(1), _labels_from(snippet, r"\.labelNames\(([^)]*)\)")))
    return found


def scan(root: str, target: str) -> List[Finding]:
    findings: List[Finding] = []
    base = root if os.path.isdir(root) else os.path.dirname(root)
    for path in _iter_sources(root):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        for pattern, kinds in _PATTERNS:
            for match in pattern.finditer(text):
                kind, name = match.group(1), match.group(2)
                mtype = kinds.get(kind, "")
                open_paren = text.index("(", match.start())
                snippet = text[match.start(): _call_extent(text, open_paren)]
                unit_match = _UNIT.search(snippet)
                unit = unit_match.group(1) if unit_match else None
                line = text.count("\n", 0, match.start()) + 1
                loc = f"{os.path.relpath(path, base)}:{line}"
                local = check_name(name, mtype, unit, target) + check_unit(name, unit) + \
                    check_buckets(name, mtype, unit, None, has_bucket_hint=bool(_BUCKET_HINT.search(snippet)))
                for f in local:
                    f.location = loc
                findings += local
        for pos, name, kind, labels in _scan_prometheus(text):
            loc = f"{os.path.relpath(path, base)}:{text.count(chr(10), 0, pos) + 1}"
            local = check_prometheus_client(name, kind, labels)
            for f in local:
                f.location = loc
            findings += local
    return findings


# --------------------------------------------------------------------------- CLI


def _load_file(path: Optional[str]) -> Optional[Any]:
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return obs_yaml.load(fh.read())


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Lint de métricas (skill observability).")
    ap.add_argument("definitions", nargs="?", help="arquivo de definições (observability/metrics.yaml)")
    ap.add_argument("--attributes", help="catálogo (padrão: attributes.yaml ao lado das definições)")
    ap.add_argument("--budget", help="orçamento (padrão: budget.yaml ao lado das definições)")
    ap.add_argument("--target", choices=["otel", "prometheus"], help="sobrescreve o 'target' das definições")
    ap.add_argument("--scan", metavar="PATH", help="varre código-fonte em vez de ler definições")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)

    if not args.definitions and not args.scan:
        ap.error("informe o arquivo de definições ou --scan PATH")

    findings: List[Finding] = []
    if args.scan:
        findings += scan(args.scan, args.target or "otel")
    if args.definitions:
        try:
            defs = _load_file(args.definitions)
        except obs_yaml.YamlError as e:
            print(f"ERROR   CONFIG       {args.definitions}: YAML inválido: {e}", file=sys.stderr)
            return 1
        if not isinstance(defs, dict):
            print(f"ERROR   CONFIG       {args.definitions}: arquivo vazio ou não é um mapa", file=sys.stderr)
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
        print(json.dumps({"errors": errors, "warnings": warnings, "findings": [asdict(f) for f in findings]},
                         ensure_ascii=False, indent=2))
    else:
        for f in findings:
            print(f.text())
        print(f"\n{errors} erro(s), {warnings} aviso(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
