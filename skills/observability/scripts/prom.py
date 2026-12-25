"""Read-only Prometheus client (also Mimir, Thanos, VictoriaMetrics) for alert_review.py and investigate.py.

Only GET requests. The token comes from the PROMETHEUS_TOKEN environment variable, is sent only to the given URL
(never after a redirect) and is never printed.
"""
from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

MAX_POINTS = 10_000             # Prometheus refuses more than 11,000 points per series in one query
Series = Dict[str, Any]         # {"metric": {label: value}, "values": [(timestamp, value)]}
_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


class PromError(Exception):
    """The data could not be read; nothing can be concluded from it."""


def seconds(duration: Any) -> float:
    """'1h30m' → 5400. A plain number is already in seconds."""
    text = str(duration or "0").strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    if not re.fullmatch(r"(\d+(ms|[smhdwy]))+", text):
        raise PromError(f"invalid duration: {text!r} (use 30s, 10m, 12h, 7d)")
    return sum(int(n) * _UNITS[u] for n, u in re.findall(r"(\d+)(ms|[smhdwy])", text))


def timestamp(value: Any) -> float:
    """ISO 8601 (a time without a zone is UTC), datetime from YAML, or unix time."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", str(value).strip()))
        except ValueError:
            raise PromError(f"invalid time: {value!r} (use 2026-12-20T14:00Z)") from None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%MZ")


def merge(parts: List[List[Series]]) -> List[Series]:
    """Joins the blocks of one query: same labels, one series, each timestamp once."""
    out: Dict[Tuple, Dict[float, float]] = {}
    for part in parts:
        for s in part:
            points = out.setdefault(tuple(sorted(s["metric"].items())), {})
            points.update((float(t), float(v)) for t, v in s["values"])
    return [{"metric": dict(k), "values": sorted(v.items())} for k, v in out.items()]


class Prometheus:
    def __init__(self, url: str, timeout: float = 60):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PromError("the Prometheus address must start with http:// or https://")
        if parts.username or parts.password:
            raise PromError("do not put credentials in the address; use the PROMETHEUS_TOKEN environment variable")
        self.url, self.timeout = url.rstrip("/"), timeout

    def _get(self, path: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        req = urllib.request.Request(f"{self.url}{path}?{urllib.parse.urlencode(params)}")
        token = os.environ.get("PROMETHEUS_TOKEN")
        if token:
            req.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                doc = json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                reason = json.load(e).get("error") or e.reason
            except (ValueError, AttributeError):
                reason = e.reason
            raise PromError(f"HTTP {e.code}: {reason}") from None
        except (OSError, ValueError) as e:
            raise PromError(f"could not read {self.url}: {e}") from None
        if not isinstance(doc, dict) or doc.get("status") != "success":
            raise PromError(str(doc.get("error") if isinstance(doc, dict) else "") or "unexpected answer")
        data = doc["data"]
        if data["resultType"] == "scalar":
            return [{"metric": {}, "value": data["result"]}]
        return data["result"]

    def query(self, expr: str, at: float) -> List[Tuple[Dict[str, str], float]]:
        """[(labels, value)] at one moment, without NaN."""
        found = [(s["metric"], float(s["value"][1])) for s in self._get("/api/v1/query", {"query": expr, "time": at})
                 if "value" in s]
        return [(labels, v) for labels, v in found if not math.isnan(v)]

    def query_range(self, expr: str, start: float, end: float, step: float) -> List[Series]:
        """Aligned to the step and split into blocks, so that a long period fits the limit of points."""
        first, last = math.ceil(start / step), math.floor(end / step)
        parts = []
        while first <= last:
            stop = min(first + MAX_POINTS - 1, last)
            parts.append(self._get("/api/v1/query_range", {"query": expr, "start": first * step, "end": stop * step,
                                                           "step": step}))
            first = stop + 1            # the next block starts one step later: no sample is read twice
        return merge(parts)
