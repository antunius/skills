"""Business dashboard of one journey for gen_dashboard.py ('kind: business'): validation and queries.

Plain data (no Grafana SDK here), as in dashboard_presets.py. Reference: references/dashboards.md, section 7.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

METRIC = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*\Z")
UNSAFE = re.compile(r'["\\$]')          # names go inside label_replace() in the queries
PER_HOUR = "suffix: /h"
FALLING = [(None, "red"), (-0.3, "orange"), (-0.1, "green")]
# Technical signals never go here (DSH-06); the status of the SLOs is the only exception
OF_THE_SERVICE = ("service", "inbound", "consumers", "dependencies", "saturation", "runtime", "kubernetes", "blocks")
# what a product person reads instead of an error budget
SLO_STATUS = [{"type": "range", "options": {"from": None, "to": 0, "result": {"text": "Exhausted", "index": 1}}},
              {"type": "range", "options": {"from": 0, "to": 0.25, "result": {"text": "At risk", "index": 2}}},
              {"type": "range", "options": {"from": 0.25, "to": None, "result": {"text": "OK", "index": 3}}}]


def validate(cfg: Dict[str, Any]) -> List[str]:
    errors = [f"'{k}' is required" for k in ("journey", "owner", "env_label", "environments", "steps") if cfg.get(k) in (None, "", [])]
    errors += [f"'{k}' belongs to the service dashboard, not to a business one (DSH-06): link it with 'services'"
               for k in OF_THE_SERVICE if cfg.get(k)]
    if cfg.get("environments") is not None and not isinstance(cfg["environments"], list):
        errors.append("'environments' must be a list (the first one is the default)")
    if cfg.get("window") and not re.fullmatch(r"\d+[mhd]", str(cfg["window"])):
        errors.append("'window' is a duration, e.g. 1h")
    target = cfg.get("conversion_target")
    if target is not None and not (isinstance(target, (int, float)) and 0 < target <= 1):
        errors.append("'conversion_target' is a proportion, e.g. 0.6")
    ds = cfg.get("datasource")
    if ds is not None and not (isinstance(ds, dict) and ds.get("uid")):
        errors.append("'datasource' needs type and uid")
    if cfg.get("services") is not None and not (isinstance(cfg["services"], list) and all(isinstance(x, str) for x in cfg["services"])):
        errors.append("'services' must be a list of service names")

    def entry(x: Any, where: str, needs: Tuple[str, ...]) -> bool:
        if not isinstance(x, dict):
            errors.append(f"{where}: must be a mapping")
            return False
        missing = [k for k in needs if not x.get(k)]
        errors.extend(f"{where} ({x.get('name') or '?'}): '{k}' is required" for k in missing)
        if UNSAFE.search(str(x.get("name") or "")):
            errors.append(f"{where}: 'name' cannot have quotes, backslash or $")
        if x.get("metric") and not METRIC.match(str(x["metric"])):
            errors.append(f"{where}: '{x['metric']}' is not a Prometheus name; checkout.orders.created is checkout_orders_created_total")
        return not missing
    lists = {}
    for section, needs in (("steps", ("name", "metric")), ("refusals", ("name", "metric", "by")), ("breakdowns", ("name", "by"))):
        items = cfg.get(section) or []
        if not isinstance(items, list):
            errors.append(f"'{section}' must be a list")
            items = []
        lists[section] = [x for i, x in enumerate(items) if entry(x, f"{section}[{i}]", needs)]
    names = [x["name"] for x in lists["steps"]]
    if len(set(names)) != len(names):
        errors.append("steps: two steps with the same name")
    for x in lists["steps"] + lists["refusals"]:
        if re.search(r"_(bucket|sum)$", str(x["metric"])):
            errors.append(f"{x['name']}: 'metric' is a counter, not a part of a histogram")
    for x in lists["refusals"]:
        if x.get("of") and x["of"] not in names:
            errors.append(f"refusals ({x['name']}): 'of' must be the name of a step")
    value = cfg.get("value")
    if value is not None and entry(value, "value", ("name", "metric", "unit")) and re.search(r"_(bucket|count|sum)$", str(value["metric"])):
        errors.append("'value.metric' is the histogram base name, without _bucket/_count/_sum")
    for i, link in enumerate(cfg.get("links") or []):
        if not isinstance(link, dict) or not link.get("title") or not link.get("url"):
            errors.append(f"links[{i}]: 'title' and 'url' are required")
    return errors


def series(cfg: Dict[str, Any]) -> List[Tuple[str, str, List[str]]]:
    """[(name, metric, labels the queries group by)] of everything the dashboard reads."""
    steps = cfg["steps"]
    out = [(x["name"], str(x["metric"]), []) for x in steps]
    out += [(x["name"], str(x["metric"]), [str(x["by"])]) for x in cfg.get("refusals") or []]
    out += [(f"by {x['name']}", str(steps[-1]["metric"]), [str(x["by"])]) for x in cfg.get("breakdowns") or []]
    if cfg.get("value"):
        out.append((cfg["value"]["name"], str(cfg["value"]["metric"]), []))
    return out


def selector(cfg: Dict[str, Any], entry: Dict[str, Any]) -> str:
    region = f'{cfg["region_label"]}=~"$region"' if cfg.get("region_label") else ""
    return ",".join(x for x in (str(cfg.get("selector") or "").strip(), f'{cfg["env_label"]}="$env"', region,
                                str(entry.get("match") or "").strip()) if x)


class Counter:
    """Queries over one business counter. Volumes are low: a window of minutes would show noise, so the lines use
    'window' (1h) and the numbers use the whole period of the dashboard."""

    def __init__(self, cfg: Dict[str, Any], entry: Dict[str, Any], suffix: str = ""):
        self.metric, self.sel = f"{entry['metric']}{suffix}", selector(cfg, entry)
        self.window = str(cfg.get("window") or "1h")

    def _sum(self, func: str, window: str, by: str, ago: str = "") -> str:
        group = f" by ({by})" if by else ""
        return f"sum{group} ({func}({self.metric}{{{self.sel}}}[{window}]{f' offset {ago}' if ago else ''}))"

    def period(self, by: str = "", ago: str = "") -> str:
        return self._sum("increase", "$__range", by, ago)

    def hourly(self, by: str = "", ago: str = "") -> str:
        return f"{self._sum('rate', self.window, by, ago)} * 3600"

    def rate(self, by: str = "", ago: str = "") -> str:
        return self._sum("rate", self.window, by, ago)

    def change(self, by: str = "") -> str:
        """Against the same period of the previous week: the day of the week matters more than yesterday."""
        return f"{self.period(by)} / {self.period(by, '1w')} - 1"


def named(expr: str, name: str, label: str = "step") -> str:
    return f'label_replace({expr}, "{label}", "{name}", "", "")'


def funnel(cfg: Dict[str, Any]) -> Dict[str, str]:
    """One row per step: how many, share of the first and of the previous one."""
    steps = [Counter(cfg, x) for x in cfg["steps"]]
    names = [f"{i + 1}. {x['name']}" for i, x in enumerate(cfg["steps"])]

    def column(f) -> str:
        return " or ".join(named(f(i, c), names[i]) for i, c in enumerate(steps))
    return {"total": column(lambda i, c: c.period()),
            "of_first": column(lambda i, c: f"{c.period()} / {steps[0].period()}"),
            "of_previous": column(lambda i, c: f"{c.period()} / {steps[max(0, i - 1)].period()}"),
            "change": column(lambda i, c: c.change()), "trend": column(lambda i, c: c.hourly())}


def conversion(cfg: Dict[str, Any], ago: str = "") -> str:
    first, last = Counter(cfg, cfg["steps"][0]), Counter(cfg, cfg["steps"][-1])
    return f"{last.rate(ago=ago)} / {first.rate(ago=ago)}"


def conversion_of_period(cfg: Dict[str, Any]) -> str:
    return f"{Counter(cfg, cfg['steps'][-1]).period()} / {Counter(cfg, cfg['steps'][0]).period()}"


def attempts(cfg: Dict[str, Any], refusal: Dict[str, Any]) -> Counter:
    """What the refusals are a share of: the step in 'of' or the first one."""
    return Counter(cfg, next((x for x in cfg["steps"] if x["name"] == refusal.get("of")), cfg["steps"][0]))


def quantile(cfg: Dict[str, Any], q: float, window: str) -> str:
    value = cfg["value"]
    return (f"histogram_quantile({q}, sum by (le) (rate({value['metric']}_bucket{{{selector(cfg, value)}}}[{window}])))")
