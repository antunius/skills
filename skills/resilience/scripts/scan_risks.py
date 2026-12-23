#!/usr/bin/env python3
"""Heuristic scan for resilience risks in Java/Kotlin + Spring projects — no external dependencies.

    python scan_risks.py <repo> [--format text|json|markdown] [--output FILE]
                                [--fail-on high|medium|low] [--include-tests]

Reads .java/.kt files and application*.{yml,yaml,properties}. The configuration is flattened into dotted keys
with relaxed binding (lowercase, without '-' or '_'), so `connect-timeout`, `connectTimeout` and
`connect_timeout` are the same key. Methods are extracted approximately (annotations + signature +
brace matching; `fun` in Kotlin). Ignores target/, build/, .git/, node_modules/ and, by default, src/test.

Each finding has a stable id (RES-*), severity, file, line, message, fix (pattern + § of the
references) and confidence. Every finding is a hypothesis: confirm it by reading the code.

Exit codes: 0 = no finding with severity >= --fail-on (default medium); 1 = there are findings;
2 = invalid path.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import res_yaml  # noqa: E402

HIGH, MEDIUM, LOW = "high", "medium", "low"
SEVERITY_RANK = {LOW: 1, MEDIUM: 2, HIGH: 3}
SKIP_DIRS = {"target", "build", ".git", "node_modules", ".gradle", ".idea", "out", ".mvn"}
CONFIG_FILE = re.compile(r"^application[\w.-]*\.(ya?ml|properties)$")

FIX = {
    "timeout": "Timeout per client — references/java-spring.md §2; references/patterns.md (Timeout)",
    "retry-idem": "Idempotency key at the destination, or take the retry off the write — references/patterns.md "
                  "(Idempotency key, Retry); references/java-spring.md §3 and §6",
    "backoff": "Retry with exponential backoff + jitter — references/patterns.md (Retry); "
               "references/java-spring.md §3",
    "fallback": "Decide the fallback (or document that there is none) — references/patterns.md (Fallback / degradation); "
                "references/java-spring.md §3",
    "outbox": "Transactional outbox — references/patterns.md (Transactional outbox); references/java-spring.md §5",
    "inbox": "Idempotent consumer (inbox by eventId) — references/patterns.md (Idempotent consumer); "
             "references/java-spring.md §4",
    "dlt": "DefaultErrorHandler + DeadLetterPublishingRecoverer with backoff — references/patterns.md "
           "(DLT + retry topic); references/java-spring.md §4",
    "commit": "Commit/ack only after the effect is committed — references/java-spring.md §4",
    "idem-key": "Idempotency-Key with stored response + unique constraint — references/patterns.md "
                "(Idempotency key); references/java-spring.md §6",
    "unique": "Unique constraint + handle DataIntegrityViolationException (the insert is the lock) — "
              "references/patterns.md (Optimistic lock / conditional update); references/java-spring.md §6–§7",
    "version": "@Version (optimistic lock) or atomic conditional update — references/patterns.md "
               "(Optimistic lock / conditional update); references/java-spring.md §7",
    "shutdown": "server.shutdown=graceful + timeout-per-shutdown-phase — references/patterns.md "
                "(Graceful shutdown + probes); references/java-spring.md §8",
    "liveness": "Liveness with livenessState only; dependencies go in readiness — references/patterns.md "
                "(Graceful shutdown + probes); references/java-spring.md §8",
    "hikari": "spring.datasource.hikari.connection-timeout — references/java-spring.md §2",
    "statement": "statement_timeout in the URL, query timeout or spring.transaction.default-timeout — "
                 "references/java-spring.md §2",
    "redis": "spring.data.redis.timeout (and connect-timeout) — references/java-spring.md §2",
    "saga": "Saga: persisted state per step, idempotent compensation and resumption — templates/patterns/saga/; "
            "references/faults/consistency.md (Failure in the middle of a flow; per-step decision); "
            "references/java-spring.md §5.1",
    "remote-tx": "Take the remote call out of the transaction (outbox or saga step) — references/faults/consistency.md "
                 "(Remote call inside the transaction); references/java-spring.md §5.1",
    "batch": "Progress per item + idempotent key per item — references/faults/consistency.md (Partial batch)",
    "swallow": "Propagate the error or write a pending/failed state — references/faults/consistency.md "
               "(Error swallowed in the middle of the flow)",
    "acks": "acks=all + enable.idempotence=true in the producer — references/java-spring.md §4",
}

IDEMPOTENCY = re.compile(r"idempot|idempotency[-_ ]?key", re.I)
TIMEOUT_TOKENS = re.compile(
    r"connectTimeout|readTimeout|setReadTimeout|setConnectTimeout|responseTimeout|CONNECT_TIMEOUT_MILLIS|"
    r"requestFactory|clientConnector|setConnectionRequestTimeout|connectionRequestTimeout")
HTTP_CREATION = re.compile(
    r"new\s+RestTemplate\s*\(\s*\)|RestClient\s*\.\s*(?:create|builder)\s*\(|WebClient\s*\.\s*(?:create|builder)\s*\(|"
    r"\bRestTemplate\s*\(\s*\)")
REMOTE_WRITE = re.compile(
    r"\.\s*post\s*\(|postForObject|postForEntity|postForLocation|\.\s*patch\s*\(|patchForObject|"
    r"HttpMethod\s*\.\s*(?:POST|PATCH)|\.\s*method\s*\(\s*HttpMethod\s*\.\s*POST")
DB_WRITE = re.compile(r"\.\s*(?:save|saveAndFlush|saveAll|persist|insert)\s*\(|jdbcTemplate\s*\.\s*update\s*\(", re.I)
MSG_SEND = re.compile(
    r"\w*kafkaTemplate\s*\.\s*send\w*\s*\(|\w*streamBridge\s*\.\s*send\s*\(|\w*rabbitTemplate\s*\.\s*convertAndSend\s*\(|"
    r"\w*sqsTemplate\s*\.\s*send\w*\s*\(", re.I)
LISTENER = re.compile(r"@(KafkaListener|RabbitListener|SqsListener)\b")
EFFECT = re.compile(
    r"\.\s*(?:save|saveAndFlush|saveAll|update|insert|persist|increment\w*|credit\w*|debit\w*|add|subtract)\s*\(|"
    r"\+=|-=|\bset\w+\s*\(\s*\w+\s*\.\s*get\w+\s*\(\s*\)\s*[-+]", re.I)
DEDUPE = re.compile(r"eventId|messageId|processed|inbox|idempot|dedup|existsBy\w*Event|on\s+conflict", re.I)
DELEGATE_CALL = re.compile(r"\b(\w+)\s*\.\s*(\w+)\s*\(")
ACK = re.compile(r"\.\s*acknowledge\s*\(\s*\)|commitSync\s*\(")
ERROR_HANDLER = re.compile(
    r"DefaultErrorHandler|DeadLetterPublishingRecoverer|@RetryableTopic|CommonErrorHandler|SeekToCurrentErrorHandler")
CHECK = re.compile(r"existsBy\w*\s*\(|findBy\w*\s*\([^;]*?\)\s*\.\s*(?:isPresent|isEmpty)\s*\(\s*\)")
SAVE = re.compile(r"\.\s*(?:save|saveAndFlush|insert|persist)\s*\(")
FIND = re.compile(r"\bfind(?:ById|By\w*)\s*\(")
RMW_JAVA = re.compile(r"\b(\w+)\s*\.\s*set(\w+)\s*\(\s*\1\s*\.\s*get\2\s*\(\s*\)\s*(?:[-+]|\.\s*(?:add|subtract)\s*\()")
RMW_KT = re.compile(r"\b(\w+)\s*\.\s*(\w+)\s*(?:[-+]=|=\s*\1\s*\.\s*\2\s*[-+])")
REDIS_CODE = re.compile(r"\b(?:RedisTemplate|StringRedisTemplate|ReactiveRedisTemplate|LettuceConnectionFactory|"
                        r"RedisCacheManager|RedisConnectionFactory)\b")
# Remote writes that REMOTE_WRITE does not cover because they only matter for a partial flow (PUT/DELETE).
REMOTE_WRITE_ANY = re.compile(
    REMOTE_WRITE.pattern + r"|\.\s*(?:put|delete)\s*\(\s*\)|\b(?:rest\w*|http\w*)\s*\.\s*(?:put|delete)\s*\(|"
    r"HttpMethod\s*\.\s*(?:PUT|DELETE)")
CLIENT_INTERFACE = re.compile(r"@(?:FeignClient|HttpExchange|RegisterRestClient)\b")
WRITE_MAPPING = re.compile(
    r"@(?:Post|Put|Patch|Delete)(?:Mapping|Exchange)\b|RequestMethod\s*\.\s*(?:POST|PUT|PATCH|DELETE)|"
    r"@(?:POST|PUT|PATCH|DELETE)\b")
REMOTE_NAME = re.compile(r"(?:Client|Gateway)$")
HTTP_LIB_TYPE = re.compile(r"^(?:Rest|Web|Http|OkHttp|CloseableHttp)\w*Client$")
READ_VERB = re.compile(
    r"^(?:get|find|list|search|fetch|read|load|query|check|is|has|exists|count|quot|consult|busc|obt|obter|cota|"
    r"calcul|verific|valid|lista|pesquis|simul)", re.I)
# Flow with durable state: persisted saga or workflow engine. "compensate()" alone is not enough (lost in a crash).
DURABLE_FLOW = re.compile(
    r"\bsaga\w*(?:Repository|Repo|Store|Orchestrator|Manager|Definition)\b|\bio\.temporal\b|\bcamunda\b|"
    r"\borg\.axonframework\b|\bSagaLifecycle\b", re.I)
COMPENSATION = re.compile(r"\bcompensa\w*\s*\(|\bcompensate\w*\s*\(|\bestorn\w*\s*\(|\brefund\w*\s*\(", re.I)
LOOP = re.compile(r"\bfor\s*\(|\.\s*forEach\s*(?:\(|\{)")
# The catch does something besides logging: rethrows, exits, compensates or records the state.
HANDLED_CATCH = re.compile(
    r"\bthrow\b|\breturn\b|\bcontinue\b|\.\s*save\w*\s*\(|\bset\w*(?:Status|Estado)\w*\s*\(|"
    r"pendent|pending|falh\w*\s*\(|fail\w*\s*\(|compensa|estorn|refund|outbox|reagend|retry", re.I)
KEYWORDS = {"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "else", "try", "do",
            "throw", "super", "this", "when", "assert"}
BAD_LIVENESS = {"db", "redis", "kafka", "rabbit", "mongo", "diskspace"}


@dataclass
class Finding:
    id: str
    severity: str
    file: str
    line: int
    message: str
    fix: str
    confidence: str = MEDIUM

    def text(self) -> str:
        return (f"{self.severity.upper():6} {self.id:13} {self.file}:{self.line}: {self.message}\n"
                f"       fix: {self.fix} (confidence: {self.confidence})")


# --------------------------------------------------------------------------- configuration


def norm_key(key: str) -> str:
    """Relaxed binding: lowercase, without '-' or '_', without literal-key brackets."""
    return key.strip().strip("[]").lower().replace("-", "").replace("_", "")


def flatten(data: Any, prefix: str = "") -> Dict[str, Any]:
    """Flattens nested maps/lists into normalized dotted keys ({'a.b.0': v})."""
    out: Dict[str, Any] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            parts = [norm_key(p) for p in re.split(r"\.(?![^\[]*\])", str(k))]
            key = ".".join(([prefix] if prefix else []) + parts)
            out.update(flatten(v, key))
    elif isinstance(data, list):
        for i, v in enumerate(data):
            out.update(flatten(v, f"{prefix}.{i}" if prefix else str(i)))
    else:
        out[prefix] = data
    return out


def value_str(v: Any) -> str:
    """Normalizes configuration values for comparison (bool → 'true'/'false')."""
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v).strip()


@dataclass
class ConfigEntry:
    value: Any
    file: str
    line: int


class Config:
    """Aggregated configuration of all application*.{yml,yaml,properties} (all profiles)."""

    def __init__(self) -> None:
        self.entries: Dict[str, List[ConfigEntry]] = {}
        self.files: List[str] = []

    def add(self, key: str, value: Any, file: str, line: int) -> None:
        self.entries.setdefault(key, []).append(ConfigEntry(value, file, line))

    def get(self, key: str) -> Optional[ConfigEntry]:
        vals = self.entries.get(key)
        return vals[0] if vals else None

    def has(self, key: str) -> bool:
        return key in self.entries

    def with_prefix(self, prefix: str) -> Dict[str, List[ConfigEntry]]:
        return {k: v for k, v in self.entries.items() if k.startswith(prefix)}

    def any_key(self, pattern: str) -> Optional[Tuple[str, ConfigEntry]]:
        rx = re.compile(pattern)
        for k, v in self.entries.items():
            if rx.search(k):
                return k, v[0]
        return None

    def first_location(self) -> Tuple[str, int]:
        return (self.files[0], 1) if self.files else ("application.yml", 1)


def _yaml_line(lines: List[str], key: str) -> int:
    """Approximate line of a flattened key: looks for the last segment as 'segment:'."""
    last = key.split(".")[-1]
    if last.isdigit() and "." in key:
        last = key.split(".")[-2]
    for i, raw in enumerate(lines, 1):
        stripped = raw.strip().lstrip("- ").strip()
        m = re.match(r"^['\"\[]?([\w.\-\[\]]+)['\"\]]?\s*:", stripped)
        if m and norm_key(m.group(1).split(".")[-1]) == last:
            return i
    return 1


def parse_config_text(text: str, name: str, config: Config) -> Optional[str]:
    """Reads a configuration file into `config`. Returns an error message or None."""
    lines = text.splitlines()
    if name.endswith(".properties"):
        for i, raw in enumerate(lines, 1):
            s = raw.strip()
            if not s or s[0] in "#!":
                continue
            m = re.match(r"^([^=:\s]+)\s*[=:]\s*(.*)$", s)
            if m:
                key = ".".join(norm_key(p) for p in m.group(1).split("."))
                config.add(key, m.group(2).strip(), name, i)
        return None
    try:
        docs = res_yaml.load_all(text)
    except Exception as exc:  # noqa: BLE001 - any parser error becomes a warning
        return f"unreadable YAML in {name}: {exc}"
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        for key, value in flatten(doc).items():
            config.add(key, value, name, _yaml_line(lines, key))
    return None


# --------------------------------------------------------------------------- source code


def mask_source(text: str) -> str:
    """Replaces comments and string literals with spaces (preserving line breaks and positions)."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif c == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    out[k] = " "
            i = j
        elif text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j < 0 else j + 3
            for k in range(i + 3, max(i + 3, j - 3)):
                if text[k] != "\n":
                    out[k] = " "
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def match_brace(masked: str, open_idx: int, open_ch: str = "{", close_ch: str = "}") -> int:
    """Index of the closing character matching masked[open_idx] (or len-1 if it does not close)."""
    depth = 0
    for i in range(open_idx, len(masked)):
        ch = masked[i]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return len(masked) - 1


