#!/usr/bin/env python3
"""Controlled failure experiments for the resilience skill — no external dependencies.

    python chaos.py scenario validate <scenario.yaml> [--format text|json]
    python chaos.py scenario run <scenario.yaml> [--dry-run] [--allow-remote] [--no-load] [--skip-baseline]
                                               [--format text|json|markdown] [--output FILE]
    python chaos.py flow validate <flow.yaml>
    python chaos.py flow expand <flow.yaml> --out scenarios/ [--level essential|full]
    python chaos.py toxic list|add|remove|reset [--toxiproxy URL] ...

The scenario format is that of templates/scenarios/*.yaml (hypothesis, maturity, steady_state, abort, faults, load,
assertions, invariants). `run` performs:

  1. validation + guard (local hosts; L3+ requires --allow-remote and blast_radius);
  2. baseline (steady state) without failure → go/no-go;
  3. injection of the `when: before` faults (Toxiproxy, proxy-down, WireMock, Docker, Chaos Monkey, Kafka, command);
  4. concurrent load (the `when: during` faults come in after `delay_s`), with automatic abort;
  5. undoes EVERYTHING in reverse order in a `finally` (including on Ctrl+C or an exception);
  6. assertions on the load under failure and business invariants (sql through psql, http + json_path, command).

Long flows (`flow`): one scenario per step and failure. They use, besides the above: `fault_check` (proof, while the fault is
on, that it hit the step), `settle_s` (how long to wait for redelivery), `effects` (how many times each step was applied),
`failure_visible` and `success`. A missing effect that shows up nowhere is the verdict "silent-success".

Exit codes — validate: 0 ok, 1 problems, 2 invalid/unreadable YAML. run: 0 hypothesis confirmed,
1 refuted (assertion, invariant or abort), 2 invalid input, no-go (baseline outside the steady state, remote
target without permission), error while injecting/loading or failure to undo (environment possibly dirty).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flow_plan  # noqa: E402
import res_yaml  # noqa: E402

MATURITIES = ("L1", "L2", "L3", "L4")
FAULT_TYPES = ("toxic", "proxy-down", "wiremock", "docker", "chaos-monkey", "kafka-publish", "command")
TOXIC_TYPES = ("latency", "timeout", "reset_peer", "bandwidth", "slicer", "limit_data", "slow_close", "down")
DOCKER_ACTIONS = ("stop", "kill", "pause", "restart", "signal", "limit")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}
WRITE_METHODS = ("POST", "PUT", "PATCH")
DEFAULT_TOXIPROXY = "http://localhost:8474"


SECOND_INSTANCE = "chaos-app-2"      # container of docker-compose.app.yaml, profile "two"


class ScenarioError(Exception):
    """Unreadable or structurally invalid scenario (exit 2)."""


# --------------------------------------------------------------------------- reading and validation


def load_scenario(path: str) -> Dict[str, Any]:
    """Reads the scenario YAML. Raises ScenarioError if it cannot be read or is not a map."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise ScenarioError(f"could not read {path}: {exc}") from exc
    try:
        data = res_yaml.load(text)
    except Exception as exc:  # noqa: BLE001 - PyYAML or minimal parser
        raise ScenarioError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ScenarioError(f"{path}: the scenario must be a YAML map (key: value) at the top level")
    data.setdefault("_dir", os.path.dirname(os.path.abspath(path)))
    return data


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(scn: Dict[str, Any]) -> List[str]:
    """List of problems in the scenario (empty = ok). Touches nothing."""
    p: List[str] = []
    for key in ("name", "maturity", "target", "hypothesis", "abort"):
        if scn.get(key) in (None, "", {}):
            p.append(f"missing required field: {key}")
    hyp = str(scn.get("hypothesis") or "")
    if hyp and not re.search(r"\d", hyp):
        p.append("hypothesis without a number: state the measurable limit (e.g. 'p99 < 1500 ms and error < 1%')")
    mat = scn.get("maturity")
    if mat is not None and mat not in MATURITIES:
        p.append(f"invalid maturity: {mat!r} (use L1, L2, L3 or L4)")
    if mat in ("L3", "L4") and not scn.get("blast_radius"):
        p.append(f"maturity {mat} requires blast_radius (what may be affected and how much)")
    target = scn.get("target")
    if target and not str(target).startswith(("http://", "https://")):
        p.append(f"target must be an http(s) URL: {target!r}")
    if mat in ("L1", "L2"):
        remote = [u for _, u in scenario_urls(scn) if u and not is_local(u)]
        if remote:
            p.append(f"maturity {mat} with a URL outside localhost ({', '.join(remote)}): use L3+ with blast_radius "
                     "or point to the local environment")

    abort = scn.get("abort")
    if abort is not None and not isinstance(abort, dict):
        p.append("abort must be a map (max_error_rate, max_p99_ms, min_requests)")
    elif isinstance(abort, dict) and abort:
        if "max_error_rate" not in abort and "max_p99_ms" not in abort:
            p.append("abort without a criterion: define max_error_rate and/or max_p99_ms")
        for k in ("max_error_rate", "max_p99_ms", "min_requests"):
            if k in abort and not _num(abort[k]):
                p.append(f"abort.{k} must be numeric")
    for sect in ("steady_state", "assertions"):
        val = scn.get(sect)
        if val is not None and not isinstance(val, dict):
            p.append(f"{sect} must be a map")
        elif isinstance(val, dict):
            for k in ("max_error_rate", "max_p99_ms"):
                if k in val and not _num(val[k]):
                    p.append(f"{sect}.{k} must be numeric")
            if sect == "assertions" and "expect_status" in val and not (
                    isinstance(val["expect_status"], list) and all(isinstance(s, int) for s in val["expect_status"])):
                p.append("assertions.expect_status must be a list of HTTP codes")

    faults = scn.get("faults", [])
    if faults is None:
        faults = []
    if not isinstance(faults, list):
        p.append("faults must be a list")
        faults = []
    for i, f in enumerate(faults):
        p.extend(f"faults[{i}]: {msg}" for msg in _validate_fault(f))

    load = scn.get("load")
    if load is not None and not isinstance(load, dict):
        p.append("load must be a map")
        load = None
    if load:
        method = str(load.get("method", "GET")).upper()
        if not str(load.get("path", "")).startswith("/"):
            p.append("load.path must start with '/'")
        for k in ("requests", "concurrency"):
            if k in load and (not isinstance(load[k], int) or isinstance(load[k], bool) or load[k] < 1):
                p.append(f"load.{k} must be an integer >= 1")
        if load.get("idempotency_key", "none") not in ("none", "same", "unique"):
            p.append("load.idempotency_key must be none, same or unique")
        if method in WRITE_METHODS and not scn.get("invariants") and not scn.get("effects"):
            p.append(f"{method} load without invariants: '200' proves nothing — check the business rule "
                     "(e.g. count of charges per order) after the failure")

    invs = scn.get("invariants") or []
    if not isinstance(invs, list):
        p.append("invariants must be a list")
        invs = []
    for i, inv in enumerate(invs):
        p.extend(f"invariants[{i}]: {msg}" for msg in _validate_invariant(inv))
    for sect in ("effects", "fault_check", "failure_visible"):
        items = scn.get(sect) or []
        if not isinstance(items, list):
            p.append(f"{sect} must be a list")
            continue
        for i, inv in enumerate(items):
            p.extend(f"{sect}[{i}]: {msg}" for msg in _validate_invariant(inv))
            if sect == "effects" and isinstance(inv, dict) and "expect" not in inv:
                p.append(f"effects[{i}]: define expect (how many times it should be applied)")
    if scn.get("success"):
        p.extend(f"success: {msg}" for msg in _validate_invariant(scn["success"]))
    if scn.get("outcome") not in (None, "all-or-nothing"):
        p.append("outcome only accepts all-or-nothing")
    if "settle_s" in scn and not _num(scn["settle_s"]):
        p.append("settle_s must be numeric")
    if not scn.get("assertions") and not invs and not scn.get("effects"):
        p.append("nothing to verify: define assertions and/or invariants")
    if "instances" in scn and (isinstance(scn["instances"], bool) or scn["instances"] not in (1, 2)):
        p.append("instances must be 1 or 2")
    if "hold_after_load_s" in scn and not _num(scn["hold_after_load_s"]):
        p.append("hold_after_load_s must be numeric")
    return p


