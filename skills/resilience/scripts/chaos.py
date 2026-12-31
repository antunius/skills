#!/usr/bin/env python3
"""Controlled failure experiments for the resilience skill — no external dependencies.

    python chaos.py scenario validate <scenario.yaml> [--format text|json]
    python chaos.py scenario run <scenario.yaml> [--dry-run] [--allow-remote] [--no-load] [--skip-baseline]
                                               [--format text|json|markdown] [--output FILE]
    python chaos.py flow validate <flow.yaml>
    python chaos.py flow expand <flow.yaml> --out scenarios/ [--level essential|full]
    python chaos.py toxic list|add|remove|reset [--toxiproxy URL] ...
    python chaos.py cleanup [--list] [--force]

The scenario format is that of templates/scenarios/*.yaml (hypothesis, maturity, steady_state, abort, faults, load,
assertions, invariants). `run` performs:

  1. validation + guard (local hosts; L3+ requires --allow-remote and blast_radius);
  2. baseline (steady state) without failure → go/no-go;
  3. injection of the `when: before` faults (Toxiproxy, proxy-down, WireMock, Docker, Chaos Monkey, Kafka, command);
  4. concurrent load (the `when: during` faults come in after `delay_s`), with automatic abort;
  5. undoes EVERYTHING in reverse order in a `finally` (including on Ctrl+C, SIGTERM or an exception);
  6. with `recovery`, repeats a load until the service is back to normal or `within_s` runs out;
  7. assertions on the load under failure and business invariants (sql through psql, http + json_path, command).

Every undo is written to disk BEFORE the fault goes in, so that what a killed run (kill -9) left on is undone by `cleanup`.

A `toxic`, `proxy-down` or `chaos-monkey` fault says nothing if the app does not go through it: `validate` asks for a
`fault_check` (or `no_fault_check: <reason>`). For `wiremock` the runner reads by itself how many calls the stubs answered.

Long flows (`flow`): one scenario per step and failure. They use, besides the above: `fault_check` (proof, while the fault is
on, that it hit the step), `settle_s` (how long to wait for redelivery), `effects` (how many times each step was applied),
`failure_visible` and `success`. A missing effect that shows up nowhere is the verdict "silent-success".

Exit codes — validate: 0 ok, 1 problems, 2 invalid/unreadable YAML. run: 0 hypothesis confirmed,
1 refuted (assertion, invariant or abort), 2 invalid input, no-go (baseline outside the steady state, remote
target without permission), error while injecting/loading or failure to undo (environment possibly dirty).
"""
from __future__ import annotations

import argparse
import functools
import json
import math
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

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


NEEDS_PROOF = ("toxic", "proxy-down", "chaos-monkey")      # accepted by the injector even if the app never meets them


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
    hosts_ok = scn.get("command_hosts_ok")
    if hosts_ok is not None and not (isinstance(hosts_ok, list) and all(isinstance(h, str) for h in hosts_ok)):
        p.append("command_hosts_ok must be a list of hosts")
    if mat in ("L1", "L2"):
        remote = [f"{src}: {shown}" for src, shown in remote_targets(scn) if shown]
        if remote:
            p.append(f"maturity {mat} with an address outside localhost ({', '.join(remote)}): use L3+ with blast_radius "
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
    for sect in ("steady_state", "assertions", "recovery"):
        val = scn.get(sect)
        if val is not None and not isinstance(val, dict):
            p.append(f"{sect} must be a map")
        elif isinstance(val, dict):
            for k in ("max_error_rate", "max_p99_ms"):
                if k in val and not _num(val[k]):
                    p.append(f"{sect}.{k} must be numeric")
            if "expect_status" in val and not (
                    isinstance(val["expect_status"], list) and all(isinstance(s, int) for s in val["expect_status"])):
                p.append(f"{sect}.expect_status must be a list of HTTP codes")

    faults = scn.get("faults", [])
    if faults is None:
        faults = []
    if not isinstance(faults, list):
        p.append("faults must be a list")
        faults = []
    for i, f in enumerate(faults):
        p.extend(f"faults[{i}]: {msg}" for msg in _validate_fault(f))

    reason = scn.get("no_fault_check")
    if reason is not None and not (isinstance(reason, str) and reason.strip()):
        p.append("no_fault_check must be the reason, in words")
    blind = sorted({str(f["type"]) for f in faults if isinstance(f, dict) and f.get("type") in NEEDS_PROOF})
    if blind and not scn.get("fault_check") and reason is None:
        p.append(f"{', '.join(blind)} without fault_check: if the app does not go through it, the scenario passes without a "
                 "failure. Define fault_check (a symptom read while the fault is on) or no_fault_check: <reason>")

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
            p.extend(f"{sect}[{i}]: {msg}" for msg in _validate_invariant(inv, sect == "fault_check"))
            p += [f"{sect}[{i}]: {k} must be true or false, in fault_check only" for k in ("since_fault", "holds_before")
                  if isinstance(inv, dict) and k in inv and not (sect == "fault_check" and isinstance(inv[k], bool))]
            if sect == "effects" and isinstance(inv, dict) and "expect" not in inv:
                p.append(f"effects[{i}]: define expect (how many times it should be applied)")
    if scn.get("success"):
        p.extend(f"success: {msg}" for msg in _validate_invariant(scn["success"]))
    if scn.get("outcome") not in (None, "all-or-nothing"):
        p.append("outcome only accepts all-or-nothing")
    if isinstance(scn.get("recovery"), dict):
        p.extend(f"recovery: {msg}" for msg in _validate_recovery(scn, load))
    if "settle_s" in scn and not _num(scn["settle_s"]):
        p.append("settle_s must be numeric")
    if not scn.get("assertions") and not invs and not scn.get("effects"):
        p.append("nothing to verify: define assertions and/or invariants")
    if "instances" in scn and (isinstance(scn["instances"], bool) or scn["instances"] not in (1, 2)):
        p.append("instances must be 1 or 2")
    if "hold_after_load_s" in scn and not _num(scn["hold_after_load_s"]):
        p.append("hold_after_load_s must be numeric")
    return p


def _validate_recovery(scn: Dict[str, Any], load: Optional[Dict[str, Any]]) -> List[str]:
    rec = scn["recovery"]
    p: List[str] = []
    if not _num(rec.get("within_s")) or rec["within_s"] <= 0:
        p.append("within_s must be a number of seconds > 0")
    own = rec.get("load")
    if own is not None and not isinstance(own, dict):
        return p + ["load must be a map"]
    if load and own is None and str(load.get("method", "GET")).upper() in WRITE_METHODS:
        p.append("the scenario's load writes data and would be repeated until the service recovers: define recovery.load "
                 "(a read, or a write that the invariants do not count)")
    if own is not None:
        merged = dict(load or {}, **own)
        if not str(merged.get("path", "")).startswith("/"):
            p.append("load.path must start with '/'")
        p += [f"load.{k} must be an integer >= 1" for k in ("requests", "concurrency")
              if k in own and (not isinstance(own[k], int) or isinstance(own[k], bool) or own[k] < 1)]
    checks = rec.get("checks") or []
    if not isinstance(checks, list):
        return p + ["checks must be a list"]
    for i, c in enumerate(checks):
        p.extend(f"checks[{i}]: {msg}" for msg in _validate_invariant(c))
    if (load or own) and not recovery_limits(scn):
        p.append("without a limit: define max_error_rate and/or max_p99_ms here or in steady_state")
    if not load and not own and not checks:
        p.append("nothing to measure: define load and/or checks")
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
    if "no_fault_check" in f and (t != "wiremock" or not isinstance(f["no_fault_check"], str) or not f["no_fault_check"].strip()):
        p.append("no_fault_check must be the reason, in words, and only in a wiremock fault (for the others, at the top of the scenario)")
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


def _validate_invariant(inv: Any, during_fault: bool = False) -> List[str]:
    if not isinstance(inv, dict):
        return ["each invariant must be a map"]
    p: List[str] = []
    if inv.get("timer") and not during_fault:
        p.append("timer only makes sense in fault_check")
    if not inv.get("name"):
        p.append("invariant without name")
    kinds = [k for k in ("sql", "http", "command", "wiremock", "timer") if inv.get(k)]
    if len(kinds) != 1:
        p.append("define exactly one of sql, http, command or wiremock (or timer, in fault_check)")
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


CHECK_SECTIONS = ("invariants", "effects", "fault_check", "failure_visible")
URL_IN_COMMAND = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"`\\|;<>)]+")
HOST_FLAGS = (
    re.compile(r"\b(?:psql|pg_\w+|mysql\w*|mariadb|redis-cli|mongosh?)\b[^|;&]*?\s(?:-h\s*|--host[=\s]\s*)([^\s'\"|;&]+)"),
    re.compile(r"\b(?:kcat|kafkacat)\b[^|;&]*?\s-b\s*([^\s'\"|;&]+)"),
    re.compile(r"\s--(?:bootstrap-server|broker-list)[=\s]\s*([^\s'\"|;&]+)"),
)