def header_start(masked: str, pos: int, floor: int) -> int:
    """Goes back from `pos` to the previous delimiter (; { }) outside parentheses: start of the annotations."""
    depth = 0
    i = pos - 1
    while i >= floor:
        ch = masked[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
        elif ch in ";{}" and depth <= 0:
            return i + 1
        i -= 1
    return max(floor, 0)


@dataclass
class Method:
    name: str
    header: str           # annotations + modifiers + signature (original text)
    body: str             # body (original text)
    masked_body: str
    line: int             # line of the signature
    body_line: int        # line where the body starts
    header_line: int

    def line_of(self, offset: int) -> int:
        """Line (1-based in the file) of an offset inside the body."""
        return self.body_line + self.body.count("\n", 0, offset)

    def annotation(self, name: str) -> Optional[str]:
        """Text of the annotation @name(...) in the header (with arguments), or None."""
        m = re.search(r"@" + name + r"\b", self.header)
        if not m:
            return None
        rest = self.header[m.end():]
        stripped = rest.lstrip()
        if stripped.startswith("("):
            start = m.end() + (len(rest) - len(stripped))
            end = match_brace(self.header, start, "(", ")")
            return self.header[m.start():end + 1]
        return self.header[m.start():m.end()]


JAVA_SIG = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
KT_FUN = re.compile(r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)\s*\(")


def extract_methods(text: str, kotlin: bool = False) -> List[Method]:
    """Extracts methods approximately (Java: signature + '{'; Kotlin: `fun`)."""
    masked = mask_source(text)
    methods: List[Method] = []
    pos, last_end = 0, 0
    rx = KT_FUN if kotlin else JAVA_SIG
    while True:
        m = rx.search(masked, pos)
        if not m:
            break
        name = m.group(1)
        paren = masked.index("(", m.start(1))
        close = match_brace(masked, paren, "(", ")")
        if not kotlin:
            prev = masked[:m.start(1)].rstrip()
            prev_word = re.search(r"(\w+)\s*$", prev)
            if name in KEYWORDS or prev.endswith(".") or (prev_word and prev_word.group(1) in ("new", "record")):
                pos = m.end()
                continue
            after = re.match(r"\s*(?:throws\s+[\w.,\s<>]+?)?\s*\{", masked[close + 1:])
            if not after or not prev or not (prev[-1].isalnum() or prev[-1] in "_>]?"):
                pos = m.end()
                continue
            body_open = close + 1 + after.end()
        else:
            after = re.match(r"\s*(?::\s*[\w.<>?,\s*]+?)?\s*([{=])", masked[close + 1:])
            if not after:
                pos = m.end()
                continue
            body_open = close + 1 + after.end()
        if masked[body_open - 1] == "{":
            body_end = match_brace(masked, body_open - 1)
            body_start = body_open
        else:  # Kotlin with an expression body
            body_start = body_open
            nxt = re.search(r"\n\s*\n|\n\s*@|\bfun\b|\n\s*}", masked[body_start:])
            body_end = body_start + (nxt.start() if nxt else len(masked) - body_start)
        hstart = header_start(masked, m.start(1), last_end)
        header = text[hstart:body_start]
        methods.append(Method(
            name=name, header=header, body=text[body_start:body_end], masked_body=masked[body_start:body_end],
            line=text.count("\n", 0, m.start(1)) + 1, body_line=text.count("\n", 0, body_start) + 1,
            header_line=text.count("\n", 0, hstart + len(header) - len(header.lstrip())) + 1))
        pos = last_end = body_end + 1
    return methods


@dataclass
class SourceFile:
    path: str
    rel: str
    text: str
    kotlin: bool
    masked: str = ""
    methods: List[Method] = field(default_factory=list)

    def line_at(self, idx: int) -> int:
        return self.text.count("\n", 0, idx) + 1


@dataclass
class EntityInfo:
    name: str
    has_version: bool
    file: str


def find_entities(src: SourceFile) -> List[EntityInfo]:
    """Classes annotated with @Entity and whether they have @Version (includes Kotlin constructor parameters)."""
    out = []
    for m in re.finditer(r"@Entity\b", src.masked):
        cm = re.search(r"\bclass\s+(\w+)", src.masked[m.end():])
        if not cm:
            continue
        start = m.end() + cm.start()
        brace = src.masked.find("{", start)
        nxt_class = re.search(r"\n\s*(?:@\w+[^\n]*\n\s*)*(?:public\s+|data\s+|open\s+)?class\s", src.masked[start + 5:])
        if brace >= 0 and (not nxt_class or brace < start + 5 + nxt_class.start()):
            end = match_brace(src.masked, brace)
        else:
            end = start + 5 + nxt_class.start() if nxt_class else len(src.masked)
        out.append(EntityInfo(cm.group(1), "@Version" in src.masked[start:end + 1], src.rel))
    return out


def find_repositories(src: SourceFile) -> Dict[str, str]:
    """Map repository → entity from `XRepository extends JpaRepository<E, ID>` (or `: JpaRepository`)."""
    out = {}
    for m in re.finditer(r"interface\s+(\w+)\s*(?:extends|:)\s*[\w.]*(?:Jpa|Crud|PagingAndSorting|Mongo|"
                         r"ListCrud|Reactive\w*|R2dbc|)Repository\s*<\s*([\w.]+)", src.masked):
        out[m.group(1)] = m.group(2).split(".")[-1]
    return out


def locked_finders(src: SourceFile) -> List[str]:
    """Names of repository methods annotated with @Lock."""
    return [m.group(1) for m in re.finditer(r"@Lock\b[^;{}]*?\b(\w+)\s*\(", src.masked)]


# --------------------------------------------------------------------------- scan


def iter_files(root: str, include_tests: bool) -> Iterable[str]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel = os.path.relpath(dirpath, root).replace(os.sep, "/")
        if not include_tests and ("/src/test" in f"/{rel}" or rel.startswith("src/test")):
            dirnames[:] = []
            continue
        for fn in sorted(filenames):
            yield os.path.join(dirpath, fn)


class Scanner:
    """Applies the RES-* rules to a repository."""

    def __init__(self, root: str, include_tests: bool = False) -> None:
        self.root = root
        self.include_tests = include_tests
        self.sources: List[SourceFile] = []
        self.config = Config()
        self.warnings: List[str] = []
        self.findings: List[Finding] = []

    # ---- loading
    def load(self) -> None:
        for path in iter_files(self.root, self.include_tests):
            fn = os.path.basename(path)
            rel = os.path.relpath(path, self.root).replace(os.sep, "/")
            if fn.endswith((".java", ".kt")):
                text = _read(path)
                src = SourceFile(path, rel, text, fn.endswith(".kt"))
                src.masked = mask_source(text)
                src.methods = extract_methods(text, src.kotlin)
                self.sources.append(src)
            elif CONFIG_FILE.match(fn):
                self.config.files.append(rel)
                err = parse_config_text(_read(path), rel, self.config)
                if err:
                    self.warnings.append(err)

    def add(self, rule: str, severity: str, file: str, line: int, message: str, fix: str,
            confidence: str = MEDIUM) -> None:
        self.findings.append(Finding(rule, severity, file, line, message, FIX[fix], confidence))

    def scan(self) -> List[Finding]:
        self.load()
        self.entities: Dict[str, EntityInfo] = {}
        self.repos: Dict[str, str] = {}
        self.locked: set = set()
        for src in self.sources:
            for e in find_entities(src):
                self.entities[e.name] = e
            self.repos.update(find_repositories(src))
            self.locked.update(locked_finders(src))
        for rule in (self.r_http, self.r_feign, self.r_retry, self.r_cb, self.r_dual_write, self.r_partial_flow, self.r_listeners,
                     self.r_post, self.r_check_then_act, self.r_rmw, self.r_lifecycle, self.r_db, self.r_cache,
                     self.r_kafka_acks):
            rule()
        self.findings.sort(key=lambda f: (-SEVERITY_RANK[f.severity], f.file, f.line, f.id))
        return self.findings

    # ---- HTTP
    def r_http(self) -> None:
        global_timeout = self.config.any_key(r"^spring\.http\.(?:reactive)?clients?\.(?:[\w.]*\.)?(?:connect|read)timeout$")
        if global_timeout:
            return
        for src in self.sources:
            has_tokens = bool(TIMEOUT_TOKENS.search(src.masked))
            if has_tokens:
                continue
            hits = [m for m in HTTP_CREATION.finditer(src.masked)
                    if not (m.group(0).startswith("RestTemplate") and not src.kotlin)]
            for m in re.finditer(r"RestTemplateBuilder", src.masked):
                if re.search(r"\.\s*build\s*\(\s*\)", src.masked[m.end():]):
                    hits.append(m)
                    break
            for m in hits:
                kind = re.sub(r"\s+", " ", m.group(0)).rstrip("(")
                self.add("RES-HTTP-01", HIGH, src.rel, src.line_at(m.start()),
                         f"HTTP client created without a timeout ({kind}): without connect/read timeout a slow dependency "
                         "holds the thread forever", "timeout", HIGH)

    def r_feign(self) -> None:
        for src in self.sources:
            for m in re.finditer(r"@FeignClient\b", src.masked):
                args = ""
                rest = src.text[m.end():]
                if rest.lstrip().startswith("("):
                    start = m.end() + (len(rest) - len(rest.lstrip()))
                    args = src.text[start:match_brace(src.masked, start, "(", ")") + 1]
                nm = re.search(r"(?:name|value)\s*=\s*\"([^\"]+)\"", args) or re.search(r"\(\s*\"([^\"]+)\"", args)
                name = norm_key(nm.group(1)) if nm else "default"
                missing = []
                for prop in ("connecttimeout", "readtimeout"):
                    ok = any(self.config.has(f"{base}.{client}.{prop}")
                             for base in ("spring.cloud.openfeign.client.config", "feign.client.config")
                             for client in (name, "default"))
                    if not ok:
                        missing.append(prop.replace("timeout", "-timeout"))
                if missing:
                    self.add("RES-HTTP-02", HIGH, src.rel, src.line_at(m.start()),
                             f"@FeignClient '{nm.group(1) if nm else '?'}' without {', '.join(missing)} in "
                             "spring.cloud.openfeign.client.config (read default: 60 s)", "timeout", HIGH)

    # ---- retry / circuit breaker
    def r_retry(self) -> None:
        r4j = self.config.with_prefix("resilience4j.retry.")
        instances = {}
        for key in r4j:
            m = re.match(r"^resilience4j\.retry\.(instances|configs)\.([^.]+)\.", key)
            if m:
                instances.setdefault((m.group(1), m.group(2)), {})[key.split(".", 4)[4]] = r4j[key][0]

        def exp_enabled(kind: str, name: str, seen: Tuple = ()) -> bool:
            props = instances.get((kind, name), {})
            if value_str(props.get("enableexponentialbackoff", ConfigEntry(None, "", 0)).value).lower() == "true":
                return True
            if "intervalbiasedfunction" in props or "intervalfunction" in props:
                return True
            base = props.get("baseconfig")
            if base and ("configs", value_str(base.value)) not in seen:
                return exp_enabled("configs", value_str(base.value), seen + ((kind, name),))
            if kind == "instances" and ("configs", "default") in instances:
                return exp_enabled("configs", "default", seen + ((kind, name),))
            return False

        for (kind, name), props in instances.items():
            if kind != "instances":
                continue
            if not exp_enabled(kind, name):
                entry = next(iter(props.values()))
                self.add("RES-RETRY-02", MEDIUM, entry.file, entry.line,
                         f"Resilience4j retry '{name}' without exponential backoff (enable-exponential-backoff): "
                         "fixed-wait attempts synchronize clients and amplify the load", "backoff", HIGH)

        for src in self.sources:
            for meth in src.methods:
                retry = meth.annotation("Retry")
                retryable = meth.annotation("Retryable")
                if not (retry or retryable):
                    continue
                w = REMOTE_WRITE.search(meth.masked_body) or REMOTE_WRITE.search(meth.body)
                if w and not IDEMPOTENCY.search(src.text):
                    self.add("RES-RETRY-01", HIGH, src.rel, meth.line,
                             f"{meth.name}(): retry on a remote write without an idempotency key — each attempt may "
                             "repeat the effect (duplicate charge/order)", "retry-idem", HIGH)
                if retryable and "backoff" not in retryable.lower():
                    self.add("RES-RETRY-02", MEDIUM, src.rel, meth.line,
                             f"{meth.name}(): @Retryable without backoff (default: fixed 1 s, no jitter)", "backoff", HIGH)
                if retry and not retryable:
                    nm = re.search(r"name\s*=\s*\"([^\"]+)\"", retry)
                    if nm and not any(k[1] == nm.group(1) for k in instances) \
                            and not (("configs", "default") in instances and exp_enabled("configs", "default")):
                        self.add("RES-RETRY-02", MEDIUM, src.rel, meth.line,
                                 f"{meth.name}(): @Retry(name=\"{nm.group(1)}\") without configuration — uses the default "
                                 "(fixed 500 ms wait, no exponential backoff)", "backoff", MEDIUM)

    def r_cb(self) -> None:
        for src in self.sources:
            for meth in src.methods:
                cb = meth.annotation("CircuitBreaker")
                if cb and "fallbackMethod" not in cb:
                    self.add("RES-CB-01", LOW, src.rel, meth.line,
                             f"{meth.name}(): @CircuitBreaker without fallbackMethod — decide explicitly what "
                             "happens with the circuit open (CallNotPermittedException)", "fallback", HIGH)

    # ---- consistency and messaging
    def r_dual_write(self) -> None:
        for src in self.sources:
            for meth in src.methods:
                db = DB_WRITE.search(meth.masked_body)
                send = MSG_SEND.search(meth.masked_body)
                if db and send:
                    self.add("RES-CONS-01", HIGH, src.rel, meth.line_of(send.start()),
                             f"{meth.name}(): dual write — writes to the database and publishes a message in the same method; a "
                             "failure between the two leaves database and events diverging", "outbox", HIGH)

    # ---- partial flow (several remote writes, no saga)
    def _index_types(self) -> None:
        """Indexes to resolve `field.method()`: type → sources, interface → implementations, client → writes."""
        self.types: Dict[str, List[SourceFile]] = {}
        self.impls: Dict[str, List[SourceFile]] = {}
        self.client_ops: Dict[str, Dict[str, bool]] = {}      # declarative client → {method: is it a write?}
        for src in self.sources:
            for m in re.finditer(r"\b(class|interface|object)\s+(\w+)([^{;]*)\{", src.masked):
                name, tail = m.group(2), m.group(3)
                self.types.setdefault(name, []).append(src)
                parents = re.search(r"\b(?:implements|extends)\b(.*)|\)\s*:(.*)|^\s*:(.*)", tail, re.S)
                for parent in re.findall(r"\b[A-Z]\w*", parents.group(0) if parents else ""):
                    self.impls.setdefault(parent, []).append(src)
                head = src.masked[header_start(src.masked, m.start(), 0):m.start()]
                if m.group(1) != "interface":
                    continue
                body = src.masked[m.end():match_brace(src.masked, m.end() - 1)]
                if not (CLIENT_INTERFACE.search(head) or re.search(r"@(?:Post|Put|Patch|Delete|Get)Exchange\b", body)):
                    continue
                ops = self.client_ops.setdefault(name, {})
                for decl in (body.split(";") if not src.kotlin else re.split(r"(?=\n\s*@\w+(?:Mapping|Exchange))", body)):
                    sig = re.search(r"\bfun\s+(\w+)\s*\(", decl) if src.kotlin else \
                        re.search(r"[\w>\]]\s+(\w+)\s*\((?![^@]*@\w+Mapping)", decl)
                    if sig:
                        ops[sig.group(1)] = bool(WRITE_MAPPING.search(decl))

    @staticmethod
    def _var_type(src: SourceFile, var: str) -> Optional[str]:
        m = re.search(r"\b([A-Z]\w*)(?:\s*<[^;=(){}]*>)?\s+" + re.escape(var) + r"\s*[;=,)]", src.masked) or \
            re.search(r"\b" + re.escape(var) + r"\s*:\s*([A-Z]\w*)", src.masked)
        return m.group(1) if m else None

    def _callees(self, src: SourceFile, meth: Method) -> List[Tuple[int, Optional[str], str, List[Tuple[SourceFile, Method]]]]:
        """Calls in the body: (position, target type, name, repository methods that may serve it)."""
        out = []
        for m in re.finditer(r"(?:\b(\w+)\s*\.\s*)?\b([A-Za-z_]\w*)\s*\(", meth.masked_body):
            var, name = m.group(1), m.group(2)
            before = meth.masked_body[:m.start()].rstrip()
            if not var or var == "this":
                if name in KEYWORDS or before.endswith((".", "new")):
                    continue
                targets = [(src, x) for x in src.methods if x.name == name and x is not meth]
                if targets:
                    out.append((m.start(), None, name, targets))
                continue
            if before.endswith(".") and not before.endswith("this."):
                continue
            typ = self._var_type(src, var)
            if not typ:
                continue
            targets = [(s, x) for s in self.types.get(typ, []) + self.impls.get(typ, [])
                       for x in s.methods if x.name == name and x is not meth]
            out.append((m.start(), typ, name, targets))
        return out

    def _remote_sites(self, src: SourceFile, meth: Method, depth: int = 3,
                      seen: Tuple[int, ...] = ()) -> Dict[int, Tuple[str, bool]]:
        """The method's remote writes: call position → (label, resolved in the code?). Follows up to 3 levels.

        A delegated call counts as a single point, so whoever calls an already reported flow does not repeat the finding.
        """
        if id(meth) in self._sites:
            return self._sites[id(meth)]
        sites: Dict[int, Tuple[str, bool]] = {
            m.start(): (re.sub(r"\s+", "", m.group(0)).strip(".(") or "http", True)
            for m in REMOTE_WRITE_ANY.finditer(meth.masked_body)}
        for pos, typ, name, targets in self._callees(src, meth):
            label = f"{typ}.{name}" if typ else name
            if typ in self.client_ops:
                if self.client_ops[typ].get(name):
                    sites[pos] = (label, True)
                continue
            if targets:
                if depth > 0 and any(self._remote_sites(s, t, depth - 1, seen + (id(meth),))
                                     for s, t in targets if id(t) not in seen):
                    sites[pos] = (label, True)
                continue
            if typ and REMOTE_NAME.search(typ) and not HTTP_LIB_TYPE.match(typ) and not READ_VERB.match(name):
                sites[pos] = (label, False)
        if not seen:
            self._sites[id(meth)] = sites
        return sites

    @staticmethod
    def _drop_exclusive(body: str, sites: Dict[int, Tuple[str, bool]]) -> List[int]:
        """Positions in order, counting only the largest branch of each if/else (the two never run together)."""
        kept = set(sites)
        for m in re.finditer(r"\}\s*else\b[^{;]*\{", body):
            depth, i = 0, m.start()
            while i >= 0:                                   # goes back to the '{' that opens the previous branch
                depth += {"}": 1, "{": -1}.get(body[i], 0)
                if depth == 0:
                    break
                i -= 1
            a = {p for p in kept if i < p < m.start()}
            b = {p for p in kept if m.end() <= p < match_brace(body, m.end() - 1)}
            if a and b:
                kept -= a if len(a) < len(b) else b
        return sorted(kept)

    def _listener_reach(self) -> set:
        """ids of the methods executed from a listener (up to 3 levels)."""
        reach: set = set()
        frontier = [(s, m) for s in self.sources for m in s.methods if LISTENER.search(m.header)]
        for _ in range(4):
            nxt = []
            for s, m in frontier:
                if id(m) not in reach:
                    reach.add(id(m))
                    nxt += [t for _, _, _, ts in self._callees(s, m) for t in ts]
            frontier = nxt
        return reach

    @staticmethod
    def _transactional(src: SourceFile, meth: Method) -> bool:
        ann = meth.annotation("Transactional")
        if ann is None:
            cls = re.search(r"@Transactional\b(\s*\([^)]*\))?(?=[^;{}]*\bclass\b)", src.masked)
            ann = cls.group(0) if cls else None
        return bool(ann) and not re.search(r"readOnly\s*=\s*true|NOT_SUPPORTED|NEVER", ann)

    def r_partial_flow(self) -> None:
        self._index_types()
        self._sites: Dict[int, Dict[int, Tuple[str, bool]]] = {}
        from_listener = self._listener_reach()
        for src in self.sources:
            if DURABLE_FLOW.search(src.masked) or DURABLE_FLOW.search(src.text[:src.text.find("{")]):
                continue
            for meth in src.methods:
                sites = self._remote_sites(src, meth)
                if not sites:
                    continue
                order = self._drop_exclusive(meth.masked_body, sites)
                conf = HIGH if all(sites[p][1] for p in order) else MEDIUM
                in_tx = self._transactional(src, meth)
                listener = id(meth) in from_listener
                sends = [m.start() for m in MSG_SEND.finditer(meth.masked_body)]
                steps = len(order) + len(sends)
                if steps >= 2:
                    names = ", ".join(sites[p][0] for p in order[:4]) + (", …" if len(order) > 4 else "") + \
                        (" + message publication" if sends else "")
                    extra = ""
                    if listener:
                        extra += "; on redelivery the steps already applied run again, and the inbox alone does not prevent it " \
                                 "(a rollback erases the record; outside the transaction, the message is taken as processed)"
                    if in_tx:
                        extra += "; the @Transactional rollback does not undo the remote calls"
                    if COMPENSATION.search(meth.masked_body):
                        extra += "; there is compensation in the code, but without persisted state it is lost in a crash"
                    self.add("RES-CONS-02", HIGH if listener or in_tx or steps >= 3 else MEDIUM, src.rel,
                             meth.line_of(order[1] if len(order) > 1 else order[0]),
                             f"{meth.name}(): {steps} external effects in sequence ({names}) without a saga — a failure or "
                             f"crash midway leaves the previous ones applied{extra}", "saga", conf)
                elif in_tx:
                    self.add("RES-CONS-03", MEDIUM, src.rel, meth.line_of(order[0]),
                             f"{meth.name}(): remote write ({sites[order[0]][0]}) inside @Transactional — the "
                             "rollback does not undo it, and the pool connection is held while the dependency responds",
                             "remote-tx", conf)
                self._loop_and_swallow(src, meth, sites, conf)

    def _loop_and_swallow(self, src: SourceFile, meth: Method, sites: Dict[int, Tuple[str, bool]], conf: str) -> None:
        body = meth.masked_body
        if not IDEMPOTENCY.search(meth.body):
            for m in LOOP.finditer(body):
                if body[m.end() - 1] == "{":
                    start, end = m.end() - 1, match_brace(body, m.end() - 1)
                else:
                    start, end = m.end(), match_brace(body, m.end() - 1, "(", ")")
                    if not m.group(0).lstrip().startswith("."):              # for (...) { ... } or for (...) stmt;
                        start = end + 1
                        block = re.match(r"\s*\{", body[start:])
                        semi = body.find(";", start)
                        end = match_brace(body, start + block.end() - 1) if block else (semi if semi >= 0 else len(body))
                hit = next((p for p in sorted(sites) if start <= p <= end), None)
                if hit is not None:
                    self.add("RES-CONS-04", MEDIUM, src.rel, meth.line_of(hit),
                             f"{meth.name}(): remote write ({sites[hit][0]}) inside a loop — if item N fails, the "
                             "previous ones have already been applied and redoing the batch repeats them", "batch", conf)
                    break
        for m in re.finditer(r"\btry\b[^{]*\{", body):
            end = match_brace(body, m.end() - 1)
            hit = next((p for p in sorted(sites) if m.end() <= p <= end), None)
            if hit is None:
                continue
            pos = end + 1
            while True:
                c = re.match(r"\s*catch\s*\([^)]*\)\s*\{", body[pos:])
                if not c:
                    break
                cend = match_brace(body, pos + c.end() - 1)
                if not HANDLED_CATCH.search(meth.body[pos + c.end():cend]):
                    self.add("RES-CONS-05", MEDIUM, src.rel, meth.line_of(pos + c.start() + len(c.group(0)) - len(c.group(0).lstrip())),
                             f"{meth.name}(): error from {sites[hit][0]} swallowed in the catch — the flow goes on as if the step "
                             "had succeeded; acceptable only for an accessory step, never for payment or stock",
                             "swallow", MEDIUM)
                    break
                pos = cend + 1

    def _method_named(self, name: str, exclude: "Method") -> Optional["Method"]:
        """First method in the repository with that name (approximate call resolution)."""
        for src in self.sources:
            for m in src.methods:
                if m.name == name and m is not exclude:
                    return m
        return None

    def r_listeners(self) -> None:
        listeners = []
        for src in self.sources:
            for meth in src.methods:
                lm = LISTENER.search(meth.header)
                if not lm:
                    continue
                listeners.append((src, meth, lm.group(1)))
                eff = EFFECT.search(meth.masked_body)
                eff_pos = eff.start() if eff else None
                dedupe = bool(DEDUPE.search(meth.body))
                if not eff:
                    # the effect is often delegated to a service: follow one call level
                    for call in DELEGATE_CALL.finditer(meth.masked_body):
                        target = self._method_named(call.group(2), exclude=meth)
                        if target and EFFECT.search(target.masked_body):
                            eff_pos = call.start()
                            dedupe = dedupe or bool(DEDUPE.search(target.body))
                            break
                if eff_pos is not None and not dedupe:
                    self.add("RES-MSG-01", HIGH, src.rel, meth.line_of(eff_pos),
                             f"{meth.name}(): @{lm.group(1)} with an effect and no deduplication (eventId/inbox) — "
                             "delivery is at-least-once, a redelivery applies the effect again", "inbox", MEDIUM)
                ack = ACK.search(meth.masked_body)
                if ack and eff_pos is not None and ack.start() < eff_pos:
                    self.add("RES-MSG-03", HIGH, src.rel, meth.line_of(ack.start()),
                             f"{meth.name}(): acknowledge/commit before the effect — if the effect fails, the message "
                             "has already been committed and is lost", "commit", HIGH)
        kafka = [x for x in listeners if x[2] == "KafkaListener"]
        if kafka and not any(ERROR_HANDLER.search(s.masked) for s in self.sources):
            src, meth, _ = kafka[0]
            self.add("RES-MSG-02", MEDIUM, src.rel, meth.line,
                     "there is a @KafkaListener and no DefaultErrorHandler/DeadLetterPublishingRecoverer/@RetryableTopic: "
                     "a poisoned message blocks the partition or is discarded", "dlt", HIGH)
        for key in ("spring.kafka.consumer.enableautocommit", "spring.kafka.consumer.properties.enable.auto.commit"):
            e = self.config.get(key)
            if e and value_str(e.value).lower() == "true":
                self.add("RES-MSG-03", MEDIUM, e.file, e.line,
                         "enable-auto-commit: true commits by time, regardless of whether the effect was applied",
                         "commit", HIGH)

    # ---- business rules
    def r_post(self) -> None:
        for src in self.sources:
            for meth in src.methods:
                rm = meth.annotation("RequestMapping") or ""
                if not (meth.annotation("PostMapping") or "RequestMethod.POST" in rm):
                    continue
                if not IDEMPOTENCY.search(meth.header + meth.body) and not IDEMPOTENCY.search(src.text):
                    self.add("RES-BIZ-01", MEDIUM, src.rel, meth.line,
                             f"{meth.name}(): POST without Idempotency-Key — a double click or a client/gateway retry "
                             "repeats the effect", "idem-key", MEDIUM)

    def r_check_then_act(self) -> None:
        for src in self.sources:
            for meth in src.methods:
                chk = CHECK.search(meth.masked_body)
                if chk and SAVE.search(meth.masked_body, chk.end()):
                    self.add("RES-BIZ-02", MEDIUM, src.rel, meth.line_of(chk.start()),
                             f"{meth.name}(): check-then-act ('exists?' and then save) — two simultaneous "
                             "requests pass the check and both write", "unique", MEDIUM)

    def _resolve_type(self, src: SourceFile, meth: Method, var: str) -> Optional[str]:
        """Type of the variable: explicit local declaration or entity of the repository used in findBy."""
        decl = re.search(r"\b([A-Z]\w*)(?:<[^>]*>)?\s+" + re.escape(var) + r"\s*=", meth.masked_body) or \
            re.search(r"\b(?:val|var)\s+" + re.escape(var) + r"\s*:\s*([A-Z]\w*)", meth.masked_body)
        if decl and decl.group(1) not in ("Optional",):
            return decl.group(1)
        assign = re.search(r"\b" + re.escape(var) + r"\s*=\s*(\w+)\s*\.\s*find", meth.masked_body)
        if not assign:
            return None
        repo_var = assign.group(1)
        field_decl = re.search(r"\b(\w+Repository|\w+Repo)\s+" + re.escape(repo_var) + r"\b", src.masked) or \
            re.search(r"\b" + re.escape(repo_var) + r"\s*:\s*(\w+)", src.masked)
        if field_decl and field_decl.group(1) in self.repos:
            return self.repos[field_decl.group(1)]
        base = re.sub(r"(Repository|Repo|s)$", "", field_decl.group(1) if field_decl else repo_var)
        base = re.sub(r"(Repository|Repo)$", "", base)
        return base[:1].upper() + base[1:] if base else None

    def r_rmw(self) -> None:
        for src in self.sources:
            for meth in src.methods:
                if not FIND.search(meth.masked_body) or "@Lock" in meth.header or "PESSIMISTIC" in meth.body:
                    continue
                finders = re.findall(r"\b(find\w*)\s*\(", meth.masked_body)
                if any(f in self.locked for f in finders):
                    continue
                rx = RMW_KT if src.kotlin else RMW_JAVA
                for m in rx.finditer(meth.masked_body):
                    var = m.group(1)
                    typ = self._resolve_type(src, meth, var)
                    ent = self.entities.get(typ or "")
                    if ent and ent.has_version:
                        continue
                    if ent:
                        conf, what = HIGH, f"entity {ent.name} has no @Version"
                    elif typ and typ in self.entities:
                        continue
                    else:
                        conf, what = LOW, f"type of '{var}' not resolved ({typ or '?'}); check whether there is a @Version"
                    self.add("RES-BIZ-03", MEDIUM, src.rel, meth.line_of(m.start()),
                             f"{meth.name}(): read-modify-write (reads, computes and writes) — concurrent updates "
                             f"are lost (lost update/oversell); {what}", "version", conf)
                    break

    # ---- lifecycle and infrastructure
    def r_lifecycle(self) -> None:
        app = next(((s, m) for s in self.sources for m in [re.search(r"@SpringBootApplication\b", s.masked)] if m),
                   None)
        if app:
            e = self.config.get("server.shutdown")
            if not e or value_str(e.value).lower() != "graceful":
                src, m = app
                self.add("RES-LIFE-01", MEDIUM, src.rel, src.line_at(m.start()),
                         "Spring Boot app without server.shutdown=graceful — deploy/scale-in cuts in-flight "
                         "requests", "shutdown", HIGH)
        for key, entries in self.config.with_prefix("management.endpoint.health.group.liveness.include").items():
            for e in entries:
                tokens = {t.strip().lower() for t in re.split(r"[,\s]+", value_str(e.value)) if t.strip()}
                bad = sorted(tokens & BAD_LIVENESS)
                if bad:
                    self.add("RES-LIFE-02", HIGH, e.file, e.line,
                             f"liveness includes {', '.join(bad)}: the dependency goes down and Kubernetes restarts all "
                             "the pods in a cascade", "liveness", HIGH)

    def r_db(self) -> None:
        ds = self.config.with_prefix("spring.datasource.")
        if not ds:
            return
        entry = (self.config.get("spring.datasource.url") or next(iter(ds.values()))[0])
        if not self.config.has("spring.datasource.hikari.connectiontimeout"):
            self.add("RES-DB-01", LOW, entry.file, entry.line,
                     "datasource without spring.datasource.hikari.connection-timeout (default 30 s waiting for a connection)",
                     "hikari", MEDIUM)
        url = value_str(entry.value).lower() if self.config.get("spring.datasource.url") else ""
        has_stmt = ("statement_timeout" in url or "statementtimeout" in url or "querytimeout" in url
                    or self.config.any_key(r"(?:\.query\.timeout|querytimeout)$")
                    or self.config.has("spring.transaction.defaulttimeout")
                    or any(re.search(r"@Transactional\s*\([^)]*timeout", s.masked) for s in self.sources))
        if not has_stmt:
            self.add("RES-DB-02", LOW, entry.file, entry.line,
                     "no statement timeout (statement_timeout in the URL, query.timeout or "
                     "spring.transaction.default-timeout): a stuck query holds the pool's connection", "statement",
                     MEDIUM)

    def r_cache(self) -> None:
        cfg = self.config.any_key(r"^spring\.(?:data\.)?redis\.") or (
            ("spring.cache.type", self.config.get("spring.cache.type"))
            if value_str(getattr(self.config.get("spring.cache.type"), "value", "")).lower() == "redis" else None)
        code = next(((s, m) for s in self.sources for m in [REDIS_CODE.search(s.masked)] if m), None)
        if not (cfg or code):
            return
        if self.config.has("spring.data.redis.timeout") or self.config.has("spring.redis.timeout"):
            return
        if cfg:
            file, line = cfg[1].file, cfg[1].line
        else:
            file, line = code[0].rel, code[0].line_at(code[1].start())
        self.add("RES-CACHE-01", MEDIUM, file, line,
                 "Redis in use without spring.data.redis.timeout (Lettuce waits up to 60 s with Redis down)", "redis",
                 HIGH if cfg else MEDIUM)

    def r_kafka_acks(self) -> None:
        for key in ("spring.kafka.producer.acks", "spring.kafka.producer.properties.acks"):
            for e in self.config.entries.get(key, []):
                if value_str(e.value) in ("0", "1"):
                    self.add("RES-KAFKA-01", MEDIUM, e.file, e.line,
                             f"producer with acks={value_str(e.value)}: a confirmed message can be lost if the leader "
                             "goes down", "acks", HIGH)
        for src in self.sources:
            for m in re.finditer(r"ACKS_CONFIG\s*,\s*\"?([01])\"?", src.text):
                self.add("RES-KAFKA-01", MEDIUM, src.rel, src.line_at(m.start()),
                         f"producer with acks={m.group(1)} in the code", "acks", HIGH)


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


# --------------------------------------------------------------------------- output


def summarize(findings: List[Finding]) -> Dict[str, int]:
    return {sev: sum(1 for f in findings if f.severity == sev) for sev in (HIGH, MEDIUM, LOW)}


def render(findings: List[Finding], fmt: str, repo: str, warnings: List[str]) -> str:
    summary = summarize(findings)
    if fmt == "json":
        return json.dumps({"repo": repo, "summary": summary, "warnings": warnings,
                           "findings": [asdict(f) for f in findings]}, ensure_ascii=False, indent=2) + "\n"
    if fmt == "markdown":
        out = [f"# Resilience risks — `{repo}`", "",
               f"**{len(findings)} finding(s):** {summary[HIGH]} high · {summary[MEDIUM]} medium · {summary[LOW]} low. "
               "Every finding is a hypothesis: confirm it in the code before fixing.", ""]
        titles = {HIGH: "High", MEDIUM: "Medium", LOW: "Low"}
        for sev in (HIGH, MEDIUM, LOW):
            group = [f for f in findings if f.severity == sev]
            if not group:
                continue
            out += [f"## {titles[sev]} severity — {len(group)}", "",
                    "| ID | Location | Finding | Fix | Confidence |", "|---|---|---|---|---|"]
            for f in group:
                cell = lambda s: s.replace("|", "\\|")  # noqa: E731
                out.append(f"| {f.id} | `{f.file}:{f.line}` | {cell(f.message)} | {cell(f.fix)} | {f.confidence} |")
            out.append("")
        if warnings:
            out += ["## Warnings", ""] + [f"- {w}" for w in warnings] + [""]
        if not findings:
            out += ["No findings.", ""]
        return "\n".join(out)
    lines = [f.text() for f in findings]
    lines += [f"WARNING  {w}" for w in warnings]
    lines.append(f"{len(findings)} finding(s): {summary[HIGH]} high, {summary[MEDIUM]} medium, {summary[LOW]} low")
    return "\n".join(lines) + "\n"


def scan(repo: str, include_tests: bool = False) -> Tuple[List[Finding], List[str]]:
    """API for tests: returns (findings, warnings)."""
    s = Scanner(repo, include_tests)
    return s.scan(), s.warnings


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Heuristic scan for resilience risks (Java/Kotlin + Spring).")
    ap.add_argument("repo", help="repository root")
    ap.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    ap.add_argument("--output", help="writes the output to this file")
    ap.add_argument("--fail-on", choices=[HIGH, MEDIUM, LOW], default=MEDIUM,
                    help="minimum severity that makes the exit code 1 (default: medium)")
    ap.add_argument("--include-tests", action="store_true", help="includes src/test in the scan")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.repo):
        print(f"error: directory not found: {args.repo}", file=sys.stderr)
        return 2
    findings, warnings = scan(args.repo, args.include_tests)
    text = render(findings, args.format, args.repo, warnings)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"report written to {args.output} ({len(findings)} finding(s))")
    else:
        sys.stdout.write(text)
    threshold = SEVERITY_RANK[args.fail_on]
    return 1 if any(SEVERITY_RANK[f.severity] >= threshold for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