def _validate_fault(f: Any) -> List[str]:
    if not isinstance(f, dict):
        return ["each fault must be a map"]
    t = f.get("type")
    if t not in FAULT_TYPES:
        return [f"unknown fault type: {t!r} (use {', '.join(FAULT_TYPES)})"]
    p: List[str] = []
    need = {"toxic": ("proxy", "toxic"), "proxy-down": ("proxy",), "wiremock": ("url",),
            "docker": ("action", "container"), "chaos-monkey": ("actuator",),
            "kafka-publish": ("topic", "messages"), "command": ("run",)}[t]
    p += [f"{t} without '{k}'" for k in need if not f.get(k)]
    if t == "toxic" and f.get("toxic") and f["toxic"] not in TOXIC_TYPES:
        p.append(f"unknown toxic: {f['toxic']!r}")
    if t == "toxic" and f.get("stream", "downstream") not in ("downstream", "upstream"):
        p.append("stream must be downstream or upstream")
    if t == "wiremock" and not (f.get("mapping") or f.get("mapping_file")):
        p.append("wiremock without mapping or mapping_file")
    if t == "docker" and f.get("action") and f["action"] not in DOCKER_ACTIONS:
        p.append(f"unknown docker action: {f['action']!r}")
    if t == "docker" and f.get("action") == "limit" and not (f.get("memory") or f.get("cpus")):
        p.append("docker limit without memory or cpus")
    if t == "kafka-publish":
        via = str(f.get("via", "kcat"))
        if via != "kcat" and not via.startswith("docker:"):
            p.append("via must be kcat or docker:<container>")
        if via == "kcat" and not f.get("broker"):
            p.append("kafka-publish via kcat without broker")
        if f.get("order", "as-is") not in ("as-is", "reverse"):
            p.append("order must be as-is or reverse")
        if f.get("messages") is not None and not isinstance(f.get("messages"), list):
            p.append("messages must be a list")
    if f.get("when", "before") not in ("before", "during"):
        p.append("when must be before or during")
    if "delay_s" in f and not _num(f["delay_s"]):
        p.append("delay_s must be numeric")
    return p


def _validate_invariant(inv: Any) -> List[str]:
    if not isinstance(inv, dict):
        return ["each invariant must be a map"]
    p: List[str] = []
    if not inv.get("name"):
        p.append("invariant without name")
    kinds = [k for k in ("sql", "http", "command", "wiremock") if inv.get(k)]
    if len(kinds) != 1:
        p.append("define exactly one of sql, http, command or wiremock")
    if "wiremock" in kinds and not (isinstance(inv["wiremock"], dict) and inv["wiremock"].get("url") and inv["wiremock"].get("path")):
        p.append("wiremock needs url and path")
    if "sql" in kinds and not inv.get("dsn"):
        p.append("sql invariant without dsn")
    exp = [k for k in ("expect", "expect_min", "expect_max") if k in inv]
    if not exp:
        p.append("define expect, expect_min or expect_max")
    p += [f"{k} must be numeric" for k in exp if not _num(inv[k])]
    if "timeout_s" in inv and not _num(inv["timeout_s"]):
        p.append("timeout_s must be numeric")
    return p


# --------------------------------------------------------------------------- guard


def is_local(url: str) -> bool:
    """True if the URL's host is local (localhost, 127.0.0.1, ::1, 0.0.0.0, host.docker.internal, *.localhost)."""
    host = (urlparse(url).hostname or "").lower()
    return host in LOCAL_HOSTS or host.endswith(".localhost")