# Clients that take the address as a plain argument: short options with a value, and long ones.
CLIENTS = {
    "curl": ("AbcCdDeEFhHKmoPQrtTuUwxXyYz", frozenset(
        "abstract-unix-socket alt-svc aws-sigv4 cacert capath cert cert-type ciphers config connect-timeout connect-to continue-at cookie "
        "cookie-jar create-file-mode crlfile curves data data-ascii data-binary data-raw data-urlencode delegation dns-interface "
        "dns-ipv4-addr dns-ipv6-addr dns-servers doh-url dump-header ech egd-file engine etag-compare etag-save expect100-timeout form "
        "form-string ftp-account ftp-alternative-to-user ftp-method ftp-port ftp-ssl-ccc-mode happy-eyeballs-timeout-ms "
        "haproxy-clientip header help hostpubmd5 hostpubsha256 hsts interface ip-tos ipfs-gateway json keepalive-cnt keepalive-time key "
        "key-type krb libcurl limit-rate local-port login-options mail-auth mail-from mail-rcpt max-filesize max-redirs max-time "
        "netrc-file noproxy oauth2-bearer output output-dir parallel-max pass pinnedpubkey proto proto-default proto-redir proxy-cacert "
        "proxy-capath proxy-cert proxy-cert-type proxy-ciphers proxy-crlfile proxy-header proxy-key proxy-key-type proxy-pass "
        "proxy-pinnedpubkey proxy-service-name proxy-tls13-ciphers proxy-tlsauthtype proxy-tlspassword proxy-tlsuser proxy-user pubkey "
        "quote random-file range rate referer request request-target resolve retry retry-delay retry-max-time sasl-authzid service-name "
        "socks5-gssapi-service speed-limit speed-time stderr telnet-option tftp-blksize time-cond tls-max tls13-ciphers tlsauthtype "
        "tlspassword tlsuser trace trace-ascii trace-config unix-socket upload-file url-query user user-agent variable vlan-priority "
        "write-out".split())),
    "wget": ("aAeiloOPQRtTUwBD", frozenset(
        "output-document output-file append-output timeout dns-timeout connect-timeout read-timeout tries header post-data post-file "
        "method body-data body-file user password http-user http-password user-agent referer directory-prefix wait waitretry execute "
        "input-file base level limit-rate quota accept reject load-cookies save-cookies ca-certificate certificate private-key".split())),
    "nc": ("eIiOPpqsTVwXx", frozenset()), "ncat": ("eigGmopswx", frozenset()), "telnet": ("abeklnSX", frozenset()),
    "ssh": ("bBcDeEFiIJlLmoOpPQRSwW", frozenset()),
}
# Long options of curl whose value is a host it connects to (`-x` is `--proxy`).
CONNECTS = frozenset("url proxy preproxy proxy1.0 socks4 socks4a socks5 socks5-hostname".split())
# After these, `curl` or `ssh` is text, a package or a file, not a program that runs.
ONLY_NAMES = frozenset("echo printf grep egrep fgrep rg which type whereis hash man for apk apt apt-get apt-mark dpkg yum dnf microdnf rpm "
                       "brew npm pip pip3 pgrep pkill killall cat ls cp mv rm ln chmod touch mkdir tar".split())
KEYWORDS = frozenset("if then elif else while until do ! {".split())
WRAPPERS = frozenset("sudo doas env nohup setsid time exec command builtin timeout nice stdbuf xargs gosu su-exec".split())      # they run what follows
SHELLS = frozenset("sh bash dash ash zsh ksh su".split())                      # they run the text after -c
RUNS_TEXT = frozenset("eval watch trap ssh".split())                           # they run any text they get
# How sure it is that a client found in a text is a program that runs. Only when sure does a name without a dot count as a host.
QUOTED, INSIDE, RUNS = 0, 1, 2


def _join_lines(command: str) -> str:
    """A backslash at the end of a line joins it to the next one."""
    return re.sub(r"(\\\\)|\\\r?\n", lambda m: m.group(1) or "", command)


@functools.lru_cache(maxsize=4096)      # a quote that does not close would be looked for again at every level
def _quote_end(text: str, at: int) -> int:
    """Position of the quote that closes the one at `at`; -1 if none does."""
    if text[at] == "'":
        return text.find("'", at + 1)
    i = at + 1
    while i < len(text) and text[i] != '"':
        i = _close(text, i + 2) + 1 if text.startswith("$(", i) else i + (2 if text[i] == "\\" else 1)
    return i if i < len(text) else -1


@functools.lru_cache(maxsize=4096)
def _close(text: str, i: int, pair: str = "()") -> int:
    """Position of what closes a `$(` or `${` whose content begins at `i`, without the ones between quotes; the end if nothing does."""
    depth = 1
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 1
        elif ch == '"' or (ch == "'" and pair == "()"):
            i = max(i, _quote_end(text, i))
        elif ch in pair:
            depth += 1 if ch == pair[0] else -1
            if not depth:
                return i
        i += 1
    return len(text)


def _variable(body: str) -> str:
    """Of `${name:-default}`, the default, which may have another one inside; of the others, only that it is a variable."""
    m = re.match(r"\w+:?[-=+](.*)", body, re.DOTALL)
    if not m:
        return "$"
    value = m.group(1)
    at = value.find("${")
    while at >= 0:
        end = _close(value, at + 2, "{}")
        inner = _variable(value[at + 2:end])
        value = value[:at] + inner + value[end + 1:]
        at = value.find("${", at + len(inner))
    return value.strip("'\"") or "$"


