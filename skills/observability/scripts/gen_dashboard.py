#!/usr/bin/env python3
"""Gera o dashboard padrão de serviço do Grafana (Prometheus/Mimir) com o Grafana Foundation SDK.

Entrada: um YAML (templates/dashboard.yaml) + os SLOs em OpenSLO (templates/slo.yaml).
Saída: JSON do dashboard em <dir do YAML>/grafana/<uid>.json — carregado por provisioning ou por
scripts/grafana_apply.py. O JSON gerado é versionado; o YAML é a fonte de verdade.

    python gen_dashboard.py observability/dashboards/checkout.dashboard.yaml          # gera/atualiza
    python gen_dashboard.py observability/dashboards/checkout.dashboard.yaml --check  # CI: falha se desatualizado
    python gen_dashboard.py observability/dashboards/checkout.dashboard.yaml --stdout

Requisitos: Python >= 3.11 e o SDK com versão FIXA:
    pip install 'grafana-foundation-sdk~=0.0.22'
Não instale sem versão: o PyPI tem releases antigas com epoch (ex.: 1769699998!10.1.0, feitas para o
Grafana 10.1) que o pip considera "mais novas". A validação do YAML e o lint das queries não precisam do SDK.

Faixas geradas (references/dashboards.md, seção 2): SLOs (SLI, budget restante, burn rate 1h/6h por SLO) →
RED de entrada (taxa por rota, erro por error.type, p50/p95/p99, heatmap, rotas mais lentas) → uma linha por
dependência (erro e p95, críticas primeiro) → saturação → painéis específicos. Variáveis $env (+ $version),
marcação de deploys (tags deploy + serviço) e links no topo.

Só sinais técnicos: painel livre com métrica que parece de negócio gera aviso DSH-06 (dashboard de negócio é
separado; references/dashboards.md §7). Prefixos técnicos próprios: campo 'technical_prefixes' do YAML.

Códigos de saída: 0 ok · 1 --check encontrou diferença · 2 erro de configuração ou SDK ausente.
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
import obs_yaml  # noqa: E402

SDK_PIN = "grafana-foundation-sdk~=0.0.22"
DEP_METRICS = {
    "http": "http_client_request_duration_seconds",
    "db": "db_client_operation_duration_seconds",
    "messaging": "messaging_client_operation_duration_seconds",
}
VIZ = ("timeseries", "stat", "gauge", "table")
MAX_PANELS = 20  # DSH-01
RATE_FUNCS = re.compile(r"\b(rate|irate|increase|delta|idelta|deriv)\s*\(")
# _total e _bucket são sempre cumulativos. _count/_sum só quando vêm de histograma (sufixo de unidade antes):
# db_client_connection_count (UpDownCounter semconv) é um valor instantâneo e não deve ser marcado.
COUNTER_SERIES = re.compile(
    r"\b[a-zA-Z_:][a-zA-Z0-9_:]*(_total|_bucket|_(seconds|milliseconds|bytes|ratio)_(count|sum))\b")
AVG_LATENCY = re.compile(r"_sum\b[^/]*\)\s*/\s*[^/]*_count\b", re.S)
# DSH-06: o dashboard de serviço só tem sinais técnicos. Métrica cujo nome não casa com nenhum destes prefixos
# (semconv técnica, runtime, infra) nem termina em unidade técnica é tratada como provável métrica de negócio.
TECHNICAL_PREFIXES = (
    "http_", "rpc_", "grpc_", "db_", "messaging_", "kafka_", "rabbitmq_", "redis_", "dns_", "tls_",
    "process_", "system_", "container_", "kube_", "k8s_", "node_", "machine_", "cpu_", "memory_",
    "jvm_", "go_", "python_", "nodejs_", "v8js_", "dotnet_", "aspnetcore_", "kestrel_", "ruby_", "beam_",
    "erlang_", "rust_", "hikaricp_", "tomcat_", "executor_", "thread_", "otelcol_", "otel_", "prometheus_",
    "nginx_", "envoy_", "haproxy_", "istio_", "gen_ai_", "faas_", "scrape_",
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


# --------------------------------------------------------------------------- configuração


def _req(cfg: Dict[str, Any], key: str, where: str = "") -> Any:
    value = cfg.get(key)
    if value in (None, "", []):
        raise ConfigError(f"{where}'{key}' é obrigatório")
    return value


def validate(cfg: Any) -> List[str]:
    """Erros de configuração (lista vazia = ok)."""
    if not isinstance(cfg, dict):
        return ["o arquivo precisa ser um mapeamento YAML"]
    errors: List[str] = []
    for key in ("service", "selector", "env_label", "environments", "inbound"):
        if cfg.get(key) in (None, "", []):
            errors.append(f"'{key}' é obrigatório")
    ds = cfg.get("datasource")
    if ds is not None and not (isinstance(ds, dict) and ds.get("uid")):
        errors.append("'datasource' precisa de type e uid")
    if cfg.get("environments") is not None and not isinstance(cfg.get("environments"), list):
        errors.append("'environments' precisa ser uma lista (o primeiro é o padrão)")
    inbound = cfg.get("inbound")
    if isinstance(inbound, dict):
        if not inbound.get("metric"):
            errors.append("'inbound.metric' é obrigatório")
        elif re.search(r"_(bucket|count|sum)$", str(inbound["metric"])):
            errors.append("'inbound.metric' é a base do histograma, sem _bucket/_count/_sum")
    elif inbound is not None:
        errors.append("'inbound' precisa ser um mapeamento")
    for i, dep in enumerate(cfg.get("dependencies") or []):
        where = f"dependencies[{i}]"
        if not isinstance(dep, dict) or not dep.get("name"):
            errors.append(f"{where}: 'name' é obrigatório")
            continue
        if not dep.get("metric") and dep.get("kind") not in DEP_METRICS:
            errors.append(f"{where} ({dep['name']}): 'kind' deve ser {' | '.join(DEP_METRICS)} ou informe 'metric'")
    for section in ("saturation", "panels"):
        for i, p in enumerate(cfg.get(section) or []):
            errors.extend(_validate_panel(p, f"{section}[{i}]"))
    tp = cfg.get("technical_prefixes")
    if tp is not None and not (isinstance(tp, list) and all(isinstance(x, str) and x for x in tp)):
        errors.append("'technical_prefixes' precisa ser uma lista de prefixos (texto)")
    for i, link in enumerate(cfg.get("links") or []):
        if not isinstance(link, dict) or not link.get("title") or not link.get("url"):
            errors.append(f"links[{i}]: 'title' e 'url' são obrigatórios")
    return errors


def _validate_panel(p: Any, where: str) -> List[str]:
    if not isinstance(p, dict):
        return [f"{where}: precisa ser um mapeamento"]
    errors = []
    title = p.get("title") or "?"
    for key in ("title", "unit", "description"):
        if not p.get(key):
            hint = " (DSH-03: todo painel tem unidade)" if key == "unit" else \
                " (o que observar)" if key == "description" else ""
            errors.append(f"{where} ({title}): '{key}' é obrigatório{hint}")
    if not p.get("expr") and not p.get("queries"):
        errors.append(f"{where} ({title}): informe 'expr' ou 'queries'")
    if p.get("viz", "timeseries") not in VIZ:
        errors.append(f"{where} ({title}): 'viz' deve ser {' | '.join(VIZ)}")
    width = p.get("width", 12)
    if not isinstance(width, int) or not 1 <= width <= 24:
        errors.append(f"{where} ({title}): 'width' deve ser inteiro de 1 a 24")
    return errors


def load_config(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        cfg = obs_yaml.load(fh.read())
    errors = validate(cfg)
    if errors:
        raise ConfigError("; ".join(errors))
    return cfg


def load_slos(paths: List[str]) -> Tuple[List[Slo], List[str]]:
    """Lê SLOs OpenSLO com ratioMetric. Outros tipos viram aviso (não há query para o painel)."""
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
                warnings.append(f"SLO {name}: só ratioMetric com good/total é suportado — painéis omitidos")
                continue
            objectives = spec.get("objectives") or []
            if not objectives or objectives[0].get("target") is None:
                warnings.append(f"SLO {name}: sem objectives[0].target — painéis omitidos")
                continue
            if len(objectives) > 1:
                warnings.append(f"SLO {name}: só o primeiro objective entra no dashboard")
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


# --------------------------------------------------------------------------- PromQL (sem SDK)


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


def red_queries(cfg: Dict[str, Any]) -> Dict[str, Any]:
    inbound = cfg["inbound"]
    m, route = inbound["metric"], inbound.get("route_label", "http_route")
    sel = selector(cfg)
    total = f"sum(rate({m}_count{{{sel}}}[$__rate_interval]))"
    bucket = f"sum by (le) (rate({m}_bucket{{{sel}}}[$__rate_interval]))"
    return {
        "requests": f"topk(10, sum by ({route}) (rate({m}_count{{{sel}}}[$__rate_interval])))",
        "errors": (f'sum by (error_type) (rate({m}_count{{{sel},error_type!=""}}[$__rate_interval]))'
                   f" / ignoring(error_type) group_left {total}"),
        "latency": {q: f"histogram_quantile({q}, {bucket})" for q in ("0.5", "0.95", "0.99")},
        "heatmap": f"sum by (le) (increase({m}_bucket{{{sel}}}[$__rate_interval]))",
        "slowest": (f"topk(10, histogram_quantile(0.95, sum by (le, {route}) "
                    f"(rate({m}_bucket{{{sel}}}[$__range]))))"),
    }


def dependency_queries(cfg: Dict[str, Any], dep: Dict[str, Any]) -> Dict[str, str]:
    m = dep.get("metric") or DEP_METRICS[dep["kind"]]
    sel = selector(cfg, str(dep.get("match") or ""))
    return {
        "errors": (f'sum(rate({m}_count{{{sel},error_type!=""}}[$__rate_interval]))'
                   f" / sum(rate({m}_count{{{sel}}}[$__rate_interval]))"),
        "p95": f"histogram_quantile(0.95, sum by (le) (rate({m}_bucket{{{sel}}}[$__rate_interval])))",
    }


def lint_expr(expr: str) -> List[str]:
    """Problemas que o dashboard não deve ter: DSH-04 (contador sem taxa) e MET-03 (latência média)."""
    problems = []
    if COUNTER_SERIES.search(expr) and not RATE_FUNCS.search(expr):
        problems.append("DSH-04: contador/histograma sem rate()/increase() — o valor bruto não significa nada")
    if AVG_LATENCY.search(expr):
        problems.append("MET-03: _sum / _count é latência média — use histogram_quantile")
    return problems


def business_warnings(cfg: Dict[str, Any]) -> List[str]:
    """DSH-06: painéis livres (saturation/panels) que usam métrica com cara de negócio.

    Heurística: uma métrica é técnica se o nome começa com um prefixo técnico (TECHNICAL_PREFIXES +
    technical_prefixes do YAML) ou termina em unidade técnica (_seconds, _bytes, _ratio). O resto
    (ex.: checkout_orders_created_total, auth_logins_total) gera aviso: vai para o dashboard de negócio.
    """
    extra = tuple(str(x) for x in (cfg.get("technical_prefixes") or []))
    prefixes = TECHNICAL_PREFIXES + extra
    warnings = []
    for section in ("saturation", "panels"):
        for p in cfg.get(section) or []:
            if not isinstance(p, dict):
                continue
            exprs = [p.get("expr")] + [x.get("expr") for x in p.get("queries") or [] if isinstance(x, dict)]
            names = set()
            for expr in exprs:
                for name in METRIC_REF.findall(str(expr or "").replace("{{selector}}", "")):
                    if name in PROMQL_WORDS or name in TECHNICAL_NAMES or name.startswith(prefixes) or TECHNICAL_SUFFIX.search(name):
                        continue
                    names.add(name)
            if names:
                warnings.append(
                    f"DSH-06: painel '{p.get('title') or '?'}' ({section}) usa {', '.join(sorted(names))}, "
                    f"que parece métrica de negócio. Mova para o dashboard de negócio da jornada e deixe só um "
                    f"link aqui (references/dashboards.md §7). Se for técnica, inclua o prefixo em "
                    f"'technical_prefixes'")
    return warnings


# --------------------------------------------------------------------------- dashboard (SDK)


def _import_sdk():
    if sys.version_info < (3, 11):
        raise ConfigError(f"gerar o JSON requer Python >= 3.11 (este é {sys.version.split()[0]})")
    try:
        from grafana_foundation_sdk.builders import (dashboard, gauge, heatmap, prometheus, stat,
                                                     table, timeseries, common as cb)
        from grafana_foundation_sdk.cog.encoder import JSONEncoder
        from grafana_foundation_sdk.models import common, dashboard as dm, prometheus as pm
    except ImportError:
        raise ConfigError(f"Grafana Foundation SDK não instalado: pip install '{SDK_PIN}'") from None
    return locals()


def _sdk_version_warning() -> Optional[str]:
    try:
        from importlib.metadata import version
        v = version("grafana-foundation-sdk")
    except Exception:  # noqa: BLE001
        return None
    if "!" in v:
        return (f"grafana-foundation-sdk {v} é uma release antiga com epoch (Grafana 10/11); "
                f"instale '{SDK_PIN}'")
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

    def single(kind, title, desc, unit, query, w, steps, h=6, **extra):
        p = sdk[kind].Panel().with_target(query).reduce_options(
            cb.ReduceDataOptions().calcs(["lastNotNull"]).values(False))
        if steps:
            p = p.thresholds(thresholds(steps))
        for k, v in extra.items():
            p = getattr(p, k)(v)
        return finish(p, title, desc, unit, w, h)

    def row(title):
        return D.Row(title).id(next(next_id))

    env_default = str(cfg["environments"][0])
    question = cfg.get("question") or "O serviço está saudável? Se não, onde?"
    desc_parts = [f"Pergunta: {question}", f"Público: {cfg.get('audience') or 'plantão'}"]
    if cfg.get("owner"):
        desc_parts.append(f"Dono: {cfg['owner']}")
    desc_parts.append("Gerado por scripts/gen_dashboard.py — edite o YAML, não a interface.")

    d = (D.Dashboard(cfg.get("title") or f"{service} — visão geral")
         .uid(cfg.get("uid") or f"{service}-overview")
         .description(" · ".join(desc_parts))
         .tags([service, "service-overview", "managed-by-code"])
         .timezone("browser").time("now-6h", "now").refresh("1m")
         .tooltip(dm.DashboardCursorSync.CROSSHAIR)
         .with_variable(D.CustomVariable("env").label("Ambiente")
                        .values(",".join(str(e) for e in cfg["environments"]))
                        .current(dm.VariableOption(text=env_default, value=env_default)))
         .annotation(D.AnnotationQuery().name("Deploys")
                     .datasource(common.DataSourceRef(type_val="grafana", uid="-- Grafana --"))
                     .enable(True).icon_color("blue")
                     .target(_TagsQuery(["deploy", service]))))
    if cfg.get("version_label"):
        m = cfg["inbound"]["metric"]
        base = f'{cfg["selector"]},{cfg["env_label"]}="$env"'
        d = d.with_variable(
            D.QueryVariable("version").label("Versão").datasource(ds)
            .query(f'label_values({m}_count{{{base}}}, {cfg["version_label"]})')
            .refresh(dm.VariableRefresh.ON_TIME_RANGE_CHANGED)
            .include_all(True).all_value(".*").multi(True)
            .current(dm.VariableOption(text="All", value="$__all")))
    for link in cfg.get("links") or []:
        d = d.link(D.DashboardLink(str(link["title"])).type(dm.DashboardLinkType.LINK)
                   .url(str(link["url"])).target_blank(True).keep_time(True))

    # Faixa 1 — SLOs
    if slos:
        d = d.with_row(row("SLOs"))
        for slo in slos:
            sq = slo_queries(slo)
            budget_note = (f"Meta {slo.target:.4g} em {slo.window}. Queries do SLO (não seguem $env). "
                           f"Janela longa é cara: prefira recording rules (dashboards.md, seção 10).")
            d = d.with_panel(single(
                "stat", f"{slo.title} ({slo.window})", f"Abaixo da meta = budget estourado. {budget_note}",
                "percentunit", q(sq["sli"]), 6, [(None, "red"), (slo.target, "green")], decimals=3))
            d = d.with_panel(single(
                "gauge", f"{slo.title} — budget restante",
                "Abaixo de 25%: siga a política de error budget do SLO. Negativo = estourado.",
                "percentunit", q(sq["budget"]), 6, [(None, "red"), (0, "orange"), (0.25, "green")],
                max=1))
            d = d.with_panel(ts(
                f"{slo.title} — burn rate",
                f"Acima de {BURN_FAST:g} (1h) ou {BURN_SLOW:g} (6h) = alertas de page do SLO.",
                "x", [q(sq["burn_1h"], "1h", "A"), q(sq["burn_6h"], "6h", "B")], w=12, h=6,
                steps=[(None, "green"), (BURN_SLOW, "orange"), (BURN_FAST, "red")], line=True))
    elif cfg.get("slos"):
        warnings.append("nenhum SLO utilizável encontrado — faixa de SLOs omitida")
    else:
        warnings.append("sem SLOs: a faixa de SLOs (obrigatória no dashboard padrão) ficou de fora")

    # Faixa 2 — RED de entrada
    rq = red_queries(cfg)
    route = cfg["inbound"].get("route_label", "http_route")
    lat_steps = None
    if cfg["inbound"].get("latency_threshold") is not None:
        lat_steps = [(None, "green"), (float(cfg["inbound"]["latency_threshold"]), "red")]
    d = d.with_row(row("Entrada (RED)"))
    d = d.with_panel(ts("Requisições por rota (top 10)",
                        "Queda brusca em todas as rotas = problema antes do serviço (LB, DNS, cliente).",
                        "reqps", [q(rq["requests"], f"{{{{{route}}}}}")], w=8))
    d = d.with_panel(ts("Taxa de erro por error.type",
                        "Um error.type novo logo após um deploy (marcação azul) = regressão.",
                        "percentunit", [q(rq["errors"], "{{error_type}}")], w=8))
    d = d.with_panel(ts("Latência p50 / p95 / p99",
                        "p99 acima da linha = SLO de latência em risco. Clique num exemplar para abrir o trace.",
                        "s", [q(e, f"p{int(float(k) * 100)}", r, exemplar=True)
                              for (k, e), r in zip(rq["latency"].items(), "ABC")],
                        w=8, steps=lat_steps, line=True))
    hm = sdk["heatmap"].Panel().calculate(False).with_target(
        q(rq["heatmap"], "{{le}}").format(pm.PromQueryFormat.HEATMAP))
    d = d.with_panel(finish(hm, "Distribuição de latência",
                            "Duas faixas (bimodal) = dois caminhos, ex.: com e sem cache.", "s", 12))
    tb = sdk["table"].Panel().with_target(
        q(rq["slowest"], f"{{{{{route}}}}}").instant().format(pm.PromQueryFormat.TABLE))
    d = d.with_panel(finish(tb, "Rotas mais lentas (p95 no período)",
                            "Rota nova no topo depois de um deploy = regressão localizada.", "s", 12))

    # Faixa 3 — dependências (críticas primeiro)
    deps = sorted(cfg.get("dependencies") or [], key=lambda dep: not dep.get("critical"))
    if deps:
        d = d.with_row(row("Dependências de saída"))
        for dep in deps:
            dq = dependency_queries(cfg, dep)
            tag = " (crítica)" if dep.get("critical") else ""
            d = d.with_panel(ts(f"{dep['name']}{tag} — taxa de erro",
                                "Erro numa dependência crítica junto com erro na entrada = causa provável.",
                                "percentunit", [q(dq["errors"], "erro")], h=6))
            d = d.with_panel(ts(f"{dep['name']}{tag} — latência p95",
                                "Dependência lenta antes do serviço ficar lento.", "s",
                                [q(dq["p95"], "p95", exemplar=True)], h=6))
    else:
        warnings.append("sem dependências: preencha 'dependencies' a partir da coverage.md")

    # Faixas 4 e 5 — saturação e painéis específicos
    for section, title in (("saturation", "Saturação"), ("panels", "Específicos")):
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
                d = d.with_panel(single(viz, p["title"], p["description"], p["unit"], targets[0], w, steps))
            else:
                tb = sdk["table"].Panel()
                for t in targets:
                    tb = tb.with_target(t.instant().format(pm.PromQueryFormat.TABLE))
                d = d.with_panel(finish(tb, p["title"], p["description"], p["unit"], w))

    if panel_count > MAX_PANELS:
        warnings.append(f"DSH-01: {panel_count} painéis (máximo ~{MAX_PANELS}); mova dependências não "
                        f"críticas ou específicos para dashboards de componente com link")
    sdk_warning = _sdk_version_warning()
    if sdk_warning:
        warnings.append(sdk_warning)

    out = json.loads(json.dumps(d.build(), cls=sdk["JSONEncoder"]))
    _strip_placement(out)
    return Result(out, warnings)


class _TagsQuery:
    """Alvo da anotação nativa do Grafana por tags (o SDK não tem builder para ele)."""

    def __init__(self, tags: List[str]):
        self.tags = tags

    def to_json(self) -> Dict[str, Any]:
        return {"type": "tags", "tags": self.tags, "limit": 100, "matchAny": False}

    def build(self) -> "_TagsQuery":  # o SDK só chama build() e depois to_json()
        return self


def _strip_placement(dash: Dict[str, Any]) -> None:
    """O SDK põe links e anotações em placement=inControlsMenu (escondidos num menu). Queremos visíveis."""
    for item in dash.get("links") or []:
        item.pop("placement", None)
    for item in (dash.get("annotations") or {}).get("list") or []:
        item.pop("placement", None)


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
            raise ConfigError(f"SLO não encontrado: {entry} (relativo a {base})")
    return paths


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Gera o dashboard padrão de serviço do Grafana com o Foundation SDK.")
    ap.add_argument("config", help="YAML no formato de templates/dashboard.yaml")
    ap.add_argument("--slo", action="append", help="arquivo OpenSLO (repetível); padrão: campo 'slos' do YAML")
    ap.add_argument("--out", help="arquivo de saída; padrão: <dir do YAML>/grafana/<uid>.json")
    ap.add_argument("--check", action="store_true", help="não escreve; sai com 1 se o JSON versionado estiver desatualizado")
    ap.add_argument("--stdout", action="store_true", help="imprime o JSON em vez de gravar")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        slos, warnings = load_slos(_slo_paths(cfg, args.config, args.slo))
        warnings += business_warnings(cfg)
        result = build(cfg, slos)
    except (ConfigError, obs_yaml.YamlError, OSError) as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    for w in warnings + result.warnings:
        print(f"aviso: {w}", file=sys.stderr)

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
            print(f"ok: {out} em dia")
            return 0
        print(f"desatualizado: {out} — rode gen_dashboard.py sem --check e versione o resultado", file=sys.stderr)
        return 1
    if current == text:
        print(f"UNCHANGED {out}")
        return 0
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    n = sum(1 for p in result.dashboard.get("panels", []) if p.get("type") != "row")
    print(f"{'UPDATE' if current else 'CREATE'} {out} ({n} painéis)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