def scenario_urls(scn: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(origin, url) of every URL the scenario will touch."""
    urls = [("target", str(scn.get("target", "")))]
    faults = [f for f in (scn.get("faults") or []) if isinstance(f, dict)] \
        if isinstance(scn.get("faults"), list) else []
    invs = [i for i in (scn.get("invariants") or []) if isinstance(i, dict)] \
        if isinstance(scn.get("invariants"), list) else []
    if scn.get("toxiproxy") or any(f.get("type") in ("toxic", "proxy-down") for f in faults):
        urls.append(("toxiproxy", toxiproxy_url(scn)))
    for i, f in enumerate(faults):
        if f.get("type") == "wiremock":
            urls.append((f"faults[{i}].url", str(f.get("url"))))
        if f.get("type") == "chaos-monkey":
            urls.append((f"faults[{i}].actuator", str(f.get("actuator"))))
    for i, inv in enumerate(invs):
        if inv.get("http"):
            urls.append((f"invariants[{i}].http", _split_http(inv["http"])[1]))
    for sect in ("invariants", "effects", "fault_check", "failure_visible"):
        for i, inv in enumerate(scn.get(sect) if isinstance(scn.get(sect), list) else []):
            if isinstance(inv, dict) and isinstance(inv.get("wiremock"), dict):
                urls.append((f"{sect}[{i}].wiremock", str(inv["wiremock"].get("url"))))
            if isinstance(inv, dict) and inv.get("http") and sect != "invariants":
                urls.append((f"{sect}[{i}].http", _split_http(inv["http"])[1]))
    return urls


def guard(scn: Dict[str, Any], allow_remote: bool) -> List[str]:
    """Reasons for no-go (empty = may run)."""
    reasons = []
    high = scn.get("maturity") in ("L3", "L4")
    if high and not allow_remote:
        reasons.append(f"maturity {scn.get('maturity')} requires --allow-remote (only with explicit confirmation)")
    remote = [(src, u) for src, u in scenario_urls(scn) if not is_local(u)]
    if remote and not (high and allow_remote):
        for src, u in remote:
            reasons.append(f"{src} outside localhost ({u}): requires maturity L3+ and --allow-remote")
    return reasons


def missing_instance(scn: Dict[str, Any]) -> Optional[str]:
    """Reason for no-go when the scenario needs the second instance of the app and it is not healthy."""
    if scn.get("instances") != 2:
        return None
    try:
        state = run_cmd(["docker", "inspect", "-f", "{{.State.Health.Status}}", SECOND_INSTANCE]).strip()
    except Exception:  # noqa: BLE001
        state = "not running"
    return None if state == "healthy" else (f"the scenario needs two instances and {SECOND_INSTANCE} is {state}: "
                                            "./resilience/up.sh --two")


def toxiproxy_url(scn: Dict[str, Any]) -> str:
    return str(scn.get("toxiproxy") or DEFAULT_TOXIPROXY).rstrip("/")


def _split_http(spec: str) -> Tuple[str, str]:
    parts = str(spec).split(None, 1)
    if len(parts) == 2 and parts[0].isalpha() and parts[0].isupper():
        return parts[0], parts[1].strip()
    return "GET", str(spec).strip()


# --------------------------------------------------------------------------- HTTP


def _opener(url: str) -> urllib.request.OpenerDirector:
    # local hosts never go through the environment's proxy
    return urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_local(url) \
        else urllib.request.build_opener()


def http_call(method: str, url: str, body: Any = None, headers: Optional[Dict[str, str]] = None,
              timeout: float = 10.0) -> Tuple[int, bytes]:
    """Simple HTTP call. Returns (status, body); an HTTP error status does not raise an exception."""
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with _opener(url).open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read() if exc.fp else b""
        finally:
            exc.close()


def http_ok(method: str, url: str, body: Any = None, timeout: float = 10.0) -> bytes:
    """Like http_call, but raises RuntimeError on status >= 400."""
    status, data = http_call(method, url, body, timeout=timeout)
    if status >= 400:
        raise RuntimeError(f"{method} {url} → HTTP {status}: {data[:200].decode('utf-8', 'replace')}")
    return data


# --------------------------------------------------------------------------- load


@dataclass
class Sample:
    status: Optional[int]
    latency_ms: float
    error: bool
    detail: str = ""
    attempts: int = 1


def percentile(values: List[float], pct: float) -> float:
    """Nearest-rank percentile (0 if empty)."""
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(math.ceil(pct / 100.0 * len(s))) - 1))
    return s[k]


@dataclass
class LoadStats:
    requests: int = 0
    planned: int = 0
    errors: int = 0
    error_rate: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    p99_ms: float = 0.0
    max_ms: float = 0.0
    status_counts: Dict[str, int] = field(default_factory=dict)
    attempts: int = 0
    aborted: bool = False
    abort_reason: str = ""
    duration_s: float = 0.0
    sample_errors: List[str] = field(default_factory=list)


def compute_stats(samples: List[Sample], planned: int = 0) -> LoadStats:
    lat = [s.latency_ms for s in samples]
    errors = sum(1 for s in samples if s.error)
    counts: Dict[str, int] = {}
    for s in samples:
        key = str(s.status) if s.status is not None else "error"
        counts[key] = counts.get(key, 0) + 1
    details = []
    for s in samples:
        if s.error and s.detail and s.detail not in details:
            details.append(s.detail)
    return LoadStats(
        requests=len(samples), planned=planned, errors=errors,
        error_rate=(errors / len(samples)) if samples else 0.0,
        p50_ms=percentile(lat, 50), p95_ms=percentile(lat, 95), p99_ms=percentile(lat, 99),
        max_ms=max(lat) if lat else 0.0, status_counts=dict(sorted(counts.items())),
        attempts=sum(s.attempts for s in samples), sample_errors=details[:5])


def is_error(status: Optional[int], expect_status: Optional[List[int]]) -> bool:
    if status is None:
        return True
    if expect_status:
        return status not in expect_status
    return status >= 500


def run_load(target: str, load: Dict[str, Any], abort: Optional[Dict[str, Any]] = None,
             expect_status: Optional[List[int]] = None, scenario_name: str = "chaos",
             stop: Optional[threading.Event] = None) -> LoadStats:
    """Fires `requests` calls with `concurrency` workers; stops by itself if the abort criterion is exceeded."""
    url = target.rstrip("/") + str(load.get("path", "/"))
    method = str(load.get("method", "GET")).upper()
    total = int(load.get("requests", 100))
    conc = max(1, min(int(load.get("concurrency", 10)), total))
    timeout = float(load.get("client_timeout_s", 10))
    retries = int(load.get("retries", 0))
    mode = load.get("idempotency_key", "none")
    header = str(load.get("idempotency_header", "Idempotency-Key"))
    same_key = f"{scenario_name}-{uuid.uuid4()}"
    body = load.get("body")
    base_headers = {str(k): str(v) for k, v in (load.get("headers") or {}).items()}
    if isinstance(body, (dict, list)):
        data: Optional[bytes] = json.dumps(body).encode("utf-8")
    elif body is None:
        data = None
    else:
        data = str(body).encode("utf-8")

    stop = stop or threading.Event()
    lock = threading.Lock()
    samples: List[Sample] = []
    state = {"next": 0, "aborted": False, "reason": ""}
    min_req = int((abort or {}).get("min_requests", 20))
    opener = _opener(url)

    def one(idx: int) -> Sample:
        headers = dict(base_headers)
        if mode == "same":
            headers[header] = same_key
        elif mode == "unique":
            headers[header] = f"{scenario_name}-{idx}-{uuid.uuid4()}"  # the same one on every attempt
        start = time.perf_counter()
        status: Optional[int] = None
        detail = ""
        attempts = 0
        for attempt in range(retries + 1):
            attempts += 1
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    resp.read()
                    status, detail = resp.status, ""
            except urllib.error.HTTPError as exc:
                status, detail = exc.code, f"HTTP {exc.code}"
                exc.close()
            except Exception as exc:  # noqa: BLE001 - timeout, connection refused etc.
                status, detail = None, f"{type(exc).__name__}: {exc}"
            if not is_error(status, expect_status):
                break
            if status is not None and status < 500:
                break  # 4xx is not retried
            if stop.is_set():
                break
        latency = (time.perf_counter() - start) * 1000.0
        err = is_error(status, expect_status)
        if err and not detail:
            detail = f"status {status} not in expect_status"
        return Sample(status, latency, err, detail, attempts)

    def check_abort() -> None:
        if not abort or len(samples) < min_req:
            return
        errs = sum(1 for s in samples if s.error) / len(samples)
        p99 = percentile([s.latency_ms for s in samples], 99)
        reason = ""
        if "max_error_rate" in abort and errs > float(abort["max_error_rate"]):
            reason = f"partial error rate {errs:.1%} > {float(abort['max_error_rate']):.1%}"
        elif "max_p99_ms" in abort and p99 > float(abort["max_p99_ms"]):
            reason = f"partial p99 {p99:.0f} ms > {float(abort['max_p99_ms']):.0f} ms"
        if reason:
            state["aborted"], state["reason"] = True, f"{reason} after {len(samples)} responses"
            stop.set()

    def worker() -> None:
        while not stop.is_set():
            with lock:
                if state["next"] >= total:
                    return
                idx = state["next"]
                state["next"] += 1
            s = one(idx)
            with lock:
                samples.append(s)
                if not state["aborted"]:
                    check_abort()

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=conc) as pool:
        futures = [pool.submit(worker) for _ in range(conc)]
        for fut in futures:
            fut.result()
    stats = compute_stats(samples, total)
    stats.aborted, stats.abort_reason = state["aborted"], state["reason"]
    stats.duration_s = round(time.perf_counter() - t0, 3)
    return stats


# --------------------------------------------------------------------------- injectors


def run_cmd(cmd: Any, stdin: Optional[str] = None, timeout: float = 120.0, shell: bool = False) -> str:
    """Runs a command; raises RuntimeError if the exit code is not 0. Returns stdout."""
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, shell=shell)
    if proc.returncode != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(shlex.quote(c) for c in cmd)
        raise RuntimeError(f"command failed ({proc.returncode}): {shown}: {proc.stderr.strip()[:300]}")
    return proc.stdout


def docker_commands(f: Dict[str, Any]) -> Tuple[List[List[str]], List[List[str]]]:
    """(commands to inject, commands to undo) for a docker fault. Pure function."""
    action, c = f["action"], str(f["container"])
    undo_enabled = f.get("undo", True)
    do: List[List[str]] = []
    undo: List[List[str]] = []
    if action == "stop":
        do, undo = [["docker", "stop", c]], [["docker", "start", c]]
    elif action == "kill":
        do, undo = [["docker", "kill", "--signal", str(f.get("signal", "KILL")), c]], [["docker", "start", c]]
    elif action == "pause":
        do, undo = [["docker", "pause", c]], [["docker", "unpause", c]]
    elif action == "restart":
        do = [["docker", "restart", c]]
    elif action == "signal":
        do = [["docker", "kill", "--signal", str(f.get("signal", "TERM")), c]]
    elif action == "limit":
        cmd = ["docker", "update"]
        if f.get("memory"):
            cmd += ["--memory", str(f["memory"]), "--memory-swap", str(f["memory"])]
        if f.get("cpus"):
            cmd += ["--cpus", str(f["cpus"])]
        do = [cmd + [c]]
        rest = ["docker", "update"]
        if f.get("restore_memory"):
            rest += ["--memory", str(f["restore_memory"]), "--memory-swap", str(f["restore_memory"])]
        if f.get("restore_cpus"):
            rest += ["--cpus", str(f["restore_cpus"])]
        if len(rest) > 2:
            undo = [rest + [c]]
    else:
        raise ValueError(f"unknown docker action: {action}")
    return do, (undo if undo_enabled else [])


def kafka_command(f: Dict[str, Any]) -> Tuple[List[str], str]:
    """(command, stdin) to publish the messages of a kafka-publish fault. Pure function.

    Each stdin line is `key:value` (the separator is the first ':'); a message without a key becomes just `value`.
    `repeat` repeats the whole list (duplicates); `order: reverse` reverses it before repeating.
    With `via: docker:<container>`, `producer_cmd` changes the executable (default `kafka-console-producer`, from
    the Confluent images); in the apache/kafka image use `/opt/kafka/bin/kafka-console-producer.sh`.
    """
    via = str(f.get("via", "kcat"))
    broker = str(f.get("broker", "localhost:9092"))
    topic = str(f["topic"])
    msgs = list(f.get("messages") or [])
    if f.get("order", "as-is") == "reverse":
        msgs.reverse()
    msgs = msgs * max(1, int(f.get("repeat", 1)))
    lines = []
    for m in msgs:
        if isinstance(m, dict):
            value = m.get("value", "")
            value = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
            value = value.replace("\n", " ")
            lines.append(f"{m['key']}:{value}" if m.get("key") is not None else value)
        else:
            lines.append(str(m))
    has_keys = any(isinstance(m, dict) and m.get("key") is not None for m in msgs)
    if via == "kcat":
        cmd = ["kcat", "-P", "-b", broker, "-t", topic] + (["-K", ":"] if has_keys else [])
    elif via.startswith("docker:"):
        cmd = ["docker", "exec", "-i", via.split(":", 1)[1], str(f.get("producer_cmd") or "kafka-console-producer"),
               "--bootstrap-server", broker, "--topic", topic]
        if has_keys:
            cmd += ["--property", "parse.key=true", "--property", "key.separator=:"]
    else:
        raise ValueError(f"unknown via: {via}")
    return cmd, "\n".join(lines) + "\n"


def wiremock_mappings(f: Dict[str, Any], base_dir: str) -> List[Dict[str, Any]]:
    """Stubs of the wiremock fault: `mapping`/`mapping_file` can be a single stub or {"mappings": [...]}.

    `mapping_file` is relative to the scenario's directory.
    """
    if f.get("mapping"):
        data = f["mapping"]
    else:
        with open(os.path.join(base_dir, str(f["mapping_file"])), encoding="utf-8") as fh:
            data = json.load(fh)
    if isinstance(data, dict) and isinstance(data.get("mappings"), list):
        return list(data["mappings"])
    if isinstance(data, list):
        return list(data)
    return [data]


@dataclass
class Step:
    """An injected fault: description + how to undo it."""
    description: str
    undo: Optional[Callable[[], None]] = None
    undo_description: str = ""


def describe_fault(f: Dict[str, Any], scn: Dict[str, Any], idx: int) -> Tuple[List[str], List[str]]:
    """(actions, undo) as text, for --dry-run and the report. Executes nothing."""
    t = f["type"]
    tp = toxiproxy_url(scn)
    name = toxic_name(scn, idx)
    if t == "toxic":
        body = toxic_body(f, name)
        return ([f"POST {tp}/proxies/{f['proxy']}/toxics {json.dumps(body, ensure_ascii=False)}"],
                [f"DELETE {tp}/proxies/{f['proxy']}/toxics/{name}"])
    if t == "proxy-down":
        return ([f"POST {tp}/proxies/{f['proxy']} {{\"enabled\": false}}"],
                [f"POST {tp}/proxies/{f['proxy']} {{\"enabled\": true}}"])
    if t == "wiremock":
        src = "mapping" if f.get("mapping") else f"mapping_file {f.get('mapping_file')}"
        return [f"POST {str(f['url']).rstrip('/')}/__admin/mappings ({src})"], \
            [f"DELETE {str(f['url']).rstrip('/')}/__admin/mappings/<id> (each stub)",
             f"POST {str(f['url']).rstrip('/')}/__admin/scenarios/reset"]
    if t == "docker":
        do, undo = docker_commands(f)
        return [" ".join(shlex.quote(x) for x in c) for c in do], [" ".join(shlex.quote(x) for x in c) for c in undo]
    if t == "chaos-monkey":
        a = str(f["actuator"]).rstrip("/")
        acts = [f"POST {a}/enable", f"POST {a}/assaults {json.dumps(f.get('assaults') or {})}"]
        if f.get("watchers"):
            acts.append(f"POST {a}/watchers {json.dumps(f['watchers'])}")
        return acts, [f"POST {a}/disable"]
    if t == "kafka-publish":
        cmd, stdin = kafka_command(f)
        n = len(stdin.strip().splitlines())
        return [f"{' '.join(shlex.quote(x) for x in cmd)}  ({n} message(s) through stdin)"], []
    if t == "command":
        return [str(f["run"])], ([str(f["undo"])] if f.get("undo") else [])
    return [], []


def toxic_name(scn: Dict[str, Any], idx: int) -> str:
    return f"chaos-{scn.get('name', 'scenario')}-{idx}"


def toxic_body(f: Dict[str, Any], name: str) -> Dict[str, Any]:
    return {"name": name, "type": f["toxic"], "stream": f.get("stream", "downstream"),
            "toxicity": float(f.get("toxicity", 1.0)), "attributes": f.get("attributes") or {}}


def inject(f: Dict[str, Any], scn: Dict[str, Any], idx: int) -> List[Step]:
    """Injects a fault and returns the steps (each with its undo). Raises an exception if it cannot."""
    t = f["type"]
    tp = toxiproxy_url(scn)
    desc, undo_desc = describe_fault(f, scn, idx)
    if t == "toxic":
        name = toxic_name(scn, idx)
        http_ok("POST", f"{tp}/proxies/{f['proxy']}/toxics", toxic_body(f, name))
        return [Step(desc[0], lambda: http_ok("DELETE", f"{tp}/proxies/{f['proxy']}/toxics/{name}"), undo_desc[0])]
    if t == "proxy-down":
        http_ok("POST", f"{tp}/proxies/{f['proxy']}", {"enabled": False})
        return [Step(desc[0], lambda: http_ok("POST", f"{tp}/proxies/{f['proxy']}", {"enabled": True}),
                     undo_desc[0])]
    if t == "wiremock":
        base = str(f["url"]).rstrip("/")
        created: List[str] = []

        def _undo_wm() -> None:
            errors = []
            for mid in reversed(created):
                try:
                    http_ok("DELETE", f"{base}/__admin/mappings/{mid}")
                except Exception as exc:  # noqa: BLE001 - tries to delete them all
                    errors.append(str(exc))
            try:
                http_ok("POST", f"{base}/__admin/scenarios/reset")
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            if errors:
                raise RuntimeError("; ".join(errors))

        try:
            for mapping in wiremock_mappings(f, scn.get("_dir", ".")):
                resp = http_ok("POST", f"{base}/__admin/mappings", mapping)
                try:
                    returned = json.loads(resp.decode("utf-8") or "{}").get("id")
                except ValueError:
                    returned = None
                mid = mapping.get("id") or returned
                if not mid:
                    raise RuntimeError("WireMock did not return the mapping id")
                created.append(str(mid))
        except Exception:
            if created:
                _undo_wm()
            raise
        return [Step(f"{desc[0]} → id(s) {', '.join(created)}", _undo_wm,
                     "; ".join(f"DELETE {base}/__admin/mappings/{m}" for m in created)
                     + f"; POST {base}/__admin/scenarios/reset")]
    if t == "docker":
        do, undo = docker_commands(f)
        for c in do:
            run_cmd(c)

        def _undo() -> None:
            for c in undo:
                run_cmd(c)
        return [Step("; ".join(desc), _undo if undo else None, "; ".join(undo_desc))]
    if t == "chaos-monkey":
        a = str(f["actuator"]).rstrip("/")
        steps = [Step(f"POST {a}/enable", lambda: http_ok("POST", f"{a}/disable"), f"POST {a}/disable")]
        http_ok("POST", f"{a}/enable")
        try:
            http_ok("POST", f"{a}/assaults", f.get("assaults") or {})
            if f.get("watchers"):
                http_ok("POST", f"{a}/watchers", f["watchers"])
        except Exception:
            http_ok("POST", f"{a}/disable")
            raise
        return steps
    if t == "kafka-publish":
        cmd, stdin = kafka_command(f)
        run_cmd(cmd, stdin=stdin)
        return [Step(desc[0], None, "")]
    if t == "command":
        run_cmd(str(f["run"]), shell=True)
        undo_cmd = f.get("undo")
        return [Step(desc[0], (lambda: run_cmd(str(undo_cmd), shell=True)) if undo_cmd else None,
                     str(undo_cmd or ""))]
    raise ValueError(f"unknown fault type: {t}")


# --------------------------------------------------------------------------- invariants


def json_path(data: Any, path: str) -> Any:
    """Navigates `a.b.0.c` in dicts/lists."""
    cur = data
    for part in [p for p in str(path).split(".") if p != ""]:
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(part)
    return cur


def compare(value: float, inv: Dict[str, Any]) -> bool:
    ok = True
    if "expect" in inv:
        ok = ok and math.isclose(value, float(inv["expect"]))
    if "expect_min" in inv:
        ok = ok and value >= float(inv["expect_min"])
    if "expect_max" in inv:
        ok = ok and value <= float(inv["expect_max"])
    return ok


def expectation(inv: Dict[str, Any]) -> str:
    parts = []
    if "expect" in inv:
        parts.append(f"= {inv['expect']}")
    if "expect_min" in inv:
        parts.append(f">= {inv['expect_min']}")
    if "expect_max" in inv:
        parts.append(f"<= {inv['expect_max']}")
    return " and ".join(parts)


def wiremock_effects(spec: Dict[str, Any], journal: Dict[str, Any]) -> int:
    """How many times the partner applied the call, from WireMock's journal. Pure function.

    Only what the healthy stub answered with 2xx counts; calls with the same idempotency key count once, as in a partner
    that deduplicates. With `stub`, counts the calls that a failure stub answered instead.
    """
    count, keys = 0, set()
    header = str(spec.get("idempotency_header") or "Idempotency-Key").lower()
    for ev in journal.get("requests") or []:
        req, name = ev.get("request") or {}, str((ev.get("stubMapping") or {}).get("name") or "")
        path = str(req.get("url") or "").split("?")[0]
        if str(req.get("method")) != str(spec.get("method", "POST")) or not re.fullmatch(str(spec["path"]), path):
            continue
        if spec.get("contains") and str(spec["contains"]) not in str(req.get("body") or "") + str(req.get("url") or "") + json.dumps(req.get("headers") or {}):
            continue
        if spec.get("stub"):
            count += name == spec["stub"]
            continue
        status = int((ev.get("response") or ev.get("responseDefinition") or {}).get("status") or 0)
        if name.startswith("chaos-fault-") or not 200 <= status < 300:
            continue
        key = next((str(v) for k, v in (req.get("headers") or {}).items() if k.lower() == header), None)
        if key is None:
            count += 1
        else:
            keys.add(key)
    return count + len(keys)


def invariant_command(inv: Dict[str, Any]) -> str:
    if inv.get("wiremock"):
        w = inv["wiremock"]
        what = f"answered by {w['stub']}" if w.get("stub") else "applied"
        return f"WireMock journal {w['url']}: {w.get('method', 'POST')} {w['path']} {what}, with {w.get('contains', '(any)')}"
    if inv.get("sql"):
        return " ".join(shlex.quote(x) for x in ["psql", str(inv["dsn"]), "-tAc", str(inv["sql"])])
    if inv.get("http"):
        m, u = _split_http(inv["http"])
        return f"{m} {u}" + (f" → {inv['json_path']}" if inv.get("json_path") else "")
    return str(inv.get("command"))


def check_invariant(inv: Dict[str, Any]) -> Dict[str, Any]:
    """Runs an invariant: {name, value, expected, ok, error}."""
    res: Dict[str, Any] = {"name": inv.get("name"), "check": invariant_command(inv), "expected": expectation(inv),
                           "value": None, "ok": False, "error": ""}
    try:
        if inv.get("sql"):
            raw = run_cmd(["psql", str(inv["dsn"]), "-tAc", str(inv["sql"])], timeout=60).strip()
        elif inv.get("wiremock"):
            url = str(inv["wiremock"]["url"]).rstrip("/") + "/__admin/requests"
            raw = str(wiremock_effects(inv["wiremock"], json.loads(http_ok("GET", url).decode("utf-8"))))
        elif inv.get("http"):
            method, url = _split_http(inv["http"])
            raw_bytes = http_ok(method, url)
            data = json.loads(raw_bytes.decode("utf-8") or "null")
            raw = json_path(data, inv["json_path"]) if inv.get("json_path") else data
        else:
            raw = run_cmd(str(inv["command"]), shell=True, timeout=float(inv.get("timeout_s", 60))).strip()
        if isinstance(raw, str):
            lines = [ln for ln in raw.splitlines() if ln.strip()]
            raw = lines[-1].strip() if lines else ""
        value = float(raw)
        res["value"] = int(value) if value.is_integer() else value
        res["ok"] = compare(value, inv)
    except Exception as exc:  # noqa: BLE001 - any failure becomes an unverified invariant
        res["error"] = f"{type(exc).__name__}: {exc}"
    return res


# --------------------------------------------------------------------------- run


@dataclass
class RunReport:
    scenario: str
    hypothesis: str
    maturity: str
    target: str
    blast_radius: str = ""
    verdict: str = ""             # confirmed | refuted | no-go | error | plan
    exit_code: int = 0
    reasons: List[str] = field(default_factory=list)
    baseline: Optional[Dict[str, Any]] = None
    with_fault: Optional[Dict[str, Any]] = None
    limits: Dict[str, Any] = field(default_factory=dict)
    steady_state: Dict[str, Any] = field(default_factory=dict)
    faults: List[Dict[str, Any]] = field(default_factory=list)
    undo_failures: List[str] = field(default_factory=list)
    invariants: List[Dict[str, Any]] = field(default_factory=list)
    fault_checks: List[Dict[str, Any]] = field(default_factory=list)
    effects: List[Dict[str, Any]] = field(default_factory=list)
    failure_visible: List[Dict[str, Any]] = field(default_factory=list)
    success: Optional[Dict[str, Any]] = None
    settled: bool = True          # False = the message may still be in process
    plan: List[str] = field(default_factory=list)
    started_at: str = ""
    duration_s: float = 0.0


def _stats_ok(stats: LoadStats, limits: Dict[str, Any]) -> List[str]:
    out = []
    if "max_error_rate" in limits and stats.error_rate > float(limits["max_error_rate"]):
        out.append(f"error rate {stats.error_rate:.1%} > {float(limits['max_error_rate']):.1%}")
    if "max_p99_ms" in limits and stats.p99_ms > float(limits["max_p99_ms"]):
        out.append(f"p99 {stats.p99_ms:.0f} ms > {float(limits['max_p99_ms']):.0f} ms")
    return out


def check_effects(scn: Dict[str, Any], rep: "RunReport") -> None:
    """Polls until every effect is as expected or settle_s runs out; when they are, looks once more for late duplicates.

    A failure_visible with `final: true` (dead letter topic) also ends the wait: nothing else will redeliver the message.
    It is read in the background, because the Kafka tools take several seconds. Fills in rep.effects, failure_visible,
    success and settled (False = the message may still be in process and would disturb the next scenario).
    """
    specs, visible = scn.get("effects") or [], scn.get("failure_visible") or []
    final = [c for c in visible if c.get("final")]
    deadline = time.monotonic() + float(scn.get("settle_s", 0) or 0)

    def read() -> List[Dict[str, Any]]:
        return [dict(x, accessory=bool(sp.get("accessory")), wanted=sp["expect"]) for sp, x in zip(specs, pool.map(check_invariant, specs))]

    with ThreadPoolExecutor(max_workers=8) as pool:
        dead_letter: List[Any] = []
        in_dlt = False
        while True:
            rep.effects = read()
            left = deadline - time.monotonic()
            if all(e["ok"] for e in rep.effects):
                if left > 0:
                    time.sleep(min(5.0, left))
                    rep.effects = read()
                break
            if dead_letter and all(d.done() for d in dead_letter):
                in_dlt = any(d.result()["ok"] for d in dead_letter)
                dead_letter = []
            if in_dlt:
                rep.effects = read()                  # what was applied before the message got there
                break
            if left <= 0:
                break
            if final and not dead_letter:
                dead_letter = [pool.submit(check_invariant, c) for c in final]
            time.sleep(min(2.0, left))
        ok = all(e["ok"] for e in rep.effects)
        if not ok:                                    # with every effect in place there is no failure to look for
            rep.failure_visible = list(pool.map(check_invariant, visible))
        rep.success = check_invariant(scn["success"]) if scn.get("success") else None
        in_dlt = in_dlt or any(r["ok"] for c, r in zip(visible, rep.failure_visible) if c.get("final"))
        rep.settled = ok or in_dlt or bool(rep.success and rep.success["ok"])


def judge_effects(rep: "RunReport", all_or_nothing: bool = False) -> Tuple[Optional[str], List[str]]:
    """(verdict, reasons) for the effects of a long flow; verdict None = held.

    all_or_nothing: the partner refused for good, so "no effect at all, with the failure visible" is also right.
    """
    known = [e for e in rep.effects if not e["error"]]
    missing = [e for e in known if e["value"] < e["wanted"] and not e["accessory"]]
    repeated = [e for e in known if e["value"] > e["wanted"]]
    reasons = [f"effect '{e['name']}' not verified: {e['error']}" for e in rep.effects if e["error"]]
    reasons += [f"effect repeated: '{e['name']}' applied {e['value']} times (expected {e['wanted']})" for e in repeated]
    if known and len(known) == len(rep.effects) and all(e["value"] == 0 for e in known):
        reasons.append("no effect was applied: nothing was left halfway, but the message was not processed after the recovery")
    else:
        reasons += [f"effect missing: '{e['name']}' applied {e['value']} times (expected {e['wanted']})" for e in missing]
    verdict = "refuted" if reasons else None
    if missing:
        seen = [c["name"] for c in rep.failure_visible if c["ok"]]
        if rep.with_fault and rep.with_fault.get("error_rate", 0) > 0:
            seen.append("error returned to the client")
        blind = [c for c in rep.failure_visible if c["error"]]
        nothing = len(known) == len(rep.effects) and all(e["value"] == 0 for e in known)
        if all_or_nothing and nothing and seen and not (rep.success and rep.success["ok"]):
            return None, [f"no effect applied and the failure is visible: {', '.join(seen)}"]
        if rep.success and rep.success["ok"]:
            verdict = "silent-success"
            reasons.insert(0, "the flow says it finished, but there are effects missing")
        elif seen:
            reasons.append(f"the failure is visible: {', '.join(seen)}")
        elif blind:
            reasons += [f"failure_visible '{c['name']}' not verified: {c['error']}" for c in blind]
        else:
            verdict = "silent-success"
            reasons.insert(0, "effects missing and the failure shows up nowhere (failure_visible)")
    lost = [e["name"] for e in known if e["accessory"] and e["value"] < e["wanted"]]
    if lost:
        reasons.append(f"accessory step not applied: {', '.join(lost)} (does not refute)")
    return verdict, reasons


def build_plan(scn: Dict[str, Any], opts: argparse.Namespace) -> List[str]:
    plan = []
    load = None if opts.no_load else scn.get("load")
    if scn.get("steady_state") and load and not opts.skip_baseline:
        plan.append(f"baseline: {load.get('requests', 100)}× {str(load.get('method', 'GET')).upper()} "
                    f"{scn['target'].rstrip('/')}{load.get('path', '/')} without failure; go if "
                    f"{json.dumps(scn['steady_state'])}")
    faults = scn.get("faults") or []
    order = [i for i, f in enumerate(faults) if f.get("when", "before") == "before"] + \
        [i for i, f in enumerate(faults) if f.get("when") == "during"]
    for i in order:
        f = faults[i]
        acts, undo = describe_fault(f, scn, i)
        when = f.get("when", "before")
        prefix = f"fault {i + 1} ({f['type']}, {when}" + (f", +{f.get('delay_s', 0)}s" if when == "during" else "") + ")"
        plan += [f"{prefix}: {a}" for a in acts]
    if load:
        plan.append(f"load: {load.get('requests', 100)}× {str(load.get('method', 'GET')).upper()} "
                    f"{scn['target'].rstrip('/')}{load.get('path', '/')} concurrency {load.get('concurrency', 10)}, "
                    f"idempotency_key={load.get('idempotency_key', 'none')}, retries={load.get('retries', 0)}; "
                    f"abort if {json.dumps({k: v for k, v in (scn.get('abort') or {}).items()})}")
    else:
        plan.append(f"no load: holds the fault for {scn.get('hold_s', 0)} s")
    for i in reversed(order):
        _, undo = describe_fault(faults[i], scn, i)
        plan += [f"undo fault {i + 1}: {u}" for u in undo]
    for sect, label in (("fault_check", "during the fault"), ("effects", "effect"), ("failure_visible", "failure visible if")):
        plan += [f"{label} '{c.get('name')}': {invariant_command(c)} (expected {expectation(c)})" for c in scn.get(sect) or []]
    for inv in scn.get("invariants") or []:
        plan.append(f"invariant '{inv.get('name')}': {invariant_command(inv)} (expected {expectation(inv)})")
    if scn.get("assertions"):
        plan.append(f"assertions: {json.dumps(scn['assertions'])}")
    return plan


def run_scenario(scn: Dict[str, Any], opts: argparse.Namespace) -> RunReport:
    """Runs the whole scenario and returns the report (exit_code filled in)."""
    rep = RunReport(scenario=str(scn.get("name")), hypothesis=str(scn.get("hypothesis")),
                    maturity=str(scn.get("maturity")), target=str(scn.get("target")),
                    blast_radius=str(scn.get("blast_radius") or ""),
                    started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    t0 = time.perf_counter()
    rep.limits = dict(scn.get("assertions") or {})
    rep.steady_state = dict(scn.get("steady_state") or {})
    problems = validate(scn)
    if problems:
        rep.verdict, rep.exit_code, rep.reasons = "error", 2, [f"invalid scenario: {p}" for p in problems]
        return rep
    nogo = guard(scn, opts.allow_remote)
    if nogo:
        rep.verdict, rep.exit_code, rep.reasons = "no-go", 2, nogo
        return rep
    if opts.dry_run:
        rep.verdict, rep.plan = "plan", build_plan(scn, opts)
        return rep
    missing = missing_instance(scn)
    if missing:
        rep.verdict, rep.exit_code, rep.reasons = "no-go", 2, [missing]
        return rep

    load = None if opts.no_load else scn.get("load")
    expect_status = (scn.get("assertions") or {}).get("expect_status")
    name = str(scn.get("name"))
    target = str(scn["target"])

    # 1. baseline
    if scn.get("steady_state") and load and not opts.skip_baseline:
        base = run_load(target, load, None, expect_status, name)
        rep.baseline = asdict(base)
        out = _stats_ok(base, scn["steady_state"])
        if out:
            rep.verdict, rep.exit_code = "no-go", 2
            rep.reasons = [f"baseline outside the steady state (nothing was injected): {o}" for o in out]
            rep.duration_s = round(time.perf_counter() - t0, 3)
            return rep

    # 2–4. inject, load, undo
    faults = scn.get("faults") or []
    steps: List[Step] = []
    steps_lock = threading.Lock()
    stop = threading.Event()
    during_errors: List[str] = []
    threads: List[threading.Thread] = []
    interrupted = False
    error: Optional[str] = None

    def inject_logged(f: Dict[str, Any], i: int) -> None:
        new = inject(f, scn, i)
        with steps_lock:
            steps.extend(new)
            rep.faults.extend({"fault": i + 1, "type": f["type"], "action": s.description,
                               "undo": s.undo_description or "(no undo)", "undo_ok": None} for s in new)

    def during(f: Dict[str, Any], i: int) -> None:
        if stop.wait(float(f.get("delay_s", 0))):
            during_errors.append(f"fault {i + 1} ({f['type']}, when: during) was never injected: the load "
                                 f"finished before delay_s={f.get('delay_s', 0)}")
            return
        try:
            inject_logged(f, i)
        except Exception as exc:  # noqa: BLE001
            during_errors.append(f"fault {i + 1} ({f['type']}) was not injected: {exc}")

    try:
        for i, f in enumerate(faults):
            if f.get("when", "before") == "before":
                inject_logged(f, i)
        for i, f in enumerate(faults):
            if f.get("when") == "during":
                th = threading.Thread(target=during, args=(f, i), daemon=True)
                th.start()
                threads.append(th)
        if load:
            stats = run_load(target, load, scn.get("abort"), expect_status, name)
            rep.with_fault = asdict(stats)
            if not stats.aborted:       # asynchronous flow: the fault goes on while the workers process
                stop.wait(float(scn.get("hold_after_load_s", 0) or 0))
        else:
            stop.wait(float(scn.get("hold_s", 0) or 0))
        rep.fault_checks = [check_invariant(c) for c in scn.get("fault_check") or []]
    except KeyboardInterrupt:
        interrupted = True
        error = "interrupted (Ctrl+C) — faults undone"
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    finally:
        stop.set()
        for th in threads:
            th.join(timeout=30)
        with steps_lock:
            pending = list(steps)
        for step, entry in zip(reversed(pending), reversed(rep.faults)):
            if step.undo is None:
                continue
            try:
                step.undo()
                entry["undo_ok"] = True
            except BaseException as exc:  # noqa: BLE001 - records it and keeps undoing
                entry["undo_ok"] = False
                rep.undo_failures.append(f"{step.undo_description}: {type(exc).__name__}: {exc}")

    rep.reasons.extend(during_errors)
    # 5. invariants (after undoing)
    if not interrupted:
        if scn.get("effects"):
            check_effects(scn, rep)
        rep.invariants = [check_invariant(inv) for inv in scn.get("invariants") or []]
    rep.duration_s = round(time.perf_counter() - t0, 3)

    if error:
        rep.verdict, rep.exit_code = "error", 2
        rep.reasons.insert(0, f"experiment interrupted: {error}")
    else:
        refuted = []
        if rep.with_fault:
            if rep.with_fault["aborted"]:
                refuted.append(f"aborted: {rep.with_fault['abort_reason']}")
            st = LoadStats(**rep.with_fault)
            refuted += [f"assertion violated: {o}" for o in _stats_ok(st, rep.limits)]
        for inv in rep.invariants:
            if inv["error"]:
                refuted.append(f"invariant '{inv['name']}' not verified: {inv['error']}")
            elif not inv["ok"]:
                refuted.append(f"invariant violated: '{inv['name']}' = {inv['value']} (expected {inv['expected']})")
        refuted += during_errors
        flow_verdict, notes = judge_effects(rep, scn.get("outcome") == "all-or-nothing")
        rep.reasons = refuted + notes or ["assertions and invariants as expected"]
        rep.verdict, rep.exit_code = (flow_verdict or "refuted", 1) if refuted or flow_verdict else ("confirmed", 0)
        unproven = [c for c in rep.fault_checks if not c["ok"]]
        if unproven:                              # without proof that the fault hit, no result counts
            rep.verdict, rep.exit_code = "inconclusive", 2
            rep.reasons = [f"fault not confirmed: '{c['name']}' = {c['value']} (expected {c['expected']})"
                           + (f": {c['error']}" if c["error"] else "") for c in unproven] + rep.reasons
    if not rep.settled:
        rep.reasons.append("not settled: the message may still be in process; recreate the environment before the next scenario")
    if rep.undo_failures:
        rep.exit_code = 2
        rep.reasons.insert(0, "FAILED TO UNDO — the environment may still have the fault injected; "
                              "undo it manually")
    return rep


# --------------------------------------------------------------------------- report


def _fmt_rate(st: Optional[Dict[str, Any]]) -> str:
    return f"{st['error_rate']:.1%}" if st else "—"


def _fmt_ms(st: Optional[Dict[str, Any]], key: str) -> str:
    return f"{st[key]:.0f} ms" if st else "—"


def _fmt_status(st: Optional[Dict[str, Any]]) -> str:
    return ", ".join(f"{k}: {v}" for k, v in st["status_counts"].items()) if st else "—"


VERDICT_LABEL = {"confirmed": "HYPOTHESIS CONFIRMED", "refuted": "HYPOTHESIS REFUTED", "no-go": "NO-GO",
                 "silent-success": "SILENT SUCCESS", "inconclusive": "INCONCLUSIVE",
                 "error": "ERROR", "plan": "PLAN (dry-run, nothing executed)"}


def render_report(rep: RunReport, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(asdict(rep), ensure_ascii=False, indent=2) + "\n"
    b, w = rep.baseline, rep.with_fault
    if fmt == "markdown":
        out = [f"# Experiment: {rep.scenario}", "",
               f"- **Hypothesis:** {rep.hypothesis}",
               f"- **Target:** {rep.target} · **Maturity:** {rep.maturity}"
               + (f" · **Blast radius:** {rep.blast_radius}" if rep.blast_radius else ""),
               f"- **Start:** {rep.started_at} · **Duration:** {rep.duration_s:.1f} s", ""]
        if rep.undo_failures:
            out += ["> **WARNING — FAILED TO UNDO:**", ""] + [f"> - {u}" for u in rep.undo_failures] + [""]
        if rep.plan:
            out += ["## Plan", ""] + [f"{i}. {s}" for i, s in enumerate(rep.plan, 1)] + [""]
        if b or w:
            lim, ss = rep.limits, rep.steady_state
            out += ["## Before × after", "",
                    "| Metric | Before (baseline) | After (with fault) | Limit (assertion) |", "|---|---|---|---|",
                    f"| Requests | {b['requests'] if b else '—'} | "
                    f"{(str(w['requests']) + ' of ' + str(w['planned'])) if w else '—'} | |",
                    f"| Error rate | {_fmt_rate(b)} | {_fmt_rate(w)} | "
                    f"{('< ' + format(lim['max_error_rate'], '.1%')) if 'max_error_rate' in lim else ''} |",
                    f"| p50 | {_fmt_ms(b, 'p50_ms')} | {_fmt_ms(w, 'p50_ms')} | |",
                    f"| p95 | {_fmt_ms(b, 'p95_ms')} | {_fmt_ms(w, 'p95_ms')} | |",
                    f"| p99 | {_fmt_ms(b, 'p99_ms')} | {_fmt_ms(w, 'p99_ms')} | "
                    f"{('< ' + str(lim['max_p99_ms']) + ' ms') if 'max_p99_ms' in lim else ''} |",
                    f"| Status | {_fmt_status(b)} | {_fmt_status(w)} | |", ""]
            if ss:
                out += [f"Steady state required in the baseline: {json.dumps(ss)}", ""]
            if w and w.get("aborted"):
                out += [f"**Load aborted:** {w['abort_reason']}", ""]
            if w and w.get("sample_errors"):
                out += ["Error examples: " + "; ".join(f"`{e}`" for e in w["sample_errors"]), ""]
        if rep.faults:
            out += ["## Injected faults", "", "| # | Type | Action | Undo | Undone? |", "|---|---|---|---|---|"]
            for f in rep.faults:
                ok = {True: "yes", False: "**NO**", None: "n/a"}[f["undo_ok"]]
                out.append(f"| {f['fault']} | {f['type']} | `{f['action']}` | `{f['undo']}` | {ok} |")
            out.append("")
        if rep.effects:
            out += ["## Effects of the flow", "", "| Step | Applied | Expected | Result |", "|---|---|---|---|"]
            for e in rep.effects:
                res = "**ERROR**: " + e["error"] if e["error"] else "ok" if e["ok"] else \
                    "**REPEATED**" if e["value"] > e["wanted"] else "missing (accessory)" if e["accessory"] else "**MISSING**"
                out.append(f"| {e['name']} | {e['value'] if e['value'] is not None else '—'} | {e['wanted']} | {res} |")
            out.append("")
        checks = [("during the fault", c) for c in rep.fault_checks] + [("failure visible", c) for c in rep.failure_visible] + \
            ([("success claimed", rep.success)] if rep.success else [])
        if checks:
            out += ["## Checks", "", "| When | Check | Value | Expected | Result |", "|---|---|---|---|---|"]
            out += [f"| {when} | {c['name']} | {c['value'] if c['value'] is not None else '—'} | {c['expected']} | "
                    f"{'**ERROR**: ' + c['error'] if c['error'] else 'yes' if c['ok'] else 'no'} |" for when, c in checks] + [""]
        if rep.invariants:
            out += ["## Invariants", "", "| Invariant | Value | Expected | Result |", "|---|---|---|---|"]
            for inv in rep.invariants:
                res = "ok" if inv["ok"] else ("**ERROR**: " + inv["error"] if inv["error"] else "**VIOLATED**")
                out.append(f"| {inv['name']} | {inv['value'] if inv['value'] is not None else '—'} | "
                           f"{inv['expected']} | {res} |")
            out.append("")
        out += ["## Verdict", "", f"**{VERDICT_LABEL.get(rep.verdict, rep.verdict)}** (exit {rep.exit_code})", ""]
        out += [f"- {r}" for r in rep.reasons] + [""]
        return "\n".join(out)

    out = [f"scenario: {rep.scenario}  ({rep.maturity}, target {rep.target})", f"hypothesis: {rep.hypothesis}"]
    if rep.undo_failures:
        out += ["!!! FAILED TO UNDO !!!"] + [f"    {u}" for u in rep.undo_failures]
    if rep.plan:
        out += ["plan (nothing was executed):"] + [f"  {i}. {s}" for i, s in enumerate(rep.plan, 1)]
    for label, st in (("baseline", b), ("with fault", w)):
        if st:
            out.append(f"{label:10}: {st['requests']} req, error {st['error_rate']:.1%}, p50 {st['p50_ms']:.0f} ms, "
                       f"p95 {st['p95_ms']:.0f} ms, p99 {st['p99_ms']:.0f} ms, status {_fmt_status(st)}"
                       + (f"  [ABORTED: {st['abort_reason']}]" if st.get("aborted") else ""))
    for f in rep.faults:
        ok = {True: "undone", False: "NOT UNDONE", None: "no undo"}[f["undo_ok"]]
        out.append(f"fault {f['fault']} ({f['type']}): {f['action']} → {ok}")
    for c in rep.fault_checks:
        out.append(f"during the fault '{c['name']}': {c['value']} → {'yes' if c['ok'] else 'NO ' + c['error']}")
    for e in rep.effects:
        out.append(f"effect '{e['name']}': applied {e['value']} times (expected {e['wanted']}) → {'ok' if e['ok'] else 'NOT OK ' + e['error']}")
    for inv in rep.invariants:
        res = "ok" if inv["ok"] else (f"ERROR {inv['error']}" if inv["error"] else "VIOLATED")
        out.append(f"invariant '{inv['name']}': {inv['value']} (expected {inv['expected']}) → {res}")
    out.append(f"verdict: {VERDICT_LABEL.get(rep.verdict, rep.verdict)} (exit {rep.exit_code})")
    out += [f"  - {r}" for r in rep.reasons]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- CLI


def emit(text: str, output: Optional[str]) -> None:
    if output:
        with open(output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"report written to {output}")
    else:
        sys.stdout.write(text)


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        scn = load_scenario(args.file)
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    problems = validate(scn)
    if args.format == "json":
        emit(json.dumps({"file": args.file, "ok": not problems, "problems": problems}, ensure_ascii=False,
                        indent=2) + "\n", args.output)
    else:
        text = "".join(f"PROBLEM {p}\n" for p in problems)
        text += f"{args.file}: {'ok' if not problems else str(len(problems)) + ' problem(s)'}\n"
        emit(text, args.output)
    return 1 if problems else 0


def cmd_run(args: argparse.Namespace) -> int:
    try:
        scn = load_scenario(args.file)
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    rep = run_scenario(scn, args)
    emit(render_report(rep, args.format), args.output)
    return rep.exit_code


def cmd_flow(args: argparse.Namespace) -> int:
    try:
        flow = load_scenario(args.file)
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    problems = flow_plan.validate_flow(flow)
    if problems:
        print("".join(f"PROBLEM {p}\n" for p in problems) + f"{args.file}: {len(problems)} problem(s)")
        return 1
    scenarios = flow_plan.expand(flow, args.level)
    for scn in scenarios:
        problems += [f"{scn['name']}: {p}" for p in validate(scn)]
    if problems:
        print("".join(f"PROBLEM {p}\n" for p in problems))
        return 1
    if args.flow_cmd == "expand":
        os.makedirs(args.out, exist_ok=True)
        head = f"{flow_plan.MARKER} from {os.path.basename(args.file)}. Edit the flow, not this file.\n"
        for old in os.listdir(args.out):                      # what an earlier expansion of this flow left behind
            path = os.path.join(args.out, old)
            if old.startswith(flow["name"] + "-") and old.endswith(".yaml"):
                with open(path, encoding="utf-8") as fh:
                    stale = fh.readline() == head
                if stale:
                    os.remove(path)
        for scn in scenarios:
            with open(os.path.join(args.out, scn["name"] + ".yaml"), "w", encoding="utf-8") as fh:
                fh.write(head + flow_plan.to_yaml(scn))
    sys.stdout.write(flow_plan.coverage(flow, scenarios, args.level))
    return 0


def cmd_unmatched(args: argparse.Namespace) -> int:
    """Calls the app made that no stub answered: a new integration, or a URL/contract that changed."""
    try:
        data = json.loads(http_ok("GET", args.wiremock.rstrip("/") + "/__admin/requests/unmatched").decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - a project without WireMock is not a problem
        print(f"WireMock not read: {exc}", file=sys.stderr)
        return 0
    calls = {f"{r.get('method')} {str(r.get('url') or '').split('?')[0]}" for r in data.get("requests") or []}
    sys.stdout.write("".join(c + "\n" for c in sorted(calls)))
    return 0


def cmd_toxic(args: argparse.Namespace) -> int:
    tp = args.toxiproxy.rstrip("/")
    if not is_local(tp) and not args.allow_remote:
        print(f"error: Toxiproxy outside localhost ({tp}) requires --allow-remote", file=sys.stderr)
        return 2
    try:
        if args.toxic_cmd == "list":
            data = json.loads(http_ok("GET", f"{tp}/proxies").decode("utf-8") or "{}")
            if args.format == "json":
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0
            if not data:
                print("no proxies")
            for name, px in sorted(data.items()):
                print(f"{name}: {px.get('listen')} → {px.get('upstream')} "
                      f"({'active' if px.get('enabled', True) else 'DISABLED'})")
                for t in px.get("toxics") or []:
                    print(f"    toxic {t.get('name')}: {t.get('type')} {t.get('stream')} "
                          f"toxicity={t.get('toxicity')} {json.dumps(t.get('attributes') or {})}")
        elif args.toxic_cmd == "add":
            attrs: Dict[str, Any] = {}
            for kv in args.attr or []:
                k, _, v = kv.partition("=")
                try:
                    attrs[k] = int(v)
                except ValueError:
                    try:
                        attrs[k] = float(v)
                    except ValueError:
                        attrs[k] = v
            name = args.name or f"{args.type}_{args.stream}"
            body = {"name": name, "type": args.type, "stream": args.stream, "toxicity": args.toxicity,
                    "attributes": attrs}
            http_ok("POST", f"{tp}/proxies/{args.proxy}/toxics", body)
            print(f"toxic {name} created on {args.proxy}")
        elif args.toxic_cmd == "remove":
            http_ok("DELETE", f"{tp}/proxies/{args.proxy}/toxics/{args.name}")
            print(f"toxic {args.name} removed from {args.proxy}")
        elif args.toxic_cmd == "reset":
            http_ok("POST", f"{tp}/reset")
            print("Toxiproxy reset: toxics removed and proxies re-enabled")
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Controlled failure experiments (resilience skill).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scenario", help="validates or runs a YAML scenario")
    scs = sc.add_subparsers(dest="scenario_cmd", required=True)
    v = scs.add_parser("validate", help="checks the scenario without touching anything")
    v.add_argument("file")
    v.add_argument("--format", choices=["text", "json"], default="text")
    v.add_argument("--output")
    v.set_defaults(func=cmd_validate)
    r = scs.add_parser("run", help="baseline → inject → load → undo → assertions and invariants")
    r.add_argument("file")
    r.add_argument("--dry-run", action="store_true", help="shows the plan without executing anything")
    r.add_argument("--allow-remote", action="store_true",
                   help="allows a target outside localhost (requires maturity L3+; only with explicit confirmation)")
    r.add_argument("--no-load", action="store_true", help="fires no load; holds the fault for hold_s")
    r.add_argument("--skip-baseline", action="store_true", help="skips the steady state measurement")
    r.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    r.add_argument("--output")
    r.set_defaults(func=cmd_run)
    fl = sub.add_parser("flow", help="long flow: one scenario per step and failure")
    fls = fl.add_subparsers(dest="flow_cmd", required=True)
    for nm, hlp in (("validate", "checks that every step has a failure or a reason not to"), ("expand", "writes the scenarios")):
        p = fls.add_parser(nm, help=hlp)
        p.add_argument("file")
        p.add_argument("--level", choices=["essential", "full"], default="essential")
        if nm == "expand":
            p.add_argument("--out", required=True, help="scenarios directory")
        p.set_defaults(func=cmd_flow)
    um = sub.add_parser("unmatched", help="calls that no WireMock stub answered")
    um.add_argument("--wiremock", default="http://localhost:8089")
    um.set_defaults(func=cmd_unmatched)
    t = sub.add_parser("toxic", help="manual control of Toxiproxy")
    ts = t.add_subparsers(dest="toxic_cmd", required=True)
    for nm in ("list", "add", "remove", "reset"):
        p = ts.add_parser(nm)
        p.add_argument("--toxiproxy", default=DEFAULT_TOXIPROXY)
        p.add_argument("--allow-remote", action="store_true")
        p.add_argument("--format", choices=["text", "json"], default="text")
        if nm in ("add", "remove"):
            p.add_argument("--proxy", required=True)
        if nm == "add":
            p.add_argument("--type", required=True, choices=TOXIC_TYPES)
            p.add_argument("--name")
            p.add_argument("--stream", default="downstream", choices=["downstream", "upstream"])
            p.add_argument("--toxicity", type=float, default=1.0)
            p.add_argument("--attr", action="append", help="attribute k=v (repeatable), e.g. --attr latency=3000")
        if nm == "remove":
            p.add_argument("--name", required=True)
        p.set_defaults(func=cmd_toxic)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