def _read_shell(text: str) -> Tuple[List[List[str]], List[str], List[Tuple[str, bool]]]:
    """(simple commands, as words without quotes; commands inside `$(...)`, backticks and `<(...)`; heredocs and whether a shell
    may run them). Not a full shell: it drops comments and file names, and a quote that does not close is plain text."""
    commands: List[List[str]] = [[]]
    inside: List[str] = []
    heredocs: List[Tuple[str, bool]] = []
    waiting: List[Tuple[str, int]] = []                      # (delimiter, first command of the line)
    word: Optional[str] = None
    to_file, line, i = "", 0, 0

    def end_word() -> None:
        nonlocal word, to_file
        if word is not None:
            if to_file == "<<":
                waiting.append((word, line))
            elif not to_file or re.search(r"\s", word):      # `bash <<< "curl ..."`
                commands[-1].append(word)
            word, to_file = None, ""

    while i < len(text):
        ch, two = text[i], text[i:i + 2]
        if ch in " \t\r":
            end_word()
        elif ch == "\n":
            end_word()
            commands.append([])
            for delimiter, first in waiting:
                body = []
                while i < len(text):
                    end = text.find("\n", i + 1)
                    row = text[i + 1:end if end >= 0 else len(text)]
                    i = end if end >= 0 else len(text)
                    if row.strip() == delimiter:
                        break
                    body.append(row)
                heredocs.append(("\n".join(body), any(os.path.basename(w) in SHELLS | RUNS_TEXT for c in commands[first:] for w in c)))
            waiting, line, to_file = [], len(commands) - 1, ""
        elif ch == "#" and word is None:
            end = text.find("\n", i)
            i = end if end >= 0 else len(text)
            continue
        elif two in ("$(", "<(", ">("):
            end = _close(text, i + 2)
            inside.append(text[i + 2:end])
            word, i = (word or "") + "$", end
        elif ch == "`" and text.find("`", i + 1) > 0:
            end = text.find("`", i + 1)
            inside.append(text[i + 1:end])
            word, i = (word or "") + "$", end
        elif two == "${":
            end = _close(text, i + 2, "{}")
            word, i = (word or "") + _variable(text[i + 2:end]), end
        elif two in ("$'", '$"') and _quote_end(text, i + 1) > 0:
            pass                                             # the quote comes next
        elif ch in "'\"" and _quote_end(text, i) > 0:
            end = _quote_end(text, i)
            body = text[i + 1:end]
            if ch == '"':
                body, more = _expand(body)
                inside += more
            word, i = (word or "") + body, end
        elif ch == "\\" and i + 1 < len(text):
            word, i = (word or "") + text[i + 1], i + 1
        elif ch in "<>" or two == "&>":
            if word is not None and word.isdigit():
                word = None                                  # `2>`
            end_word()
            m = re.match(r"<<<|<<-?|&>>?|<>|[<>]&|>>|>\||[<>]", text[i:])
            to_file = "<<" if m and m.group(0) in ("<<", "<<-") else "<"
            i += len(m.group(0)) - 1 if m else 0
        elif ch in ";&|()":
            end_word()
            to_file = ""
            commands.append([])
        else:
            word = (word or "") + ch
        i += 1
    end_word()
    return [c for c in commands if c], inside, heredocs


def _expand(text: str) -> Tuple[str, List[str]]:
    """What is between double quotes: (the text, with the defaults of its variables; the commands inside it)."""
    out, inside, i = "", [], 0
    while i < len(text):
        if text.startswith("$(", i):
            end = _close(text, i + 2)
            inside.append(text[i + 2:end])
            out, i = out + "$", end
        elif text.startswith("${", i):
            end = _close(text, i + 2, "{}")
            out, i = out + _variable(text[i + 2:end]), end
        elif text[i] == "`" and text.find("`", i + 1) > 0:
            end = text.find("`", i + 1)
            inside.append(text[i + 1:end])
            out, i = out + "$", end
        elif text[i] == "\\" and text[i + 1:i + 2] in ('"', "\\", "$", "`"):
            out, i = out + text[i + 1], i + 1
        else:
            out += text[i]
        i += 1
    return out, inside


def _shell_hosts(text: str, sure: int = RUNS, depth: int = 0) -> List[str]:
    """Hosts of curl, wget, nc, ncat, telnet and ssh without a scheme (`curl db.example.com/x`), and of PGHOST= and `host=`."""
    if depth > 8:
        return []
    commands, inside, heredocs = _read_shell(text)
    out = [h for words in commands for h in _words_hosts(words, sure, depth)]
    for body in inside:
        out += _shell_hosts(body, sure, depth + 1)
    for body, runs in heredocs:
        out += _shell_hosts(body, sure if runs else QUOTED, depth + 1)
    return out


def _words_hosts(words: List[str], sure: int, depth: int) -> List[str]:
    out: List[str] = []
    begun = wrapped = names = postgres = False               # begun: the program of this command was already found
    runs = ""
    for i, word in enumerate(words):
        program, last = os.path.basename(word), words[i - 1] if i else ""
        m = re.fullmatch(r"PGHOST(?:ADDR)?=(\S*)", word)
        if m or postgres:
            out += _postgres_hosts(m.group(1) if m else word, bool(m))
        if re.search(r"\s", word):
            is_command = runs in RUNS_TEXT or (runs in SHELLS and re.fullmatch(r"-\w*c", last))
            out += _shell_hosts(word, sure if is_command else QUOTED, depth + 1)
            value = re.sub(r"^(?:--?[\w-]+|\w+)=", "", word)  # `CMD="curl ..."`, `--entrypoint="curl ..."`
            if value != word:
                out += _shell_hosts(value, QUOTED, depth + 1)
            continue
        if program in CLIENTS and not names:
            starts = not begun or wrapped or last in ("--", "-exec", "-execdir", "-ok")
            found, rest = _client_hosts(program, words[i + 1:], min(sure, RUNS if starts else INSIDE))
            return out + found + _words_hosts(rest, sure, depth)
        if program in SHELLS or program in RUNS_TEXT:
            runs = program
        postgres = postgres or bool(re.fullmatch(r"psql|pg_\w+", program))
        if begun or program in KEYWORDS or re.match(r"\w+=", word):
            continue
        if program == "command" and words[i + 1:i + 2] in (["-v"], ["-V"]):
            begun = names = True
        elif program in WRAPPERS:
            wrapped = True
        elif not (wrapped and word.startswith("-")):
            begun = True
            if last.startswith("-"):
                wrapped = False                              # `sudo -u man curl`: it may be the value of the option
            else:
                names = program in ONLY_NAMES
                wrapped = wrapped and not names
    return out


def _postgres_hosts(value: str, whole: bool) -> List[str]:
    """Hosts of PGHOST (`whole`) or of a psql argument `host=... dbname=...`. One that is only a variable is not seen."""
    if not whole:
        value = re.sub(r"^(?:-d|--dbname=)", "", value)
        if not re.match(r"\w+\s*=", value) or re.search(r"\s(?!\w+\s*=|=|\S+(?:\s+\w+\s*=|\s*$))", value):
            return []                                        # SQL, and not `key=value key=value`
        hosts = re.findall(r"(?:^|\s)host(?:addr)?\s*=\s*'?([^\s']+)", value)
    else:
        hosts = [value.strip()]
    return [_host_of(h) for v in hosts for h in v.split(",") if h and not re.fullmatch(r"(?:\$\w*)+(?::.*)?", h)]


def _client_hosts(client: str, words: List[str], sure: int) -> Tuple[List[str], List[str]]:
    """(hosts that the client connects to, words that are another command)."""
    out: List[str] = []
    short, long = CLIENTS[client]
    single = client not in ("curl", "wget")                  # nc and ssh: after the host comes the port or the remote command
    option = ""                                              # the one whose value comes next
    for i, word in enumerate(words):
        if word == ";":                                      # `find -exec curl ... \;`
            return out, words[i + 1:]
        if re.search(r"\s", word) and option not in CONNECTS:
            out += _shell_hosts(word, QUOTED, 1)
        if option:
            out += _option_hosts(option, word) if client == "curl" else []
            option = ""
        elif word.startswith("--") and len(word) > 2:
            name, _, value = word[2:].partition("=")
            if client == "ncat" and name == "listen":
                return out, []
            if value:
                out += _option_hosts(name, value) if client == "curl" else []
            elif name in long or (client == "curl" and name in CONNECTS):
                option = name
        elif word.startswith("-") and len(word) > 1:
            at = next((k for k, ch in enumerate(word[1:], 2) if ch in short), 0)
            if client in ("nc", "ncat") and "l" in word[1:at - 1 if at else None]:
                return out, []                               # it listens: what follows is a port of this machine
            name = "proxy" if client == "curl" and at and word[at - 1] == "x" else "-"
            if at == len(word):
                option = name
            elif at:
                out += _option_hosts(name, word[at:])
        else:
            host = _bare_host(word, sure)
            out += host
            if single and client == "ssh" and (host or sure == RUNS or "$" in word or _local_host(_host_of(word))):
                rest = words[i + 1:]
                if len(rest) == 1 and re.search(r"\s", rest[0]):
                    return out + _shell_hosts(rest[0], sure, 1), []
                return out, rest
            if single:
                return out, [] if host or sure == RUNS else words[i:]
            if sure == QUOTED and not host and "$" not in word and "://" not in word:
                return out, []                               # prose: "curl failed, see ..."
    return out, []


