#!/usr/bin/env python3
"""Experimentos de falha controlados para a skill resilience — sem dependências externas.

    python chaos.py scenario validate <cenario.yaml> [--format text|json]
    python chaos.py scenario run <cenario.yaml> [--dry-run] [--allow-remote] [--no-load] [--skip-baseline]
                                               [--format text|json|markdown] [--output ARQ]
    python chaos.py toxic list|add|remove|reset [--toxiproxy URL] ...

O formato do cenário é o de templates/scenarios/*.yaml (hipótese, maturity, steady_state, abort, faults, load,
assertions, invariants). O `run` executa:

  1. validação + guard (hosts locais; L3+ exige --allow-remote e blast_radius);
  2. baseline (steady state) sem falha → go/no-go;
  3. injeção das falhas `when: before` (Toxiproxy, proxy-down, WireMock, Docker, Chaos Monkey, Kafka, comando);
  4. carga concorrente (as falhas `when: during` entram depois de `delay_s`), com aborto automático;
  5. desfaz TUDO em ordem reversa num `finally` (inclusive Ctrl+C ou exceção);
  6. asserções sobre a carga com falha e invariantes de negócio (sql via psql, http + json_path, comando).

Códigos de saída — validate: 0 ok, 1 problemas, 2 YAML inválido/ilegível. run: 0 hipótese confirmada,
1 refutada (asserção, invariante ou aborto), 2 entrada inválida, no-go (baseline fora do steady state, alvo
remoto sem permissão), erro ao injetar/carregar ou falha ao desfazer (ambiente possivelmente sujo).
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
import res_yaml  # noqa: E402

MATURITIES = ("L1", "L2", "L3", "L4")
FAULT_TYPES = ("toxic", "proxy-down", "wiremock", "docker", "chaos-monkey", "kafka-publish", "command")
TOXIC_TYPES = ("latency", "timeout", "reset_peer", "bandwidth", "slicer", "limit_data", "slow_close", "down")
DOCKER_ACTIONS = ("stop", "kill", "pause", "restart", "signal", "limit")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}
WRITE_METHODS = ("POST", "PUT", "PATCH")
DEFAULT_TOXIPROXY = "http://localhost:8474"


class ScenarioError(Exception):
    """Cenário ilegível ou estruturalmente inválido (exit 2)."""


# --------------------------------------------------------------------------- leitura e validação


def load_scenario(path: str) -> Dict[str, Any]:
    """Lê o YAML do cenário. Lança ScenarioError se não der para ler ou se não for um mapa."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise ScenarioError(f"não consegui ler {path}: {exc}") from exc
    try:
        data = res_yaml.load(text)
    except Exception as exc:  # noqa: BLE001 - PyYAML ou parser mínimo
        raise ScenarioError(f"YAML inválido em {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ScenarioError(f"{path}: o cenário precisa ser um mapa YAML (chave: valor) no topo")
    data.setdefault("_dir", os.path.dirname(os.path.abspath(path)))
    return data


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(scn: Dict[str, Any]) -> List[str]:
    """Lista de problemas do cenário (vazia = ok). Não toca em nada."""
    p: List[str] = []
    for key in ("name", "maturity", "target", "hypothesis", "abort"):
        if scn.get(key) in (None, "", {}):
            p.append(f"campo obrigatório ausente: {key}")
    hyp = str(scn.get("hypothesis") or "")
    if hyp and not re.search(r"\d", hyp):
        p.append("hipótese sem número: diga o limite mensurável (ex.: 'p99 < 1500 ms e erro < 1%')")
    mat = scn.get("maturity")
    if mat is not None and mat not in MATURITIES:
        p.append(f"maturity inválida: {mat!r} (use L1, L2, L3 ou L4)")
    if mat in ("L3", "L4") and not scn.get("blast_radius"):
        p.append(f"maturity {mat} exige blast_radius (o que pode ser afetado e quanto)")
    target = scn.get("target")
    if target and not str(target).startswith(("http://", "https://")):
        p.append(f"target precisa ser uma URL http(s): {target!r}")
    if mat in ("L1", "L2"):
        remote = [u for _, u in scenario_urls(scn) if u and not is_local(u)]
        if remote:
            p.append(f"maturity {mat} com URL fora de localhost ({', '.join(remote)}): use L3+ com blast_radius "
                     "ou aponte para o ambiente local")

    abort = scn.get("abort")
    if abort is not None and not isinstance(abort, dict):
        p.append("abort precisa ser um mapa (max_error_rate, max_p99_ms, min_requests)")
    elif isinstance(abort, dict) and abort:
        if "max_error_rate" not in abort and "max_p99_ms" not in abort:
            p.append("abort sem critério: defina max_error_rate e/ou max_p99_ms")
        for k in ("max_error_rate", "max_p99_ms", "min_requests"):
            if k in abort and not _num(abort[k]):
                p.append(f"abort.{k} precisa ser numérico")
    for sect in ("steady_state", "assertions"):
        val = scn.get(sect)
        if val is not None and not isinstance(val, dict):
            p.append(f"{sect} precisa ser um mapa")
        elif isinstance(val, dict):
            for k in ("max_error_rate", "max_p99_ms"):
                if k in val and not _num(val[k]):
                    p.append(f"{sect}.{k} precisa ser numérico")
            if sect == "assertions" and "expect_status" in val and not (
                    isinstance(val["expect_status"], list) and all(isinstance(s, int) for s in val["expect_status"])):
                p.append("assertions.expect_status precisa ser uma lista de códigos HTTP")

    faults = scn.get("faults", [])
    if faults is None:
        faults = []
    if not isinstance(faults, list):
        p.append("faults precisa ser uma lista")
        faults = []
    for i, f in enumerate(faults):
        p.extend(f"faults[{i}]: {msg}" for msg in _validate_fault(f))

    load = scn.get("load")
    if load is not None and not isinstance(load, dict):
        p.append("load precisa ser um mapa")
        load = None
    if load:
        method = str(load.get("method", "GET")).upper()
        if not str(load.get("path", "")).startswith("/"):
            p.append("load.path precisa começar com '/'")
        for k in ("requests", "concurrency"):
            if k in load and (not isinstance(load[k], int) or isinstance(load[k], bool) or load[k] < 1):
                p.append(f"load.{k} precisa ser inteiro >= 1")
        if load.get("idempotency_key", "none") not in ("none", "same", "unique"):
            p.append("load.idempotency_key precisa ser none, same ou unique")
        if method in WRITE_METHODS and not scn.get("invariants"):
            p.append(f"carga {method} sem invariants: '200' não prova nada — cheque a regra de negócio "
                     "(ex.: count de cobranças por pedido) depois da falha")

    invs = scn.get("invariants") or []
    if not isinstance(invs, list):
        p.append("invariants precisa ser uma lista")
        invs = []
    for i, inv in enumerate(invs):
        p.extend(f"invariants[{i}]: {msg}" for msg in _validate_invariant(inv))
    if not scn.get("assertions") and not invs:
        p.append("nada a verificar: defina assertions e/ou invariants")
    if "hold_after_load_s" in scn and not _num(scn["hold_after_load_s"]):
        p.append("hold_after_load_s precisa ser numérico")
    return p


def _validate_fault(f: Any) -> List[str]:
    if not isinstance(f, dict):
        return ["cada falha precisa ser um mapa"]
    t = f.get("type")
    if t not in FAULT_TYPES:
        return [f"tipo de falha desconhecido: {t!r} (use {', '.join(FAULT_TYPES)})"]
    p: List[str] = []
    need = {"toxic": ("proxy", "toxic"), "proxy-down": ("proxy",), "wiremock": ("url",),
            "docker": ("action", "container"), "chaos-monkey": ("actuator",),
            "kafka-publish": ("topic", "messages"), "command": ("run",)}[t]
    p += [f"{t} sem '{k}'" for k in need if not f.get(k)]
    if t == "toxic" and f.get("toxic") and f["toxic"] not in TOXIC_TYPES:
        p.append(f"toxic desconhecido: {f['toxic']!r}")
    if t == "toxic" and f.get("stream", "downstream") not in ("downstream", "upstream"):
        p.append("stream precisa ser downstream ou upstream")
    if t == "wiremock" and not (f.get("mapping") or f.get("mapping_file")):
        p.append("wiremock sem mapping nem mapping_file")
    if t == "docker" and f.get("action") and f["action"] not in DOCKER_ACTIONS:
        p.append(f"ação docker desconhecida: {f['action']!r}")
    if t == "docker" and f.get("action") == "limit" and not (f.get("memory") or f.get("cpus")):
        p.append("docker limit sem memory nem cpus")
    if t == "kafka-publish":
        via = str(f.get("via", "kcat"))
        if via != "kcat" and not via.startswith("docker:"):
            p.append("via precisa ser kcat ou docker:<contêiner>")
        if via == "kcat" and not f.get("broker"):
            p.append("kafka-publish via kcat sem broker")
        if f.get("order", "as-is") not in ("as-is", "reverse"):
            p.append("order precisa ser as-is ou reverse")
        if f.get("messages") is not None and not isinstance(f.get("messages"), list):
            p.append("messages precisa ser uma lista")
    if f.get("when", "before") not in ("before", "during"):
        p.append("when precisa ser before ou during")
    if "delay_s" in f and not _num(f["delay_s"]):
        p.append("delay_s precisa ser numérico")
    return p


def _validate_invariant(inv: Any) -> List[str]:
    if not isinstance(inv, dict):
        return ["cada invariante precisa ser um mapa"]
    p: List[str] = []
    if not inv.get("name"):
        p.append("invariante sem name")
    kinds = [k for k in ("sql", "http", "command") if inv.get(k)]
    if len(kinds) != 1:
        p.append("defina exatamente um de sql, http ou command")
    if "sql" in kinds and not inv.get("dsn"):
        p.append("invariante sql sem dsn")
    exp = [k for k in ("expect", "expect_min", "expect_max") if k in inv]
    if not exp:
        p.append("defina expect, expect_min ou expect_max")
    p += [f"{k} precisa ser numérico" for k in exp if not _num(inv[k])]
    if "timeout_s" in inv and not _num(inv["timeout_s"]):
        p.append("timeout_s precisa ser numérico")
    return p


# --------------------------------------------------------------------------- guard


def is_local(url: str) -> bool:
    """True se o host da URL é local (localhost, 127.0.0.1, ::1, 0.0.0.0, host.docker.internal, *.localhost)."""
    host = (urlparse(url).hostname or "").lower()
    return host in LOCAL_HOSTS or host.endswith(".localhost")


def scenario_urls(scn: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(origem, url) de todas as URLs que o cenário vai tocar."""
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
    return urls


def guard(scn: Dict[str, Any], allow_remote: bool) -> List[str]:
    """Motivos de no-go (vazio = pode rodar)."""
    reasons = []
    high = scn.get("maturity") in ("L3", "L4")
    if high and not allow_remote:
        reasons.append(f"maturity {scn.get('maturity')} exige --allow-remote (só com confirmação explícita)")
    remote = [(src, u) for src, u in scenario_urls(scn) if not is_local(u)]
    if remote and not (high and allow_remote):
        for src, u in remote:
            reasons.append(f"{src} fora de localhost ({u}): exige maturity L3+ e --allow-remote")
    return reasons


def toxiproxy_url(scn: Dict[str, Any]) -> str:
    return str(scn.get("toxiproxy") or DEFAULT_TOXIPROXY).rstrip("/")


def _split_http(spec: str) -> Tuple[str, str]:
    parts = str(spec).split(None, 1)
    if len(parts) == 2 and parts[0].isalpha() and parts[0].isupper():
        return parts[0], parts[1].strip()
    return "GET", str(spec).strip()


# --------------------------------------------------------------------------- HTTP


def _opener(url: str) -> urllib.request.OpenerDirector:
    # hosts locais nunca passam por proxy do ambiente
    return urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_local(url) \
        else urllib.request.build_opener()


def http_call(method: str, url: str, body: Any = None, headers: Optional[Dict[str, str]] = None,
              timeout: float = 10.0) -> Tuple[int, bytes]:
    """Chamada HTTP simples. Devolve (status, corpo); status HTTP de erro não lança exceção."""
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
    """Como http_call, mas lança RuntimeError em status >= 400."""
    status, data = http_call(method, url, body, timeout=timeout)
    if status >= 400:
        raise RuntimeError(f"{method} {url} → HTTP {status}: {data[:200].decode('utf-8', 'replace')}")
    return data


# --------------------------------------------------------------------------- carga


@dataclass
class Sample:
    status: Optional[int]
    latency_ms: float
    error: bool
    detail: str = ""
    attempts: int = 1


def percentile(values: List[float], pct: float) -> float:
    """Percentil por nearest-rank (0 se vazio)."""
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
        key = str(s.status) if s.status is not None else "erro"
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
    """Dispara `requests` chamadas com `concurrency` workers; para sozinho se o critério de aborto estourar."""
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
            headers[header] = f"{scenario_name}-{idx}-{uuid.uuid4()}"  # a mesma em todas as tentativas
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
            except Exception as exc:  # noqa: BLE001 - timeout, conexão recusada etc.
                status, detail = None, f"{type(exc).__name__}: {exc}"
            if not is_error(status, expect_status):
                break
            if status is not None and status < 500:
                break  # 4xx não se repete
            if stop.is_set():
                break
        latency = (time.perf_counter() - start) * 1000.0
        err = is_error(status, expect_status)
        if err and not detail:
            detail = f"status {status} fora de expect_status"
        return Sample(status, latency, err, detail, attempts)

    def check_abort() -> None:
        if not abort or len(samples) < min_req:
            return
        errs = sum(1 for s in samples if s.error) / len(samples)
        p99 = percentile([s.latency_ms for s in samples], 99)
        reason = ""
        if "max_error_rate" in abort and errs > float(abort["max_error_rate"]):
            reason = f"taxa de erro parcial {errs:.1%} > {float(abort['max_error_rate']):.1%}"
        elif "max_p99_ms" in abort and p99 > float(abort["max_p99_ms"]):
            reason = f"p99 parcial {p99:.0f} ms > {float(abort['max_p99_ms']):.0f} ms"
        if reason:
            state["aborted"], state["reason"] = True, f"{reason} após {len(samples)} respostas"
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


# --------------------------------------------------------------------------- injetores


def run_cmd(cmd: Any, stdin: Optional[str] = None, timeout: float = 120.0, shell: bool = False) -> str:
    """Executa um comando; lança RuntimeError se o código de saída não for 0. Devolve o stdout."""
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, shell=shell)
    if proc.returncode != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(shlex.quote(c) for c in cmd)
        raise RuntimeError(f"comando falhou ({proc.returncode}): {shown}: {proc.stderr.strip()[:300]}")
    return proc.stdout


def docker_commands(f: Dict[str, Any]) -> Tuple[List[List[str]], List[List[str]]]:
    """(comandos para injetar, comandos para desfazer) de uma falha docker. Função pura."""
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
        raise ValueError(f"ação docker desconhecida: {action}")
    return do, (undo if undo_enabled else [])


def kafka_command(f: Dict[str, Any]) -> Tuple[List[str], str]:
    """(comando, stdin) para publicar as mensagens de uma falha kafka-publish. Função pura.

    Cada linha do stdin é `key:value` (o separador é o primeiro ':'); mensagem sem key vira só `value`.
    `repeat` repete a lista inteira (duplicatas); `order: reverse` inverte antes de repetir.
    Com `via: docker:<contêiner>`, `producer_cmd` troca o executável (padrão `kafka-console-producer`, das
    imagens Confluent); na imagem apache/kafka use `/opt/kafka/bin/kafka-console-producer.sh`.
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
        raise ValueError(f"via desconhecido: {via}")
    return cmd, "\n".join(lines) + "\n"


def wiremock_mappings(f: Dict[str, Any], base_dir: str) -> List[Dict[str, Any]]:
    """Stubs da falha wiremock: `mapping`/`mapping_file` pode ser um stub único ou {"mappings": [...]}.

    `mapping_file` é relativo ao diretório do cenário.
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
    """Uma falha injetada: descrição + como desfazer."""
    description: str
    undo: Optional[Callable[[], None]] = None
    undo_description: str = ""


def describe_fault(f: Dict[str, Any], scn: Dict[str, Any], idx: int) -> Tuple[List[str], List[str]]:
    """(ações, desfazer) em texto, para --dry-run e relatório. Não executa nada."""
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
            [f"DELETE {str(f['url']).rstrip('/')}/__admin/mappings/<id> (cada stub)",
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
        return [f"{' '.join(shlex.quote(x) for x in cmd)}  ({n} mensagem(ns) pelo stdin)"], []
    if t == "command":
        return [str(f["run"])], ([str(f["undo"])] if f.get("undo") else [])
    return [], []


def toxic_name(scn: Dict[str, Any], idx: int) -> str:
    return f"chaos-{scn.get('name', 'cenario')}-{idx}"


def toxic_body(f: Dict[str, Any], name: str) -> Dict[str, Any]:
    return {"name": name, "type": f["toxic"], "stream": f.get("stream", "downstream"),
            "toxicity": float(f.get("toxicity", 1.0)), "attributes": f.get("attributes") or {}}


def inject(f: Dict[str, Any], scn: Dict[str, Any], idx: int) -> List[Step]:
    """Injeta uma falha e devolve os passos (cada um com seu desfazer). Lança exceção se não conseguir."""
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
                except Exception as exc:  # noqa: BLE001 - tenta apagar todos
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
                    raise RuntimeError("WireMock não devolveu o id do mapping")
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
    raise ValueError(f"tipo de falha desconhecido: {t}")


# --------------------------------------------------------------------------- invariantes


def json_path(data: Any, path: str) -> Any:
    """Navega `a.b.0.c` em dicts/listas."""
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
    return " e ".join(parts)


def invariant_command(inv: Dict[str, Any]) -> str:
    if inv.get("sql"):
        return " ".join(shlex.quote(x) for x in ["psql", str(inv["dsn"]), "-tAc", str(inv["sql"])])
    if inv.get("http"):
        m, u = _split_http(inv["http"])
        return f"{m} {u}" + (f" → {inv['json_path']}" if inv.get("json_path") else "")
    return str(inv.get("command"))


def check_invariant(inv: Dict[str, Any]) -> Dict[str, Any]:
    """Executa uma invariante: {name, value, expected, ok, error}."""
    res: Dict[str, Any] = {"name": inv.get("name"), "check": invariant_command(inv), "expected": expectation(inv),
                           "value": None, "ok": False, "error": ""}
    try:
        if inv.get("sql"):
            raw = run_cmd(["psql", str(inv["dsn"]), "-tAc", str(inv["sql"])], timeout=60).strip()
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
    except Exception as exc:  # noqa: BLE001 - qualquer falha vira invariante não verificada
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
    verdict: str = ""             # confirmada | refutada | no-go | erro | plano
    exit_code: int = 0
    reasons: List[str] = field(default_factory=list)
    baseline: Optional[Dict[str, Any]] = None
    with_fault: Optional[Dict[str, Any]] = None
    limits: Dict[str, Any] = field(default_factory=dict)
    steady_state: Dict[str, Any] = field(default_factory=dict)
    faults: List[Dict[str, Any]] = field(default_factory=list)
    undo_failures: List[str] = field(default_factory=list)
    invariants: List[Dict[str, Any]] = field(default_factory=list)
    plan: List[str] = field(default_factory=list)
    started_at: str = ""
    duration_s: float = 0.0


def _stats_ok(stats: LoadStats, limits: Dict[str, Any]) -> List[str]:
    out = []
    if "max_error_rate" in limits and stats.error_rate > float(limits["max_error_rate"]):
        out.append(f"taxa de erro {stats.error_rate:.1%} > {float(limits['max_error_rate']):.1%}")
    if "max_p99_ms" in limits and stats.p99_ms > float(limits["max_p99_ms"]):
        out.append(f"p99 {stats.p99_ms:.0f} ms > {float(limits['max_p99_ms']):.0f} ms")
    return out


def build_plan(scn: Dict[str, Any], opts: argparse.Namespace) -> List[str]:
    plan = []
    load = None if opts.no_load else scn.get("load")
    if scn.get("steady_state") and load and not opts.skip_baseline:
        plan.append(f"baseline: {load.get('requests', 100)}× {str(load.get('method', 'GET')).upper()} "
                    f"{scn['target'].rstrip('/')}{load.get('path', '/')} sem falha; go se "
                    f"{json.dumps(scn['steady_state'])}")
    faults = scn.get("faults") or []
    order = [i for i, f in enumerate(faults) if f.get("when", "before") == "before"] + \
        [i for i, f in enumerate(faults) if f.get("when") == "during"]
    for i in order:
        f = faults[i]
        acts, undo = describe_fault(f, scn, i)
        when = f.get("when", "before")
        prefix = f"falha {i + 1} ({f['type']}, {when}" + (f", +{f.get('delay_s', 0)}s" if when == "during" else "") + ")"
        plan += [f"{prefix}: {a}" for a in acts]
    if load:
        plan.append(f"carga: {load.get('requests', 100)}× {str(load.get('method', 'GET')).upper()} "
                    f"{scn['target'].rstrip('/')}{load.get('path', '/')} concorrência {load.get('concurrency', 10)}, "
                    f"idempotency_key={load.get('idempotency_key', 'none')}, retries={load.get('retries', 0)}; "
                    f"aborta se {json.dumps({k: v for k, v in (scn.get('abort') or {}).items()})}")
    else:
        plan.append(f"sem carga: mantém a falha por {scn.get('hold_s', 0)} s")
    for i in reversed(order):
        _, undo = describe_fault(faults[i], scn, i)
        plan += [f"desfazer falha {i + 1}: {u}" for u in undo]
    for inv in scn.get("invariants") or []:
        plan.append(f"invariante '{inv.get('name')}': {invariant_command(inv)} (esperado {expectation(inv)})")
    if scn.get("assertions"):
        plan.append(f"asserções: {json.dumps(scn['assertions'])}")
    return plan


def run_scenario(scn: Dict[str, Any], opts: argparse.Namespace) -> RunReport:
    """Executa o cenário completo e devolve o relatório (exit_code preenchido)."""
    rep = RunReport(scenario=str(scn.get("name")), hypothesis=str(scn.get("hypothesis")),
                    maturity=str(scn.get("maturity")), target=str(scn.get("target")),
                    blast_radius=str(scn.get("blast_radius") or ""),
                    started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    t0 = time.perf_counter()
    rep.limits = dict(scn.get("assertions") or {})
    rep.steady_state = dict(scn.get("steady_state") or {})
    problems = validate(scn)
    if problems:
        rep.verdict, rep.exit_code, rep.reasons = "erro", 2, [f"cenário inválido: {p}" for p in problems]
        return rep
    nogo = guard(scn, opts.allow_remote)
    if nogo:
        rep.verdict, rep.exit_code, rep.reasons = "no-go", 2, nogo
        return rep
    if opts.dry_run:
        rep.verdict, rep.plan = "plano", build_plan(scn, opts)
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
            rep.reasons = [f"baseline fora do steady state (nada foi injetado): {o}" for o in out]
            rep.duration_s = round(time.perf_counter() - t0, 3)
            return rep

    # 2–4. injeta, carrega, desfaz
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
                               "undo": s.undo_description or "(sem desfazer)", "undo_ok": None} for s in new)

    def during(f: Dict[str, Any], i: int) -> None:
        if stop.wait(float(f.get("delay_s", 0))):
            during_errors.append(f"falha {i + 1} ({f['type']}, when: during) não chegou a ser injetada: a carga "
                                 f"terminou antes de delay_s={f.get('delay_s', 0)}")
            return
        try:
            inject_logged(f, i)
        except Exception as exc:  # noqa: BLE001
            during_errors.append(f"falha {i + 1} ({f['type']}) não foi injetada: {exc}")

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
            if not stats.aborted:       # fluxo assíncrono: a falha continua enquanto os workers processam
                stop.wait(float(scn.get("hold_after_load_s", 0) or 0))
        else:
            stop.wait(float(scn.get("hold_s", 0) or 0))
    except KeyboardInterrupt:
        interrupted = True
        error = "interrompido (Ctrl+C) — falhas desfeitas"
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
            except BaseException as exc:  # noqa: BLE001 - registra e continua desfazendo
                entry["undo_ok"] = False
                rep.undo_failures.append(f"{step.undo_description}: {type(exc).__name__}: {exc}")

    rep.reasons.extend(during_errors)
    # 5. invariantes (depois de desfazer)
    if not interrupted:
        rep.invariants = [check_invariant(inv) for inv in scn.get("invariants") or []]
    rep.duration_s = round(time.perf_counter() - t0, 3)

    if error:
        rep.verdict, rep.exit_code = "erro", 2
        rep.reasons.insert(0, f"experimento interrompido: {error}")
    else:
        refuted = []
        if rep.with_fault:
            if rep.with_fault["aborted"]:
                refuted.append(f"abortado: {rep.with_fault['abort_reason']}")
            st = LoadStats(**rep.with_fault)
            refuted += [f"asserção violada: {o}" for o in _stats_ok(st, rep.limits)]
        for inv in rep.invariants:
            if inv["error"]:
                refuted.append(f"invariante '{inv['name']}' não verificada: {inv['error']}")
            elif not inv["ok"]:
                refuted.append(f"invariante violada: '{inv['name']}' = {inv['value']} (esperado {inv['expected']})")
        refuted += during_errors
        rep.reasons = refuted or ["asserções e invariantes dentro do esperado"]
        rep.verdict, rep.exit_code = ("refutada", 1) if refuted else ("confirmada", 0)
    if rep.undo_failures:
        rep.exit_code = 2
        rep.reasons.insert(0, "FALHA AO DESFAZER — o ambiente pode continuar com a falha injetada; "
                              "desfaça manualmente")
    return rep


# --------------------------------------------------------------------------- relatório


def _fmt_rate(st: Optional[Dict[str, Any]]) -> str:
    return f"{st['error_rate']:.1%}" if st else "—"


def _fmt_ms(st: Optional[Dict[str, Any]], key: str) -> str:
    return f"{st[key]:.0f} ms" if st else "—"


def _fmt_status(st: Optional[Dict[str, Any]]) -> str:
    return ", ".join(f"{k}: {v}" for k, v in st["status_counts"].items()) if st else "—"


VERDICT_LABEL = {"confirmada": "HIPÓTESE CONFIRMADA", "refutada": "HIPÓTESE REFUTADA", "no-go": "NO-GO",
                 "erro": "ERRO", "plano": "PLANO (dry-run, nada executado)"}


def render_report(rep: RunReport, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(asdict(rep), ensure_ascii=False, indent=2) + "\n"
    b, w = rep.baseline, rep.with_fault
    if fmt == "markdown":
        out = [f"# Experimento: {rep.scenario}", "",
               f"- **Hipótese:** {rep.hypothesis}",
               f"- **Alvo:** {rep.target} · **Maturidade:** {rep.maturity}"
               + (f" · **Blast radius:** {rep.blast_radius}" if rep.blast_radius else ""),
               f"- **Início:** {rep.started_at} · **Duração:** {rep.duration_s:.1f} s", ""]
        if rep.undo_failures:
            out += ["> **ATENÇÃO — FALHA AO DESFAZER:**", ""] + [f"> - {u}" for u in rep.undo_failures] + [""]
        if rep.plan:
            out += ["## Plano", ""] + [f"{i}. {s}" for i, s in enumerate(rep.plan, 1)] + [""]
        if b or w:
            lim, ss = rep.limits, rep.steady_state
            out += ["## Antes × depois", "",
                    "| Métrica | Antes (baseline) | Depois (com falha) | Limite (asserção) |", "|---|---|---|---|",
                    f"| Requisições | {b['requests'] if b else '—'} | "
                    f"{(str(w['requests']) + ' de ' + str(w['planned'])) if w else '—'} | |",
                    f"| Taxa de erro | {_fmt_rate(b)} | {_fmt_rate(w)} | "
                    f"{('< ' + format(lim['max_error_rate'], '.1%')) if 'max_error_rate' in lim else ''} |",
                    f"| p50 | {_fmt_ms(b, 'p50_ms')} | {_fmt_ms(w, 'p50_ms')} | |",
                    f"| p95 | {_fmt_ms(b, 'p95_ms')} | {_fmt_ms(w, 'p95_ms')} | |",
                    f"| p99 | {_fmt_ms(b, 'p99_ms')} | {_fmt_ms(w, 'p99_ms')} | "
                    f"{('< ' + str(lim['max_p99_ms']) + ' ms') if 'max_p99_ms' in lim else ''} |",
                    f"| Status | {_fmt_status(b)} | {_fmt_status(w)} | |", ""]
            if ss:
                out += [f"Steady state exigido no baseline: {json.dumps(ss)}", ""]
            if w and w.get("aborted"):
                out += [f"**Carga abortada:** {w['abort_reason']}", ""]
            if w and w.get("sample_errors"):
                out += ["Exemplos de erro: " + "; ".join(f"`{e}`" for e in w["sample_errors"]), ""]
        if rep.faults:
            out += ["## Falhas injetadas", "", "| # | Tipo | Ação | Desfazer | Desfeita? |", "|---|---|---|---|---|"]
            for f in rep.faults:
                ok = {True: "sim", False: "**NÃO**", None: "n/a"}[f["undo_ok"]]
                out.append(f"| {f['fault']} | {f['type']} | `{f['action']}` | `{f['undo']}` | {ok} |")
            out.append("")
        if rep.invariants:
            out += ["## Invariantes", "", "| Invariante | Valor | Esperado | Resultado |", "|---|---|---|---|"]
            for inv in rep.invariants:
                res = "ok" if inv["ok"] else ("**ERRO**: " + inv["error"] if inv["error"] else "**VIOLADA**")
                out.append(f"| {inv['name']} | {inv['value'] if inv['value'] is not None else '—'} | "
                           f"{inv['expected']} | {res} |")
            out.append("")
        out += ["## Veredito", "", f"**{VERDICT_LABEL.get(rep.verdict, rep.verdict)}** (exit {rep.exit_code})", ""]
        out += [f"- {r}" for r in rep.reasons] + [""]
        return "\n".join(out)

    out = [f"cenário: {rep.scenario}  ({rep.maturity}, alvo {rep.target})", f"hipótese: {rep.hypothesis}"]
    if rep.undo_failures:
        out += ["!!! FALHA AO DESFAZER !!!"] + [f"    {u}" for u in rep.undo_failures]
    if rep.plan:
        out += ["plano (nada foi executado):"] + [f"  {i}. {s}" for i, s in enumerate(rep.plan, 1)]
    for label, st in (("baseline", b), ("com falha", w)):
        if st:
            out.append(f"{label:10}: {st['requests']} req, erro {st['error_rate']:.1%}, p50 {st['p50_ms']:.0f} ms, "
                       f"p95 {st['p95_ms']:.0f} ms, p99 {st['p99_ms']:.0f} ms, status {_fmt_status(st)}"
                       + (f"  [ABORTADA: {st['abort_reason']}]" if st.get("aborted") else ""))
    for f in rep.faults:
        ok = {True: "desfeita", False: "NÃO DESFEITA", None: "sem desfazer"}[f["undo_ok"]]
        out.append(f"falha {f['fault']} ({f['type']}): {f['action']} → {ok}")
    for inv in rep.invariants:
        res = "ok" if inv["ok"] else (f"ERRO {inv['error']}" if inv["error"] else "VIOLADA")
        out.append(f"invariante '{inv['name']}': {inv['value']} (esperado {inv['expected']}) → {res}")
    out.append(f"veredito: {VERDICT_LABEL.get(rep.verdict, rep.verdict)} (exit {rep.exit_code})")
    out += [f"  - {r}" for r in rep.reasons]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- CLI


def emit(text: str, output: Optional[str]) -> None:
    if output:
        with open(output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"relatório gravado em {output}")
    else:
        sys.stdout.write(text)


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        scn = load_scenario(args.file)
    except ScenarioError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    problems = validate(scn)
    if args.format == "json":
        emit(json.dumps({"file": args.file, "ok": not problems, "problems": problems}, ensure_ascii=False,
                        indent=2) + "\n", args.output)
    else:
        text = "".join(f"PROBLEMA {p}\n" for p in problems)
        text += f"{args.file}: {'ok' if not problems else str(len(problems)) + ' problema(s)'}\n"
        emit(text, args.output)
    return 1 if problems else 0


def cmd_run(args: argparse.Namespace) -> int:
    try:
        scn = load_scenario(args.file)
    except ScenarioError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    rep = run_scenario(scn, args)
    emit(render_report(rep, args.format), args.output)
    return rep.exit_code


def cmd_toxic(args: argparse.Namespace) -> int:
    tp = args.toxiproxy.rstrip("/")
    if not is_local(tp) and not args.allow_remote:
        print(f"erro: Toxiproxy fora de localhost ({tp}) exige --allow-remote", file=sys.stderr)
        return 2
    try:
        if args.toxic_cmd == "list":
            data = json.loads(http_ok("GET", f"{tp}/proxies").decode("utf-8") or "{}")
            if args.format == "json":
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0
            if not data:
                print("nenhum proxy")
            for name, px in sorted(data.items()):
                print(f"{name}: {px.get('listen')} → {px.get('upstream')} "
                      f"({'ativo' if px.get('enabled', True) else 'DESABILITADO'})")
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
            print(f"toxic {name} criado em {args.proxy}")
        elif args.toxic_cmd == "remove":
            http_ok("DELETE", f"{tp}/proxies/{args.proxy}/toxics/{args.name}")
            print(f"toxic {args.name} removido de {args.proxy}")
        elif args.toxic_cmd == "reset":
            http_ok("POST", f"{tp}/reset")
            print("Toxiproxy resetado: toxics removidos e proxies reabilitados")
    except Exception as exc:  # noqa: BLE001
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Experimentos de falha controlados (skill resilience).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scenario", help="valida ou executa um cenário YAML")
    scs = sc.add_subparsers(dest="scenario_cmd", required=True)
    v = scs.add_parser("validate", help="confere o cenário sem tocar em nada")
    v.add_argument("file")
    v.add_argument("--format", choices=["text", "json"], default="text")
    v.add_argument("--output")
    v.set_defaults(func=cmd_validate)
    r = scs.add_parser("run", help="baseline → injeta → carga → desfaz → asserções e invariantes")
    r.add_argument("file")
    r.add_argument("--dry-run", action="store_true", help="mostra o plano sem executar nada")
    r.add_argument("--allow-remote", action="store_true",
                   help="permite alvo fora de localhost (exige maturity L3+; só com confirmação explícita)")
    r.add_argument("--no-load", action="store_true", help="não dispara carga; mantém a falha por hold_s")
    r.add_argument("--skip-baseline", action="store_true", help="pula a medição do steady state")
    r.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    r.add_argument("--output")
    r.set_defaults(func=cmd_run)
    t = sub.add_parser("toxic", help="controle manual do Toxiproxy")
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
            p.add_argument("--attr", action="append", help="atributo k=v (repita), ex.: --attr latency=3000")
        if nm == "remove":
            p.add_argument("--name", required=True)
        p.set_defaults(func=cmd_toxic)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