def _option_hosts(name: str, value: str) -> List[str]:
    """Hosts in the value of an option of curl."""
    part = r"(?:\[[^\]]*\]|[^:]*)"
    if name == "connect-to":                                 # HOST1:PORT1:HOST2:PORT2
        m = re.match(rf"{part}:[^:]*:({part})", value)
        return _bare_host(m.group(1), RUNS) if m and m.group(1) else []
    if name == "resolve":                                    # [+]HOST:PORT:ADDRESS[,ADDRESS]
        m = re.match(rf"\+?{part}:[^:]*:(.+)", value)
        return [h.strip("[]") for h in m.group(1).split(",") if h and "$" not in h] if m else []
    return _bare_host(value, RUNS) if name in CONNECTS else []


def _bare_host(word: str, sure: int) -> List[str]:
    if "://" in word or re.search(r"\s", word) or re.fullmatch(r"\{\w*\}", word):
        return []                                            # URL_IN_COMMAND sees the first; `{}` is filled in by xargs
    address = re.split(r"[/?#]", word, maxsplit=1)[0]
    if "$" in address:
        return []                                            # the guard does not see variables
    if sure < RUNS and not re.search(r"\w\.\w|:\d|@\w|\[", address) and not re.match(r"[\w-]+/", word):
        return []                                            # `docker stop curl app`, "curl failed"
    host = _host_of(address.rsplit("@", 1)[-1])
    return [host] if host.strip(".-") else []


def _items(value: Any) -> List[Dict[str, Any]]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def scenario_checks(scn: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """(origin, check) of everything the scenario reads: invariants, effects, fault_check, success, recovery..."""
    out = [(f"{sect}[{i}]", c) for sect in CHECK_SECTIONS for i, c in enumerate(_items(scn.get(sect)))]
    if isinstance(scn.get("success"), dict):
        out.append(("success", scn["success"]))
    if isinstance(scn.get("recovery"), dict):
        out += [(f"recovery.checks[{i}]", c) for i, c in enumerate(_items(scn["recovery"].get("checks")))]
    return out


def scenario_urls(scn: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(origin, url) of every URL the scenario will touch."""
    urls = [("target", str(scn.get("target", "")))]
    faults = _items(scn.get("faults"))
    if scn.get("toxiproxy") or any(f.get("type") in ("toxic", "proxy-down") for f in faults):
        urls.append(("toxiproxy", toxiproxy_url(scn)))
    for i, f in enumerate(faults):
        if f.get("type") == "wiremock":
            urls.append((f"faults[{i}].url", str(f.get("url"))))
        if f.get("type") == "chaos-monkey":
            urls.append((f"faults[{i}].actuator", str(f.get("actuator"))))
    for src, c in scenario_checks(scn):
        if c.get("http"):
            urls.append((f"{src}.http", _split_http(c["http"])[1]))
        if c.get("timer"):
            urls.append((f"{src}.timer", str(c["timer"])))
        if isinstance(c.get("wiremock"), dict):
            urls.append((f"{src}.wiremock", str(c["wiremock"].get("url"))))
    return urls


def _local_host(host: str) -> bool:
    host = host.strip("[]").lower()
    return host in LOCAL_HOSTS or host.endswith(".localhost") or host.startswith("/")      # "/..." = Unix socket


def _host_of(address: str) -> str:
    """`host:port` → host, keeping IPv6 whole."""
    m = re.match(r"^\[([^\]]+)\]|^([^:]+):[^:]*$", address)
    return (m.group(1) or m.group(2)) if m else address


def _authority_hosts(url: str) -> List[str]:
    """Hosts of the URL's authority: more than one in `postgresql://a:5432,b:5432/db` and in Kafka lists."""
    authority = re.split(r"[/?#]", url.split("://", 1)[1], maxsplit=1)[0].rsplit("@", 1)[-1]
    return [_host_of(h) for h in authority.split(",") if h]


def dsn_hosts(dsn: str) -> List[str]:
    """Hosts that psql would connect to: URL or `host=... dbname=...`, and PGHOST when the dsn names none."""
    if "://" in dsn:
        query = parse_qs(urlparse(dsn).query)
        hosts = _authority_hosts(dsn)
        extra = [v for k in ("host", "hostaddr") for v in query.get(k, [])]
        service = query.get("service", [])
    else:
        pairs = re.findall(r"(\w+)\s*=\s*'?([^\s']+)", dsn)
        hosts, extra = [], [v for k, v in pairs if k in ("host", "hostaddr")]
        service = [v for k, v in pairs if k == "service"]
    hosts += [h for v in extra for h in v.split(",") if h]
    if service:
        hosts.append(f"service={service[0]}")             # defined in a file that the guard does not read
    if not hosts:
        hosts = [h for h in (os.environ.get("PGHOSTADDR") or os.environ.get("PGHOST") or "").split(",") if h]
    return hosts


def command_hosts(command: str) -> List[str]:
    """Hosts outside this machine that a shell command names. Heuristic: a host inside a script or a variable is not seen.

    In `docker exec` and `docker run`, a name without a dot is another container of the compose network.
    """
    command = _join_lines(command)
    found = [h for m in URL_IN_COMMAND.findall(command) for h in _authority_hosts(m)]
    found += [_host_of(h) for rx in HOST_FLAGS for m in rx.findall(command) for h in m.split(",") if h]
    try:
        found += _shell_hosts(command)
    except RecursionError:
        found.append("(too many quotes and parentheses to read)")      # what cannot be read may name a remote host
    in_container = re.search(r"\bdocker(?:-compose)?\s(?:[^|;&]*?\s)?(?:exec|run)\s", command)
    out: List[str] = []
    for h in found:
        if not _local_host(h) and h not in out and not (in_container and re.fullmatch(r"[\w-]+", h)):
            out.append(h)
    return out


def remote_targets(scn: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(origin, address) of everything outside this machine that the scenario would touch. Never shows a dsn's password."""
    out = [(src, u) for src, u in scenario_urls(scn) if not is_local(u)]
    commands = []
    for i, f in enumerate(_items(scn.get("faults"))):
        if f.get("type") == "command":
            commands += [(f"faults[{i}].{k}", str(f[k])) for k in ("run", "undo") if f.get(k)]
        if f.get("type") == "kafka-publish" and str(f.get("via", "kcat")) == "kcat":
            out += [(f"faults[{i}].broker", h) for h in map(_host_of, str(f.get("broker") or "").split(","))
                    if h and not _local_host(h)]
    for src, c in scenario_checks(scn):
        if c.get("command"):
            commands.append((f"{src}.command", str(c["command"])))
        if c.get("sql"):
            out += [(f"{src}.dsn", h) for h in dsn_hosts(str(c.get("dsn") or "")) if not _local_host(h)]
    allowed = scn.get("command_hosts_ok")
    allowed = allowed if isinstance(allowed, list) else []
    return out + [(src, h) for src, cmd in commands for h in command_hosts(cmd) if h not in allowed]


def guard(scn: Dict[str, Any], allow_remote: bool) -> List[str]:
    """Reasons for no-go (empty = may run)."""
    reasons = []
    high = scn.get("maturity") in ("L3", "L4")
    if high and not allow_remote:
        reasons.append(f"maturity {scn.get('maturity')} requires --allow-remote (only with explicit confirmation)")
    if not (high and allow_remote):
        for src, shown in remote_targets(scn):
            reasons.append(f"{src} outside localhost ({shown}): requires maturity L3+ and --allow-remote")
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
    pool = ThreadPoolExecutor(max_workers=conc)
    try:
        for fut in [pool.submit(worker) for _ in range(conc)]:
            fut.result()
    except BaseException:              # Ctrl+C, SIGTERM: sends nothing else and does not wait for the calls in flight
        stop.set()
        pool.shutdown(wait=False)
        raise
    pool.shutdown()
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
    """An injected fault: description + how to undo it, as data, so that another process can do it."""
    description: str
    undo: List[Dict[str, Any]] = field(default_factory=list)
    undo_description: str = ""
    injecting: bool = False            # the call that turns the fault on has not come back yet


def nothing_to_undo(cmd: List[str], error: str, leftover: bool) -> bool:
    """True if docker's answer means that the fault is not there. In a run that has just taken a container down, one that no
    longer exists is an app that will not come back; in what an earlier run left, it is an environment that was recreated."""
    if re.search(r"is not paused", error, re.IGNORECASE):
        return True
    return bool(re.search(r"No such container", error, re.IGNORECASE)) and (leftover or cmd[:2] != ["docker", "start"])


def run_undo(actions: List[Dict[str, Any]], leftover: bool = False) -> None:
    """Tries every action; raises RuntimeError with the ones that failed. Something already deleted counts as undone.

    `leftover`: the fault was left by an earlier run (`cleanup`)."""
    errors = []
    for a in actions:
        try:
            if "http" in a:
                method, url = a["http"]
                status, data = http_call(method, url, a.get("body"))
                if status >= 400 and not (method == "DELETE" and status == 404):
                    raise RuntimeError(f"{method} {url} → HTTP {status}: {data[:200].decode('utf-8', 'replace')}")
            elif "shell" in a:
                run_cmd(a["shell"], shell=True)
            else:
                run_cmd(a["cmd"])
        except Exception as exc:  # noqa: BLE001 - tries them all
            if "cmd" in a and nothing_to_undo(a["cmd"], str(exc), leftover):
                continue
            errors.append(f"{type(exc).__name__}: {exc}")
    if errors:
        raise RuntimeError("; ".join(errors))


def pending_dir() -> str:
    """Per user and not per project: containers, ports and proxies belong to the machine."""
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.environ.get("CHAOS_STATE_DIR") or os.path.join(base, "resilience-chaos")


class Journal:
    """Faults that this run has to undo, on disk. Written before each fault goes in; the file goes away with the last one."""

    def __init__(self, scenario: str) -> None:
        self.path = os.path.join(pending_dir(), f"{os.getpid()}-{uuid.uuid4().hex[:8]}.json")
        self.head = {"scenario": scenario, "pid": os.getpid(), "process": process_start(os.getpid()), "cwd": os.getcwd(),
                     "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.steps: List[Step] = []
        self.lock = threading.Lock()

    def add(self, step: Step) -> None:
        with self.lock:
            self.steps.append(step)
            self._save()

    def remove(self, step: Step) -> None:
        with self.lock:
            self.steps = [x for x in self.steps if x is not step]
            self._save()

    def _save(self) -> None:
        todo = [{"undo": x.undo, "description": x.undo_description} for x in self.steps if x.undo]
        try:
            write_pending(self.path, dict(self.head, steps=todo))
        except OSError as exc:         # the `finally` still undoes everything; only a kill -9 would leave something on
            print(f"warning: could not record what to undo in {self.path}: {exc}", file=sys.stderr)


def write_pending(path: str, data: Dict[str, Any]) -> None:
    """Replaces the file in one go (a kill in the middle does not corrupt it); without steps, deletes it."""
    if not data["steps"]:
        if os.path.exists(path):
            os.remove(path)
        return
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")     # 0600: commands may carry local passwords
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def process_start(pid: Any) -> Optional[str]:
    """When the process with this pid started, to tell it from another one that got the same pid later. None = unknown."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8", errors="replace") as fh:
            ticks = fh.read().rsplit(")", 1)[1].split()[19]
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as fh:
            return f"{fh.read().strip()} {ticks}"
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True, timeout=10,
                             env=dict(os.environ, LC_ALL="C", TZ="UTC0"))
        return " ".join(out.stdout.split()) or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _running(data: Dict[str, Any]) -> bool:
    """True if the run that wrote the record still exists. In doubt, True: `cleanup --force` decides."""
    if not _alive(data["pid"]):
        return False
    then = data.get("process")
    now = process_start(data["pid"]) if then else None
    return not (then and now and then != now)


def _alive(pid: Any) -> bool:
    if os.name == "nt":                # there os.kill(pid, 0) is not a question: assumes it is running (--force)
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError, OverflowError):
        return True
    return True


def pending_runs() -> List[Tuple[str, Dict[str, Any]]]:
    """(file, content) of each run with faults to undo, the most recent first."""
    folder, out = pending_dir(), []
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        if name.endswith(".json"):
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
                out.append((path, dict(data, steps=list(data["steps"]), alive=_running(data))))
            except FileNotFoundError:
                continue               # that run has just finished
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ScenarioError(f"unreadable record of faults to undo: {path}: {exc}") from exc
    return sorted(out, key=lambda x: str(x[1].get("started_at")), reverse=True)


class Interrupted(KeyboardInterrupt):
    """Ctrl+C, SIGTERM or SIGHUP."""


class SignalGuard:
    """Turns SIGTERM and SIGHUP into an exception, like Ctrl+C, and ignores all three while the faults are undone."""

    def __init__(self) -> None:
        self.shielded = False
        self.old: Dict[int, Any] = {}

    def __enter__(self) -> "SignalGuard":
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                sig = getattr(signal, name, None)
                if sig is not None and signal.getsignal(sig) != signal.SIG_IGN:      # nohup keeps ignoring SIGHUP
                    self.old[sig] = signal.signal(sig, self._handle)
        return self

    def __exit__(self, *exc: Any) -> None:
        for sig, handler in self.old.items():
            signal.signal(sig, handler)

    def _handle(self, signum: int, frame: Any) -> None:
        if self.shielded:
            return
        raise Interrupted("Ctrl+C" if signum == signal.SIGINT else signal.Signals(signum).name)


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


def prepare(f: Dict[str, Any], scn: Dict[str, Any], idx: int) -> Tuple[Callable[[], Any], Step]:
    """(how to inject the fault, step with how to undo it). Touches nothing: the undo is known before the fault goes in."""
    t = f["type"]
    tp = toxiproxy_url(scn)
    desc, undo_desc = describe_fault(f, scn, idx)
    step = Step("; ".join(desc), [], "; ".join(undo_desc))
    if t == "toxic":
        name = toxic_name(scn, idx)
        step.undo = [{"http": ["DELETE", f"{tp}/proxies/{f['proxy']}/toxics/{name}"]}]
        return lambda: http_ok("POST", f"{tp}/proxies/{f['proxy']}/toxics", toxic_body(f, name)), step
    if t == "proxy-down":
        step.undo = [{"http": ["POST", f"{tp}/proxies/{f['proxy']}"], "body": {"enabled": True}}]
        return lambda: http_ok("POST", f"{tp}/proxies/{f['proxy']}", {"enabled": False}), step
    if t == "wiremock":
        base = str(f["url"]).rstrip("/")
        stubs = [dict(m, id=str(m.get("id") or uuid.uuid4())) for m in wiremock_mappings(f, scn.get("_dir", "."))]
        ids = [m["id"] for m in stubs]
        step.description += f" → id(s) {', '.join(ids)}"
        step.undo = [{"http": ["DELETE", f"{base}/__admin/mappings/{i}"]} for i in reversed(ids)]
        step.undo.append({"http": ["POST", f"{base}/__admin/scenarios/reset"]})
        step.undo_description = "; ".join(" ".join(a["http"]) for a in step.undo)
        return lambda: [http_ok("POST", f"{base}/__admin/mappings", m) for m in stubs], step
    if t == "docker":
        do, undo = docker_commands(f)
        step.undo = [{"cmd": c} for c in undo]
        return lambda: [run_cmd(c) for c in do], step
    if t == "chaos-monkey":
        a = str(f["actuator"]).rstrip("/")
        step.undo = [{"http": ["POST", f"{a}/disable"]}]
        calls = [("enable", None), ("assaults", f.get("assaults") or {})]
        if f.get("watchers"):
            calls.append(("watchers", f["watchers"]))
        return lambda: [http_ok("POST", f"{a}/{path}", body) for path, body in calls], step
    if t == "kafka-publish":
        cmd, stdin = kafka_command(f)
        return lambda: run_cmd(cmd, stdin=stdin), step
    if t == "command":
        step.undo = [{"shell": str(f["undo"])}] if f.get("undo") else []
        return lambda: run_cmd(str(f["run"]), shell=True), step
    raise ValueError(f"unknown fault type: {t}")


def may_be_on(f: Dict[str, Any], exc: BaseException) -> bool:
    """After an injection that failed: could the fault be on, whole or in part?

    A clear refusal of a single action (HTTP status, exit code) changed nothing. A timeout, a lost connection, an
    interruption, or a fault made of several calls may have left something.
    """
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ConnectionRefusedError):
        return False                   # nobody there: the injector is down, and what it had is gone with it
    return not isinstance(exc, (RuntimeError, OSError, ValueError)) or isinstance(exc, urllib.error.URLError) \
        or isinstance(exc, TimeoutError) or f["type"] in ("wiremock", "chaos-monkey")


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


def wiremock_journal(url: Any, seen: FrozenSet[str] = frozenset()) -> List[Dict[str, Any]]:
    """The calls in WireMock's journal, without the ones in `seen`. By id: a total says nothing if the journal was cleared."""
    data = json.loads(http_ok("GET", str(url).rstrip("/") + "/__admin/requests").decode("utf-8"))
    return [ev for ev in data.get("requests") or [] if ev.get("id") not in seen]


def call_ids(events: List[Dict[str, Any]]) -> FrozenSet[str]:
    return frozenset(str(ev["id"]) for ev in events if ev.get("id"))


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


def stub_hits(f: Dict[str, Any], step: Step, seen: FrozenSet[str]) -> int:
    """How many calls in WireMock's journal, besides the ones in `seen`, were answered by the stubs of the fault."""
    ids = {a["http"][1].rsplit("/", 1)[1] for a in step.undo if a["http"][0] == "DELETE"}
    return sum(1 for ev in wiremock_journal(f["url"], seen) if (ev.get("stubMapping") or {}).get("id") in ids)


def proves_stub(f: Dict[str, Any], scn: Dict[str, Any]) -> bool:
    """True if the runner proves the fault by itself. A fault_check of another fault says nothing about this one."""
    return f.get("type") == "wiremock" and not f.get("no_fault_check") and not scn.get("no_fault_check")


def check_stub_hits(f: Dict[str, Any], step: Step, before: Optional[FrozenSet[str]], idx: int) -> Dict[str, Any]:
    """Automatic fault_check of a wiremock fault. `before`: the calls that the journal already had."""
    res: Dict[str, Any] = {"name": f"fault {idx + 1} (wiremock) answered calls of the app", "check": "WireMock journal",
                           "expected": ">= 1", "value": None, "ok": False, "error": ""}
    try:
        if before is None:
            raise RuntimeError("the journal could not be read before the fault")
        res["value"] = stub_hits(f, step, before)
        res["ok"] = res["value"] >= 1
    except Exception as exc:  # noqa: BLE001
        res["error"] = f"{type(exc).__name__}: {exc}"
    return res


def read_timer(url: str) -> Tuple[float, float]:
    """(count, total time) of a timer of the Actuator; one that has not measured anything yet answers 404."""
    status, data = http_call("GET", url)
    if status == 404:
        return 0.0, 0.0
    if status >= 400:
        raise RuntimeError(f"GET {url} → HTTP {status}")
    values = {m["statistic"]: float(m["value"]) for m in json.loads(data.decode("utf-8"))["measurements"]}
    return values["COUNT"], values["TOTAL_TIME"]


def read_symptom(c: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What a fault_check gives before the fault, for check_symptom to compare."""
    if c.get("timer"):
        try:
            return {"timer": read_timer(str(c["timer"]))}
        except Exception as exc:  # noqa: BLE001
            return {"error": f"before the fault: {type(exc).__name__}: {exc}"}
    if c.get("wiremock") and c.get("since_fault") and not c.get("holds_before"):
        try:
            return {"error": "", "seen": call_ids(wiremock_journal(c["wiremock"]["url"]))}
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"}
    return None if c.get("holds_before") else check_invariant(c)


def average_since(c: Dict[str, Any], before: Dict[str, Any]) -> Dict[str, Any]:
    """Average duration of what the timer measured with the fault on: earlier calls, slow or not, do not count."""
    res: Dict[str, Any] = {"name": c.get("name"), "check": invariant_command(c), "expected": expectation(c),
                           "value": None, "ok": False, "error": before.get("error", "")}
    if not res["error"]:
        try:
            (n0, t0), (n, t) = before["timer"], read_timer(str(c["timer"]))
            if n < n0:                                # the app restarted and the timer began again
                n0, t0 = 0.0, 0.0
            res["value"] = round((t - t0) / (n - n0), 3) if n > n0 else 0
            res["ok"] = compare(res["value"], c)
            if n == n0:
                res["error"] = ("no call was made with the fault on: the app does not use this path, or its circuit was already "
                                "open before the fault, by a cold start or by the load alone (repeat, or lower the concurrency)")
        except Exception as exc:  # noqa: BLE001
            res["error"] = f"{type(exc).__name__}: {exc}"
    return res


NO_METRIC = "→ HTTP 404:"                              # the Actuator, for a metric that has not measured anything yet


def check_symptom(c: Dict[str, Any], before: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A fault_check with the fault on. A symptom that was already there before the fault, from an earlier run, proves nothing."""
    if c.get("timer"):
        return average_since(c, before or {})
    seen = (before or {}).get("seen")
    res = check_invariant(c, seen or frozenset())
    if before is None or res["error"]:
        return res
    if before["error"] and not (c.get("http") and NO_METRIC in before["error"]):
        res["ok"], res["error"] = False, (f"could not be read before the fault ({before['error']}), so there is nothing to compare "
                                          "with; use holds_before if it can only be read with the fault on")
        return res
    if seen is not None:                              # only the calls made since then were counted
        return res
    if c.get("since_fault"):
        old = before["value"] or 0                    # a metric that did not exist yet counts as 0
        if res["value"] >= old:                       # smaller: the app restarted and the counter began again
            res["value"] -= old
        res["ok"] = compare(res["value"], c)
    elif before["ok"]:
        res["ok"], res["error"] = False, (f"already {before['value']} before the fault, left by an earlier run or by a cold start: recreate the "
                                          "environment (up.sh --fresh), or use since_fault if it is a counter")
    return res


def recovery_limits(scn: Dict[str, Any]) -> Dict[str, Any]:
    """Limits of the recovery: its own, and what it does not say comes from the steady state."""
    steady, rec = scn.get("steady_state") or {}, scn.get("recovery") or {}
    return {k: rec.get(k, steady.get(k)) for k in ("max_error_rate", "max_p99_ms") if k in rec or k in steady}


def recovery_load(scn: Dict[str, Any], no_load: bool = False) -> Optional[Dict[str, Any]]:
    """The scenario's load with what recovery.load changes; few requests, because it is repeated."""
    own = scn["recovery"].get("load")
    if no_load or not (own or scn.get("load")):
        return None
    base = dict(scn.get("load") or {})
    if own and str(own.get("method", base.get("method", "GET"))).upper() != str(base.get("method", "GET")).upper():
        base.pop("body", None)         # the body of a POST does not go in a GET
    return {**base, "requests": 20, "concurrency": 5, "retries": 0, **(own or {})}


def healthy_status(scn: Dict[str, Any]) -> Optional[List[int]]:
    """expect_status without a failure: under failure the right answer may be a 503."""
    steady, under_fault = scn.get("steady_state") or {}, scn.get("assertions") or {}
    return steady.get("expect_status", under_fault.get("expect_status"))


# A check over http that fails like this is the service still down, if it answered before the fault.
NO_ANSWER = re.compile(r"^(?:URLError|TimeoutError|timeout|Connection\w*Error|RemoteDisconnected|IncompleteRead|BadStatusLine)\b|→ HTTP 5\d\d\b")


def nobody_there(url: str) -> bool:
    """True if nothing listens at the address or its host does not exist. Any answer, even a 503, or a slow one, is somebody."""
    try:
        http_call("GET", url)
    except urllib.error.URLError as exc:
        return isinstance(exc.reason, (ConnectionRefusedError, socket.gaierror))
    except Exception:  # noqa: BLE001 - it was there
        pass
    return False


def silent_checks(scn: Dict[str, Any]) -> List[bool]:
    """Which checks of the recovery have nobody at their address already before the fault: a wrong address, not the service down."""
    out = []
    for c in (scn.get("recovery") or {}).get("checks") or []:
        method, url = _split_http(c["http"]) if c.get("http") else ("", "")
        silent = method in ("GET", "HEAD") and nobody_there(url)                    # a POST would change something
        if silent:
            time.sleep(1)                                                             # it may be restarting
            silent = nobody_there(url)
        out.append(silent)
    return out


def measure_recovery(scn: Dict[str, Any], load: Optional[Dict[str, Any]], undone_at: float, silent: List[bool]) -> Dict[str, Any]:
    """Repeats load + checks until all is well at once or within_s runs out. after_s: when the good round began.

    `silent`: the checks that got no answer before the fault either."""
    rec = scn["recovery"]
    within, limits = float(rec["within_s"]), recovery_limits(scn)
    status = rec.get("expect_status", healthy_status(scn))
    abort = {k: v for k, v in limits.items() if k == "max_error_rate"}
    out: Dict[str, Any] = {"recovered": False, "after_s": None, "within_s": within, "rounds": 0, "load": None,
                           "checks": [], "problems": []}
    while True:
        began = time.monotonic() - undone_at
        if out["rounds"] and began > within:
            return out
        out["rounds"] += 1
        out["problems"] = []
        if load:
            stats = run_load(str(scn["target"]), load, dict(abort, min_requests=5) if abort else None, status,
                             f"{scn.get('name')}-recovery")
            out["load"] = asdict(stats)
            out["problems"] = _stats_ok(stats, limits)
        if not out["problems"]:
            out["checks"] = [check_invariant(c) for c in rec.get("checks") or []]
            for spec, c, mute in zip(rec.get("checks") or [], out["checks"], silent):
                if c["error"] and mute:
                    out["problems"].append(f"recovery check '{c['name']}' not verified: {c['error']} (it did not answer before the "
                                           "fault either: check its address)")
                elif c["error"] and spec.get("http") and NO_ANSWER.search(c["error"]):
                    out["problems"].append(f"'{c['name']}': the service did not answer ({c['error']})")
                elif c["error"]:
                    out["problems"].append(f"recovery check '{c['name']}' not verified: {c['error']}")
                elif not c["ok"]:
                    out["problems"].append(f"'{c['name']}' = {c['value']} (expected {c['expected']})")
        if not out["problems"]:
            out["recovered"], out["after_s"] = True, round(began, 1)
            return out
        time.sleep(1)


def invariant_command(inv: Dict[str, Any]) -> str:
    if inv.get("wiremock"):
        w = inv["wiremock"]
        what = f"answered by {w['stub']}" if w.get("stub") else "applied"
        return f"WireMock journal {w['url']}: {w.get('method', 'POST')} {w['path']} {what}, with {w.get('contains', '(any)')}"
    if inv.get("timer"):
        return f"average duration of the calls since the fault, from {inv['timer']}"
    if inv.get("sql"):
        return " ".join(shlex.quote(x) for x in ["psql", str(inv["dsn"]), "-tAc", str(inv["sql"])])
    if inv.get("http"):
        m, u = _split_http(inv["http"])
        return f"{m} {u}" + (f" → {inv['json_path']}" if inv.get("json_path") else "")
    return str(inv.get("command"))


def check_invariant(inv: Dict[str, Any], seen: FrozenSet[str] = frozenset()) -> Dict[str, Any]:
    """Runs an invariant: {name, value, expected, ok, error}. `seen`: calls in WireMock's journal that do not count."""
    res: Dict[str, Any] = {"name": inv.get("name"), "check": invariant_command(inv), "expected": expectation(inv),
                           "value": None, "ok": False, "error": ""}
    try:
        if inv.get("sql"):
            raw = run_cmd(["psql", str(inv["dsn"]), "-tAc", str(inv["sql"])], timeout=60).strip()
        elif inv.get("wiremock"):
            raw = str(wiremock_effects(inv["wiremock"], {"requests": wiremock_journal(inv["wiremock"]["url"], seen)}))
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
    recovery: Optional[Dict[str, Any]] = None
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
    if scn.get("recovery"):
        rec, again = scn["recovery"], recovery_load(scn, opts.no_load)
        if again or rec.get("checks"):
            plan.append(f"recovery: within {rec['within_s']} s of the undo"
                        + (f", {again['requests']}× {str(again.get('method', 'GET')).upper()} {again.get('path')} within "
                           f"{json.dumps(recovery_limits(scn))}" if again else "")
                        + "".join(f"; '{c.get('name')}': {invariant_command(c)} (expected {expectation(c)})"
                                  for c in rec.get("checks") or []))
    if scn.get("no_fault_check"):
        plan.append(f"fault not proven, on purpose: {scn['no_fault_check']}")
    plan += [f"fault {i + 1} not proven, on purpose: {f['no_fault_check']}" for i, f in enumerate(faults) if f.get("no_fault_check")]
    plan += [f"during the fault: fault {i + 1} (wiremock) must have answered at least 1 call"
             for i, f in enumerate(faults) if proves_stub(f, scn)]
    for sect, label in (("fault_check", "during the fault"), ("effects", "effect"), ("failure_visible", "failure visible if")):
        plan += [f"{label} '{c.get('name')}': {invariant_command(c)} (expected {expectation(c)})" for c in scn.get(sect) or []]
    for inv in scn.get("invariants") or []:
        plan.append(f"invariant '{inv.get('name')}': {invariant_command(inv)} (expected {expectation(inv)})")
    if scn.get("assertions"):
        plan.append(f"assertions: {json.dumps(scn['assertions'])}")
    return plan


def run_scenario(scn: Dict[str, Any], opts: argparse.Namespace, signals: Optional[SignalGuard] = None) -> RunReport:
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
    others = [d for _, d in pending_runs()]
    for d in others:
        if d["alive"]:
            print(f"warning: '{d['scenario']}' ({d['started_at']}, pid {d['pid']}) is running with {len(d['steps'])} fault(s) on, "
                  "and may disturb this scenario", file=sys.stderr)
    left = [d for d in others if not d["alive"]]
    if left:
        rep.verdict, rep.exit_code = "no-go", 2
        rep.reasons = [f"'{d['scenario']}' ({d['started_at']}) was killed and left {len(d['steps'])} fault(s) on: "
                       f"python3 {shlex.quote(sys.argv[0])} cleanup" for d in left]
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
        base = run_load(target, load, None, healthy_status(scn), name)
        rep.baseline = asdict(base)
        out = _stats_ok(base, scn["steady_state"])
        if out:
            rep.verdict, rep.exit_code = "no-go", 2
            rep.reasons = [f"baseline outside the steady state (nothing was injected): {o}" for o in out]
            rep.duration_s = round(time.perf_counter() - t0, 3)
            return rep

    silent = silent_checks(scn)        # first: these calls may go through the app and raise what a fault_check counts
    symptoms = [read_symptom(c) for c in scn.get("fault_check") or []]

    # 2–4. inject, load, undo
    faults = scn.get("faults") or []
    steps: List[Tuple[Step, Dict[str, Any]]] = []
    steps_lock = threading.Lock()
    journal = Journal(name)
    stop = threading.Event()
    closed = False                     # from here on a late `during` fault undoes itself
    during_errors: List[str] = []
    threads: List[threading.Thread] = []
    stubs: List[Tuple[int, Dict[str, Any], Step, Optional[FrozenSet[str]]]] = []
    interrupted = False
    error: Optional[str] = None

    def undo_step(step: Step, entry: Dict[str, Any]) -> None:
        if not step.undo:
            return
        try:
            run_undo(step.undo)
            entry["undo_ok"] = True
            if not step.injecting:     # otherwise the fault may still go in: the thread undoes it, or `cleanup` does
                journal.remove(step)
        except Exception as exc:  # noqa: BLE001 - records it and keeps undoing; stays in the journal for `cleanup`
            entry["undo_ok"] = False
            rep.undo_failures.append(f"{step.undo_description}: {exc}")

    def inject(f: Dict[str, Any], i: int) -> None:
        do, step = prepare(f, scn, i)
        entry = {"fault": i + 1, "type": f["type"], "action": step.description,
                 "undo": step.undo_description or "(no undo)", "undo_ok": None}
        if proves_stub(f, scn):
            try:
                before: Optional[FrozenSet[str]] = call_ids(wiremock_journal(f["url"]))
            except Exception:  # noqa: BLE001 - shows up as a fault that was not proven
                before = None
            stubs.append((i, f, step, before))
        step.injecting = True
        with steps_lock:
            journal.add(step)          # before the fault: a kill in between leaves an undo too many, never one too few
            steps.append((step, entry))
            rep.faults.append(entry)
        try:
            do()
        except BaseException as exc:
            if not may_be_on(f, exc):
                with steps_lock:
                    journal.remove(step)
                    steps.remove((step, entry))
                    rep.faults.remove(entry)
            raise
        finally:
            step.injecting = False
            with steps_lock:
                late = closed and (step, entry) in steps
            if late:
                undo_step(step, entry)

    def during(f: Dict[str, Any], i: int) -> None:
        if stop.wait(float(f.get("delay_s", 0))):
            during_errors.append(f"fault {i + 1} ({f['type']}, when: during) was never injected: the load "
                                 f"finished before delay_s={f.get('delay_s', 0)}")
            return
        try:
            inject(f, i)
        except Exception as exc:  # noqa: BLE001
            during_errors.append(f"fault {i + 1} ({f['type']}) was not injected: {exc}")

    try:
        for i, f in enumerate(faults):
            if f.get("when", "before") == "before":
                inject(f, i)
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
        rep.fault_checks = [check_symptom(c, old) for c, old in zip(scn.get("fault_check") or [], symptoms)]
        rep.fault_checks += [check_stub_hits(f, step, before, i) for i, f, step, before in stubs]
    except KeyboardInterrupt as exc:
        interrupted = True
        error = f"interrupted ({str(exc) or 'Ctrl+C'})"
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    finally:
        if signals:
            signals.shielded = True
        stop.set()
        for th in threads:              # whoever stops a run does not wait long before kill -9: undoes first
            th.join(timeout=1 if interrupted else 30)
        with steps_lock:
            closed = True
            pending = list(steps)
        for step, entry in reversed(pending):
            undo_step(step, entry)
        undone_at = time.monotonic()
        if signals:
            signals.shielded = False

    # 5. recovery: before the invariants, which may take long and would hide how long the service took
    if scn.get("recovery") and not error and not rep.undo_failures:
        again = recovery_load(scn, opts.no_load)
        if again or scn["recovery"].get("checks"):
            rep.recovery = measure_recovery(scn, again, undone_at, silent)

    rep.reasons.extend(during_errors)
    # 6. invariants (after undoing)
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
        if rep.recovery and not rep.recovery["recovered"]:
            refuted.append(f"did not recover within {rep.recovery['within_s']:g} s of the end of the fault: "
                           + "; ".join(rep.recovery["problems"]))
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
    if scn.get("no_fault_check"):
        rep.reasons.append(f"fault not proven, on purpose: {scn['no_fault_check']}")
    rep.reasons += [f"fault {i + 1} not proven, on purpose: {f['no_fault_check']}" for i, f in enumerate(faults) if f.get("no_fault_check")]
    if not rep.settled:
        rep.reasons.append("not settled: the message may still be in process; recreate the environment before the next scenario")
    if rep.undo_failures:
        rep.exit_code = 2
        rep.reasons.insert(0, "FAILED TO UNDO — the environment may still have the fault injected; "
                              "when its cause is solved, run `chaos.py cleanup`")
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
        if rep.recovery:
            r, st = rep.recovery, rep.recovery["load"]
            out += ["## Recovery", "",
                    f"**{'Recovered ' + format(r['after_s'], 'g') + ' s after' if r['recovered'] else 'Did not recover after'} "
                    f"the end of the fault** (limit {r['within_s']:g} s, {r['rounds']} round(s))", ""]
            if st:
                out += [f"- Last load: {st['requests']} req, error {_fmt_rate(st)}, p99 {_fmt_ms(st, 'p99_ms')}, "
                        f"status {_fmt_status(st)}"]
            out += [f"- {c['name']}: {c['value']} (expected {c['expected']})" for c in r["checks"] if not c["error"]]
            out += [f"- {x}" for x in r["problems"]] + [""]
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
    if rep.recovery:
        r = rep.recovery
        out.append(f"recovery: {format(r['after_s'], 'g') + ' s' if r['recovered'] else 'DID NOT RECOVER'} "
                   f"(limit {r['within_s']:g} s, {r['rounds']} round(s))")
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
    try:
        with SignalGuard() as signals:
            rep = run_scenario(scn, args, signals)
    except KeyboardInterrupt as exc:                       # before the faults or after undoing them
        left = any(d.get("pid") == os.getpid() for _, d in pending_runs())
        print(f"error: interrupted ({str(exc) or 'Ctrl+C'}), " + ("faults may still be on: run `chaos.py cleanup`" if left
                                                             else "no fault is on"), file=sys.stderr)
        return 2
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    emit(render_report(rep, args.format), args.output)
    return rep.exit_code


def cmd_cleanup(args: argparse.Namespace) -> int:
    """Undoes what killed runs left on. A step that fails stays recorded, to try again."""
    try:
        runs = pending_runs()
    except ScenarioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    code = 0
    for path, data in runs:
        label = f"{data['scenario']} ({data['started_at']})"
        if args.list:
            print(f"{label}: {len(data['steps'])} fault(s) to undo" + (", still running" if data["alive"] else ""))
            print("".join(f"  {x['description']}\n" for x in reversed(data["steps"])), end="")
            continue
        if data["alive"] and not args.force:
            print(f"{label}: still running (pid {data['pid']}), left alone; if it is not, use --force")
            continue
        here, lost = os.getcwd(), ""
        try:
            os.chdir(data["cwd"])                          # relative paths of the commands
        except OSError:
            lost = f"its folder no longer exists ({data['cwd']}), and the command could act on another project: run it by hand"
        failed = []
        for x in reversed(data["steps"]):
            try:
                if lost and any("shell" in a for a in x["undo"]):
                    raise RuntimeError(lost)
                run_undo(x["undo"], leftover=True)
                print(f"{label}: undone: {x['description']}")
            except Exception as exc:  # noqa: BLE001 - keeps undoing
                failed.insert(0, x)
                code = 2
                print(f"{label}: NOT undone: {x['description']}: {exc}", file=sys.stderr)
        os.chdir(here)
        write_pending(path, dict({k: v for k, v in data.items() if k != "alive"}, steps=failed))
        if failed:
            print(f"  if there is nothing left to undo (environment deleted, or undone by hand), delete {path}", file=sys.stderr)
    if not runs and not args.quiet:
        print("nothing to undo")
    return code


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
    cl = sub.add_parser("cleanup", help="undoes the faults that a killed run left on")
    cl.add_argument("--list", action="store_true", help="only shows them")
    cl.add_argument("--force", action="store_true", help="also those of a run whose process still exists")
    cl.add_argument("--quiet", action="store_true", help="prints nothing when there is nothing to undo")
    cl.set_defaults(func=cmd_cleanup)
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
