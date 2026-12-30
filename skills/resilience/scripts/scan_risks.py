#!/usr/bin/env python3
"""Heuristic scan for resilience risks in Java/Kotlin + Spring projects — no external dependencies.

    python scan_risks.py <repo> [--format text|json|markdown] [--output FILE]
                                [--fail-on high|medium|low] [--include-tests] [--flows | --failure-points]

Reads .java/.kt files, application*.{yml,yaml,properties}, the .sql files (tables and indexes), the .js files that create MongoDB
indexes and the Maven/Gradle build files (which data stores the project uses). The configuration is flattened into dotted keys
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
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Tuple, Set

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import error_paths as ep  # noqa: E402
import missing_indexes  # noqa: E402
import res_yaml  # noqa: E402
import rules_elastic  # noqa: E402
import rules_mongo  # noqa: E402
import rules_redis  # noqa: E402
from error_paths import DUPLICATE_CATCH, HANDLED_CATCH, match_brace  # noqa: E402
from stores import RELATIONAL, URL, Stores, recognize, repo_key, repository_entity, repository_store, resolved  # noqa: E402

HIGH, MEDIUM, LOW = "high", "medium", "low"
SEVERITY_RANK = {LOW: 1, MEDIUM: 2, HIGH: 3}
SKIP_DIRS = {"target", "build", ".git", "node_modules", ".gradle", ".idea", "out", ".mvn"}
CONFIG_FILE = re.compile(r"^application[\w.-]*\.(ya?ml|properties)$")
BUILD_FILE = re.compile(r"^(?:pom\.xml|build\.gradle(?:\.kts)?|.+\.versions\.toml)$")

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
    "statement-mysql": "socketTimeout in the URL (ms, above the query timeout) and query timeout or spring.transaction.default-timeout — "
                       "references/java-spring.md §2; references/faults/database.md (Missing index)",
    "statement-oracle": "oracle.jdbc.ReadTimeout in spring.datasource.hikari.data-source-properties (ms, above the query timeout) and "
                        "query timeout or spring.transaction.default-timeout — references/java-spring.md §2; "
                        "references/faults/database.md (Missing index)",
    "index": "Confirm with explain on a table of production size, then create the index without blocking writes, in a new migration — "
             "references/faults/database.md (Missing index)",
    "index-mysql": "Confirm with explain on a table of production size, then create index … algorithm=inplace lock=none in a new "
                   "migration — references/faults/database.md (Missing index)",
    "index-oracle": "Confirm with explain plan on a table of production size, then create index … online in a new migration "
                    "(Standard Edition is reported to refuse it: test on your edition) — references/faults/database.md (Missing index)",
    "index-postgres": "Confirm with explain on a table of production size, then create index concurrently in a new "
                      "migration — references/faults/database.md (Missing index)",
    "mongo-index": "Confirm with explain(\"executionStats\") on a collection of production size, then create the index in a migration — "
                   "references/faults/mongodb.md (Missing index)",
    "mongo-annotation": "Create the index in a migration (Mongock, a .js script), or indexOps(...) at startup — "
                        "references/faults/mongodb.md (Index that nobody creates)",
    "mongo-timeout": "timeoutMS (driver 5.2+) or socketTimeoutMS in the URI, above the slowest legitimate query — "
                     "references/faults/mongodb.md (No operation timeout)",
    "redis": "spring.data.redis.timeout (and connect-timeout) — references/java-spring.md §2",
    "redis-block": "SCAN with a COUNT, or a set with the names of the keys; UNLINK or FLUSHDB ASYNC to delete — "
                   "references/faults/cache.md (Command that stops everybody)",
    "redis-ttl": "spring.cache.redis.time-to-live or entryTtl for the cache, a Duration in set(key, value, duration) — "
                 "references/faults/cache.md (Data that never expires)",
    "redis-lock": "setIfAbsent(key, value, duration), one command — references/faults/cache.md (Lock without expiration)",
    "es-wildcard": "An edge n-gram or a wildcard field for the search in the middle of the text, or match on the analyzed field — "
                   "references/faults/elasticsearch.md (Leading wildcard)",
    "es-text": "A keyword subfield (@MultiField) for the exact filter and the sort; match for the search in the text — "
               "references/faults/elasticsearch.md (Exact filter on a text field)",
    "es-refresh": "RefreshPolicy.NONE by default, and WAIT_UNTIL only where the caller has to read its own write — "
                  "references/faults/elasticsearch.md (Refresh on every write)",
    "es-bulk": "Read errors() and each item: retry the 429 ones, record the refused ones — "
               "references/faults/elasticsearch.md (Bulk with partial failure)",
    "saga": "Saga: persisted state per step, idempotent compensation and resumption — templates/patterns/saga/; "
            "references/faults/consistency.md (Failure in the middle of a flow; per-step decision); "
            "references/java-spring.md §5.1",
    "remote-tx": "Take the remote call out of the transaction (outbox or saga step) — references/faults/consistency.md "
                 "(Remote call inside the transaction); references/java-spring.md §5.1",
    "batch": "Progress per item + idempotent key per item — references/faults/consistency.md (Partial batch)",
    "swallow": "Propagate the error or write a pending/failed state — references/faults/consistency.md "
               "(Error swallowed in the middle of the flow)",
    "multi-store": "Inbox + progress per step with an idempotent key, reordering, outbox or saga; @Transactional covers a "
                   "single database — references/faults/consistency.md (Failure in the middle of a flow)",
    "ignored": "Check the result, or throw instead of returning false/null — references/faults/consistency.md "
               "(Error swallowed in the middle of the flow)",
    "background": "Wait for the result and handle the error, or record the step before it runs (outbox) — "
                  "references/faults/consistency.md (Error swallowed in the middle of the flow)",
    "job": "Claim rows in the database (for update skip locked + lease + key per item), ShedLock or a lease with a token — "
           "references/faults/coordination.md; templates/patterns/scheduled-job/",
    "acks": "acks=all + enable.idempotence=true in the producer — references/java-spring.md §4",
}

IDEMPOTENCY = re.compile(r"idempot|idempotency[-_ ]?key", re.I)
# A value that is new at every call: inside a retried method, a new one at every attempt. nameUUIDFromBytes is stable.
PER_ATTEMPT = re.compile(
    r"\brandomUUID\s*\(|\bcurrentTimeMillis\s*\(|\bnanoTime\s*\(|\b(?:Instant|LocalDateTime|OffsetDateTime|"
    r"ZonedDateTime)\s*\.\s*now\s*\(|\bThreadLocalRandom\b|\bnew\s+(?:Secure)?Random\b|\bMath\s*\.\s*random\s*\(")
# ...unless it is only the first value of a key that is kept: computeIfAbsent, orElseGet, `x != null ? x : new`.
KEPT = re.compile(r"\bcomputeIfAbsent\b|\bputIfAbsent\b|\borElse\w*\b|\?\s*:|!=\s*null\s*\?|==\s*null\b")
ASSIGNMENT = re.compile(r"\b(\w+)\s*(?::\s*[\w.<>?]+\s*)?=(?!=)\s*([^;{}]*)")
# Where the idempotency key gets its value: header("Idempotency-Key", X), setIdempotencyKey(X), idempotencyKey = X.
KEY_HEADER = re.compile(r"\b(?:set|add|header|put)\w*\s*(\()\s*(?:\"[^\"\n]*idempot[^\"\n]*\"|[\w.]*idempot\w*)\s*,", re.I)
KEY_CALL = re.compile(r"\b\w*idempot\w*\s*(\()", re.I)
KEY_ASSIGN = re.compile(r"\b\w*idempot\w*\s*(?::\s*[\w.<>?]+\s*)?=(?!=)\s*([^;{}]*)", re.I)
COMMENT_OR_STRING = re.compile(r"(\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')|//[^\n]*|/\*.*?\*/", re.S)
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
    r"^(?:(?:is|has|check|list)(?!(?-i:[a-z]))|"             # isPaid() reads; issue() and checkout() do not
    r"get|find|search|fetch|read|load|query|exists|count|quot|consult|busc|obt|obter|cota|"
    r"calcul|verific|valid|lista|pesquis|simul)", re.I)
# Flow with durable state: persisted saga or workflow engine. "compensate()" alone is not enough (lost in a crash).
DURABLE_FLOW = re.compile(
    r"\bsaga\w*(?:Repository|Repo|Store|Orchestrator|Manager|Definition)\b|\bio\.temporal\b|\bcamunda\b|"
    r"\borg\.axonframework\b|\bSagaLifecycle\b", re.I)
# What keeps two instances of a scheduled job from doing the same work (@SchedulerLock is checked on the job itself).
JOB_COORDINATION = re.compile(
    r"skip[\s_]+locked|@SchedulerLock\b|\bexecuteWithLock\s*\(|\bpg_(?:try_)?advisory_\w*lock|\w*LockRegistry\b|"
    r"\bRLock\b|\bgetLock\s*\(|\bInterProcessMutex\b|\bsetIfAbsent\s*\(|(?:\b|_)lease_?(?:token|until)\b|"
    r"(?-i:[a-z]Lease(?:Token|Until)\b)", re.I)
INSERTS = re.compile(r"^(?:save|insert|persist|merge)", re.I)
COMPENSATION = re.compile(r"\bcompensa\w*\s*\(|\bcompensate\w*\s*\(|\bestorn\w*\s*\(|\brefund\w*\s*\(", re.I)
LOOP = re.compile(r"\bfor\s*\(|\.\s*forEach\s*(?:\(|\{)")
# Where a step writes: type of the field → store. Types that are not here and end in Client/Gateway count as HTTP.
STORE_TYPES = [(re.compile(rx), kind) for rx, kind in (
    (r"^(?:NamedParameter)?Jdbc(?:Template|Operations|Client|AggregateTemplate)$|^EntityManager$|^DSLContext$|^R2dbcEntityTemplate$",
     "database"),
    (r"^(?:Reactive)?Mongo(?:Template|Operations)$", "mongo"),
    (r"^(?:String|Reactive\w*)?RedisTemplate$|^RedisOperations$|^Redisson\w*Client$", "redis"),
    (r"^(?:Reactive)?Elasticsearch\w*(?:Template|Operations|Client)$|^RestHighLevelClient$|^OpenSearchClient$", "elasticsearch"),
    (r"^(?:S3\w*Client|AmazonS3|S3Template|S3Operations|MinioClient)$", "s3"),
    (r"^(?:Cassandra\w*(?:Template|Operations)|CqlSession|CqlTemplate)$", "cassandra"),
    (r"^DynamoDb\w*(?:Client|Template|Table)$|^AmazonDynamoDB$", "dynamodb"),
    (r"^(?:Java)?MailSender$", "mail"),
    (r"^(?:Reactive)?Kafka(?:Template|Operations|Producer)\w*$|^StreamBridge$|^RabbitTemplate$|^AmqpTemplate$|^SqsTemplate$|"
     r"^SqsClient$|^SnsClient$|^SnsTemplate$", "messaging"))]
REPO_TYPE = re.compile(r"(?:Repository|Repo|Dao|DAO)$")
STORE_WRITE = re.compile(
    r"^(?:save|insert|update|upsert|delete|remove|persist|merge|batchUpdate|index|bulk|put|upload|copy|send|convertAndSend|"
    r"publish|write|store|set|add|increment|decrement|expire|execute)", re.I)
# fluent APIs: the verb that writes comes later in the same statement (jdbc.sql(..).update(), redis.opsForValue().set(..))
CHAIN_WRITE = re.compile(
    r"\.\s*(?:update|execute|set\w*|put\w*|add|increment|decrement|leftPush\w*|rightPush\w*|remove|delete|insert|save|"
    r"apply|first|all|upsert)\s*\(")
CHAIN_START = re.compile(r"^(?:sql|opsFor\w*|boundValueOps|boundHashOps|boundListOps|boundSetOps|boundZSetOps|update|insert\w*|delete\w*|get\w+)$")
NOT_A_WRITE = re.compile(r"^(?:flush|lock|clear|refresh|detach|to[A-Z]|of$|map[A-Z]?|equals|hashCode|stream|createQuery)")
FLOW_ENTRY = re.compile(r"@(KafkaListener|KafkaHandler|RabbitListener|SqsListener|Scheduled|PostMapping|PutMapping|PatchMapping|"
                        r"DeleteMapping)\b")
EVENT_LISTENER = re.compile(r"@(?:Transactional)?EventListener\b")
COLLECTION_FIELD = r"\b(?:List|Collection|Set|Iterable|ObjectProvider|Optional)\s*<\s*(?:\?\s*extends\s+)?(\w+)(?:\s*<[^<>]*>)?\s*>\s+%s\b"
COLLECTION_FIELD_KT = r"\b%s\s*:\s*(?:List|Collection|Set|Iterable)\s*<\s*(?:out\s+)?(\w+)"
HONEST_FALLBACK = re.compile(
    r"\bthrow\b|pend|fail|falh|unavailable|indispon|degrad|estimat|estimad|outbox|enqueue|retry|reagend|"
    r"Optional\s*\.\s*empty|return\s+(?:false|null)\b", re.I)
KEYWORDS = {"if", "for", "while", "switch", "catch", "synchronized", "return", "new", "else", "try", "do",
            "throw", "super", "this", "when", "assert"}
BAD_LIVENESS = {"db", "redis", "kafka", "rabbit", "mongo", "diskspace"}


@dataclass
class FlowStep:
    """One write of a flow, in execution order."""
    label: str            # e.g. StockRepository.save
    store: str            # database, database:ledgerTm, mongo, redis, http, ...
    file: str
    line: int
    via: str = ""         # methods it went through from the entry point
    transaction: str = ""   # transactional method that covers it ("" = none)
    swallowed: bool = False   # its error dies in a catch
    loop: bool = False


@dataclass
class Flow:
    entry: str
    trigger: str
    file: str
    line: int
    steps: List[FlowStep]
    durable: bool = False     # goes through a persisted saga / workflow engine

    def units(self) -> int:
        """How many separate commits: writes to one database in one transaction are a single unit."""
        grouped, alone = set(), 0
        for st in self.steps:
            if st.store.startswith("database") and st.transaction:
                grouped.add((st.store, st.transaction))
            else:
                alone += 1
        return len(grouped) + alone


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
    profile: str = ""     # of the file name and of the section, as in on-profile: "prod", "dev | local"; "" = always


class Config:
    """Aggregated configuration of all application*.{yml,yaml,properties} (all profiles)."""

    def __init__(self) -> None:
        self.entries: Dict[str, List[ConfigEntry]] = {}
        self.files: List[str] = []

    def add(self, key: str, value: Any, file: str, line: int, profile: str = "") -> None:
        self.entries.setdefault(key, []).append(ConfigEntry(value, file, line, profile))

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


def _profile(name: str, section: Dict[str, Any]) -> str:
    """Profiles of a file and of one of its sections, `spring.profiles` of Spring Boot 2 included."""
    of_file = re.match(r"application-([\w.-]+)\.\w+$", os.path.basename(name))
    own = [value_str(v) for k, v in section.items() if re.match(r"spring\.(?:config\.activate\.onprofile|profiles)(?:\.\d+)?$", k)]
    either = [p.strip(" ()") for p in re.split(r"[|,]", ",".join(own)) if p.strip(" ()")] or [""]
    return " | ".join(" & ".join(p for p in (of_file.group(1) if of_file else "", one) if p) for one in either)


def parse_config_text(text: str, name: str, config: Config) -> Optional[str]:
    """Reads a configuration file into `config`. Returns an error message or None."""
    lines = text.splitlines()
    if name.endswith(".properties"):
        sections: List[List[Tuple[str, str, int]]] = [[]]
        for i, raw in enumerate(lines, 1):
            s = raw.strip()
            if s in ("#---", "!---"):
                sections.append([])
            if not s or s[0] in "#!":
                continue
            m = re.match(r"^([^=:\s]+)\s*[=:]\s*(.*)$", s)
            if m:
                key = ".".join(norm_key(p) for p in m.group(1).split("."))
                sections[-1].append((key, m.group(2).strip(), i))
        for section in sections:
            profile = _profile(name, {key: value for key, value, _ in section})
            for key, value, i in section:
                config.add(key, value, name, i, profile)
        return None
    try:
        docs = res_yaml.load_all(text)
    except Exception as exc:  # noqa: BLE001 - any parser error becomes a warning
        return f"unreadable YAML in {name}: {exc}"
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        flat = flatten(doc)
        profile = _profile(name, flat)
        for key, value in flat.items():
            config.add(key, value, name, _yaml_line(lines, key), profile)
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


def without_comments(text: str) -> str:
    """Comments turned into spaces, strings and positions kept."""
    return COMMENT_OR_STRING.sub(lambda m: m.group(1) or re.sub(r"[^\n]", " ", m.group(0)), text)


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
            prev = masked[max(0, m.start(1) - 500):m.start(1)].rstrip()      # only its last word matters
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
    var_types: Dict[str, Optional[str]] = field(default_factory=dict, repr=False, compare=False)   # answers of _var_type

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
        self.sql_files: List[Tuple[str, str]] = []
        self.changelog_tables: Set[str] = set()     # tables a Liquibase changelog in XML/YAML/JSON changes
        self.build_files: List[Tuple[str, str]] = []
        self.js_files: List[SourceFile] = []        # the ones that create or drop an index
        self.clean: Dict[str, str] = {}             # file → text without comments, strings and positions kept
        self.stores = Stores([], "")
        self.repo_stores: Dict[str, str] = {}       # repo_key → store ("" when not recognized)
        self.repo_entities: Dict[str, Tuple[str, str]] = {}   # repo_key → (file of the entity, "" when not found; its name)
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
            elif BUILD_FILE.match(fn):
                self.build_files.append((rel, _read(path)))
            elif fn.endswith(".sql"):
                self.sql_files.append((rel, _read(path)))
            elif fn.endswith(".js"):
                text = _read(path)
                if re.search(r"\b(?:create|ensure|drop)Index", text):
                    self.js_files.append(SourceFile(path, rel, text, False, mask_source(text)))
            elif fn.endswith((".xml", ".yml", ".yaml", ".json")):
                text = _read(path)
                if "databaseChangeLog" in text:
                    self.changelog_tables.update(
                        n.lower() for n in re.findall(r"\b(?:baseT|t)ableName\"?\s*[:=]\s*[\"']?(\w+)", text))

    def add(self, rule: str, severity: str, file: str, line: int, message: str, fix: str,
            confidence: str = MEDIUM) -> None:
        self.findings.append(Finding(rule, severity, file, line, message, FIX[fix], confidence))

    def scan(self) -> List[Finding]:
        self.load()
        self.clean = {src.rel: without_comments(src.text) for src in self.sources + self.js_files}
        self.entities: Dict[str, EntityInfo] = {}
        self.repos: Dict[str, str] = {}
        self.locked: set = set()
        for src in self.sources:
            for e in find_entities(src):
                self.entities[e.name] = e
            repos = find_repositories(src)
            self.repos.update(repos)
            for name in repos:
                self.repo_stores[repo_key(src, name)] = repository_store(src, name, self.sources)
                self.repo_entities[repo_key(src, name)] = repository_entity(src, name, self.sources)
            self.locked.update(locked_finders(src))
        self.stores = recognize(self.config, self.build_files, self.sources)
        relational = [n for n in self.stores.names if n in RELATIONAL]
        if len(relational) > 1 and not self.stores.dialect:
            self.warnings.append(f"more than one relational database ({', '.join(relational)}): the scan does not know which table "
                                 "belongs to which; if they are separate services, scan each folder on its own")
        for rule in (self.r_http, self.r_feign, self.r_retry, self.r_cb, self.r_dual_write, self.r_partial_flow, self.r_multi_store_flow, self.r_jobs,
                     self.r_listeners,
                     self.r_post, self.r_check_then_act, self.r_rmw, self.r_lifecycle, self.r_db, self.r_indexes, self.r_stores, self.r_cache,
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
    def _key_changes_per_attempt(self, src: "SourceFile", meth: Method) -> bool:
        """The idempotency key gets a new value inside the retried method, or in a method of the same file it calls."""
        def calls(text: str) -> List[Method]:
            return [m for m in src.methods if m is not meth
                    and re.search(r"(?:(?<![\w.])|\bthis\.)%s\s*\(" % re.escape(m.name), text)]

        def new_each_time(value: str, names: Set[str]) -> bool:
            if KEPT.search(value):
                return False
            if PER_ATTEMPT.search(value) or any(re.search(r"(?<![\w.])%s\b(?!\s*\()" % re.escape(n), value) for n in names):
                return True
            return any(PER_ATTEMPT.search(m.masked_body) and not KEPT.search(m.masked_body) for m in calls(value))

        pending, seen = [meth], set()
        while pending:
            current = pending.pop()
            if current.body_line in seen:
                continue
            seen.add(current.body_line)
            code, masked = without_comments(current.body), current.masked_body
            pending += calls(masked)
            names = {m.group(1) for m in ASSIGNMENT.finditer(masked)
                     if PER_ATTEMPT.search(m.group(2)) and not KEPT.search(m.group(2))}
            values = [masked[m.start(1):m.end(1)] for m in KEY_ASSIGN.finditer(code)
                      if masked[m.start()] == code[m.start()]]   # not the text of a log message
            for rx in (KEY_HEADER, KEY_CALL):
                for m in rx.finditer(code):
                    end = match_brace(masked, m.start(1), "(", ")")
                    values.append(masked[m.end():end])
            if any(new_each_time(v, names) for v in values):
                return True
        return False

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
                if w and not IDEMPOTENCY.search(without_comments(src.text)):
                    self.add("RES-RETRY-01", HIGH, src.rel, meth.line,
                             f"{meth.name}(): retry on a remote write without an idempotency key — each attempt may "
                             "repeat the effect (duplicate charge/order)", "retry-idem", HIGH)
                elif w and self._key_changes_per_attempt(src, meth):
                    self.add("RES-RETRY-01", HIGH, src.rel, meth.line,
                             f"{meth.name}(): retry on a remote write with an idempotency key that is new at each attempt "
                             "— the destination sees different requests and repeats the effect", "retry-idem", HIGH)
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
                retry = meth.annotation("Retry")
                if cb and "fallbackMethod" not in cb and "fallbackMethod" not in (retry or ""):
                    where = ("; declare it on the @Retry, because on the @CircuitBreaker it would answer before the "
                             "retry sees the failure" if retry else "")
                    self.add("RES-CB-01", LOW, src.rel, meth.line,
                             f"{meth.name}(): @CircuitBreaker without fallbackMethod — decide explicitly what "
                             f"happens with the circuit open (CallNotPermittedException){where}", "fallback", HIGH)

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
        if var not in src.var_types:                  # each answer reads the whole file: once per name, not per call
            m = re.search(r"\b([A-Z]\w*)(?:\s*<[^;=(){}]*>)?\s+" + re.escape(var) + r"\s*[;=,)]", src.masked) or \
                re.search(r"\b" + re.escape(var) + r"\s*:\s*([A-Z]\w*)", src.masked)
            src.var_types[var] = m.group(1) if m else None
        return src.var_types[var]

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
                self._loop(src, meth, sites, conf)

    def _loop(self, src: SourceFile, meth: Method, sites: Dict[int, Tuple[str, bool]], conf: str) -> None:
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
    @staticmethod
    def _swallowing(meth: Method, methods: List[Method] = []) -> List[Tuple[int, int, int]]:
        """(start, end, catch position) of each try whose catch hides the error."""
        out, body = [], meth.masked_body
        for m in re.finditer(r"\btry\b[^{]*\{", body):
            end = match_brace(body, m.end() - 1)
            pos = end + 1
            while True:
                c = re.match(r"\s*catch\s*\([^)]*\)\s*\{", body[pos:])
                if not c:
                    break
                cend = match_brace(body, pos + c.end() - 1)
                if not HANDLED_CATCH.search(ep.handling(meth.body[pos + c.end():cend], methods)) and not DUPLICATE_CATCH.search(c.group(0)):
                    out.append((m.end(), end, pos + len(c.group(0)) - len(c.group(0).lstrip())))
                    break
                pos = cend + 1
        return out

    # ---- flow step by step (every write, whatever the store)
    def _store_of(self, src: SourceFile, typ: Optional[str], var: str, name: str, statement: str) -> Optional[str]:
        """Store written by `var.name(...)`, or None if it is not a write to a known store."""
        kind = next((k for rx, k in STORE_TYPES if typ and rx.match(typ)), None)
        if kind:
            if READ_VERB.match(name) and not CHAIN_START.match(name) or NOT_A_WRITE.match(name):
                return None
            writes = STORE_WRITE.match(name) or (CHAIN_START.match(name) and CHAIN_WRITE.search(statement))
            if not writes:
                return None
            return f"database:{var}" if kind == "database" and self.multi_db else kind
        if typ and (typ in self.repos or typ in self.repo_interfaces or REPO_TYPE.search(typ)):
            if READ_VERB.match(name) or NOT_A_WRITE.match(name):
                return None
            return self.repo_store.get(typ, "database")
        return None

    def _index_stores(self) -> None:
        """Which store each repository belongs to; with more than one database, by the @Enable…Repositories package."""
        by_package: List[Tuple[str, str]] = []
        beans = 0
        for src in self.sources:
            beans += len(re.findall(r"@Bean\b[^;{}]*?\b(?:Hikari)?DataSource\s+\w+\s*\(", src.masked))
            for m in re.finditer(r"@Enable(?:Jpa|Jdbc|R2dbc)Repositories\s*\(", src.masked):
                args = src.text[m.end() - 1:match_brace(src.masked, m.end() - 1, "(", ")") + 1]
                ref = re.search(r"(?:transactionManagerRef|entityManagerFactoryRef|jdbcOperationsRef|entityOperationsRef)"
                                r"\s*=\s*\"([^\"]+)\"", args)
                own = re.search(r"\bpackage\s+([\w.]+)", src.masked)
                packages = re.findall(r"\"([a-z][\w.]*\.[\w.]*)\"", args) or ([own.group(1)] if own else [])
                by_package += [(pkg, ref.group(1) if ref else "") for pkg in packages]
        self.multi_db = beans > 1 or len({ref for _, ref in by_package}) > 1
        self.repo_store: Dict[str, str] = {}
        self.repo_interfaces: Set[str] = set()
        for src in self.sources:
            package = re.search(r"\bpackage\s+([\w.]+)", src.masked)
            pkg = package.group(1) if package else ""
            handle = re.search(r"\b(?:(?:NamedParameter)?Jdbc(?:Template|Operations|Client)|EntityManager|DSLContext)\s+(\w+)\s*[;=]",
                               src.masked)
            if self.multi_db and handle:              # repository written by hand: the field says which database
                for m in re.finditer(r"\bclass\s+(\w+)", src.masked):
                    self.repo_store[m.group(1)] = f"database:{handle.group(1)}"
            for m in re.finditer(r"\binterface\s+(\w+)([^{;]*)", src.masked):
                parents = m.group(2)
                head = src.masked[header_start(src.masked, m.start(), 0):m.start()]
                if re.search(r"@Mapper\b", head) and "ibatis" in src.masked:       # MyBatis; MapStruct uses the same name
                    self.repo_store[m.group(1)] = "database"
                    self.repo_interfaces.add(m.group(1))
                kind = next((k for token, k in (("Mongo", "mongo"), ("Elasticsearch", "elasticsearch"), ("Redis", "redis"),
                                                ("Cassandra", "cassandra"), ("Dynamo", "dynamodb")) if token in parents), None)
                if kind:
                    self.repo_store[m.group(1)] = kind
                elif self.multi_db:
                    match = max(((p, ref) for p, ref in by_package if pkg == p or pkg.startswith(p + ".")),
                                key=lambda x: len(x[0]), default=None)
                    if match and match[1]:
                        self.repo_store[m.group(1)] = f"database:{match[1]}"

    def _fan_out(self, src: SourceFile, meth: Method) -> List[Tuple[int, str, List[Tuple[SourceFile, Method]], bool]]:
        """Calls that _callees does not see: Spring events, lists of handlers and method references.

        Returns (position, name, targets, all of them run?).
        """
        out, body = [], meth.masked_body
        for m in re.finditer(r"\.\s*publishEvent\s*\(\s*(?:new\s+(\w+)|(\w+)\s*(\(?))", body):
            typ = m.group(1) or (m.group(2) if m.group(3) and m.group(2)[:1].isupper() else self._var_type(src, m.group(2)))
            if typ:
                out.append((m.start(), f"event {typ}", self.event_listeners.get(typ, []), True))
        items: Dict[str, str] = {}                              # loop variable → element type
        for m in re.finditer(r"\bfor\s*\(\s*(?:final\s+)?(?:(\w+)(?:<[^>]*>)?\s+)?(\w+)\s*(?::|in\b)\s*(?:this\s*\.\s*)?(\w+)", body):
            elem = self._element_type(src, m.group(3))
            if elem:
                items[m.group(2)] = elem
        for m in re.finditer(r"\b(\w+)\s*(?:\.\s*stream\s*\(\s*\)\s*)?\.\s*(?:forEach\w*|ifAvailable|ifPresent)\s*[({]\s*\(?\s*(\w+)\s*\)?\s*->", body):
            elem = self._element_type(src, m.group(1))
            if elem:
                items[m.group(2)] = elem
        for var, elem in items.items():
            for m in re.finditer(r"\b" + re.escape(var) + r"\s*\.\s*(\w+)\s*\(", body):
                targets = [(s, x) for s in self.types.get(elem, []) + self.impls.get(elem, []) for x in s.methods if x.name == m.group(1)]
                if targets:
                    out.append((m.start(), f"{elem}.{m.group(1)}", targets, True))
        for m in re.finditer(r"\b(\w+)\s*::\s*(\w+)", body):
            var, name = m.groups()
            typ = None if var == "this" else self._var_type(src, var)
            if var == "this":
                targets = [(src, x) for x in src.methods if x.name == name and x is not meth]
            elif typ:
                targets = [(s, x) for s in self.types.get(typ, []) + self.impls.get(typ, []) for x in s.methods if x.name == name]
            else:
                continue
            if targets:
                out.append((m.start(), f"{typ or 'this'}.{name}", targets, False))
        return out

    @staticmethod
    def _element_type(src: SourceFile, var: str) -> Optional[str]:
        m = re.search(COLLECTION_FIELD % re.escape(var), src.masked) or re.search(COLLECTION_FIELD_KT % re.escape(var), src.masked)
        return m.group(1) if m else None

    def _steps(self, src: SourceFile, meth: Method, via: Tuple[str, ...] = (), tx: str = "",
               seen: Tuple[int, ...] = (), top: Optional[Dict[int, List[FlowStep]]] = None) -> List[FlowStep]:
        """Every write reached from the method, in order. `top` receives the steps by position in this body."""
        if len(seen) > 6 or id(meth) in seen:
            return []
        body, seen = meth.masked_body, seen + (id(meth),)
        if self._transactional(src, meth) and (not tx or "REQUIRES_NEW" in (meth.annotation("Transactional") or "")):
            tx = f"{src.rel}:{meth.line}"
        path = " → ".join(via)
        found: Dict[int, List[FlowStep]] = {}

        def leaf(pos: int, label: str, store: str) -> None:
            found[pos] = [FlowStep(label, store, src.rel, meth.line_of(pos), path, tx)]

        def nested(pos: int, name: str, targets: List[Tuple[SourceFile, Method]], every: bool) -> None:
            runs = [self._steps(s, t, via + (name,), tx, seen) for s, t in targets]
            steps = [st for run in runs for st in run] if every else max(runs, key=len, default=[])
            if steps and pos not in found:
                found[pos] = steps

        for m in REMOTE_WRITE_ANY.finditer(body):
            leaf(m.start(), re.sub(r"\s+", "", m.group(0)).strip(".(") or "http", "http")
        for m in MSG_SEND.finditer(body):
            leaf(m.start(), re.sub(r"\s+", "", m.group(0)).strip("("), "messaging")
        for pos, typ, name, targets in self._callees(src, meth):
            if pos in found:
                continue
            label = f"{typ}.{name}" if typ else name
            end = body.find(";", pos)
            var = re.match(r"\w+", body[pos:]).group(0)
            if var == "this":
                var = re.match(r"this\s*\.\s*(\w+)", body[pos:]).group(1)
            store = self._store_of(src, typ, var, name, body[pos + len(var):end if end >= 0 else len(body)])
            if store:
                leaf(pos, label, store)
            elif typ in self.client_ops:
                if self.client_ops[typ].get(name):
                    leaf(pos, label, "http")
            elif targets:
                nested(pos, label, targets, False)
            elif typ and REMOTE_NAME.search(typ) and not HTTP_LIB_TYPE.match(typ) and not READ_VERB.match(name) \
                    and not any(rx.match(typ) for rx, _ in STORE_TYPES):
                leaf(pos, label, "http")
        for pos, name, targets, every in self._fan_out(src, meth):
            nested(pos, name, targets, every)
        hidden = self._swallowing(meth, src.methods)
        loops = [(m.start(), match_brace(body, m.end() - 1, body[m.end() - 1], ")" if body[m.end() - 1] == "(" else "}"))
                 for m in re.finditer(r"\.\s*forEach\s*[({]", body)]
        for m in re.finditer(r"\b(?:for|while)\s*\(", body):
            close = match_brace(body, m.end() - 1, "(", ")")
            block = re.match(r"\s*\{", body[close + 1:])
            stop = match_brace(body, close + block.end()) if block else body.find(";", close)
            loops.append((m.start(), stop if stop >= 0 else len(body)))
        fan = {pos for pos, _, _, every in self._fan_out(src, meth) if every}
        out: List[FlowStep] = []
        for pos in self._drop_exclusive(body, found):
            for st in found[pos]:
                out.append(replace(st, swallowed=st.swallowed or any(a <= pos <= b for a, b, _ in hidden),
                                   loop=st.loop or (pos not in fan and any(a <= pos <= b for a, b in loops))))
        if top is not None:
            top.update(found)
        return out

    def _index_events(self) -> None:
        self.event_listeners: Dict[str, List[Tuple[SourceFile, Method]]] = {}
        for src in self.sources:
            for meth in src.methods:
                if not EVENT_LISTENER.search(meth.header):
                    continue
                sig = re.search(r"\b" + re.escape(meth.name) + r"\s*\((.*)\)", meth.header, re.S)
                args = sig.group(1) if sig else ""
                types = set(re.findall(r"(\w+)\s*(?:\.\s*class|::\s*class)", meth.header)) | \
                    set(re.findall(r"\b([A-Z]\w*)(?:<[^>]*>)?\s+\w+\s*$", args.strip())) | \
                    set(re.findall(r"\w+\s*:\s*([A-Z]\w*)", args))
                for typ in types:
                    self.event_listeners.setdefault(typ, []).append((src, meth))

    def flows(self) -> List[Flow]:
        """Entry points (listener, write endpoint, scheduled job) with two or more writes."""
        self._index_types()
        self._index_stores()
        self._index_events()
        out = []
        for src in self.sources:
            for meth in src.methods:
                entry = FLOW_ENTRY.search(meth.header)
                rm = meth.annotation("RequestMapping") or ""
                if not entry and not re.search(r"RequestMethod\s*\.\s*(?:POST|PUT|PATCH|DELETE)", rm):
                    continue
                steps = self._steps(src, meth)
                if len(steps) < 2:
                    continue
                durable_files = {st.file for st in steps} | {src.rel}
                durable = any(DURABLE_FLOW.search(s.masked) for s in self.sources if s.rel in durable_files)
                cls = re.search(r"\bclass\s+(\w+)", src.masked)
                out.append(Flow(f"{cls.group(1) + '.' if cls else ''}{meth.name}", entry.group(1) if entry else "RequestMapping",
                                src.rel, meth.line, steps, durable))
        return out

    def r_multi_store_flow(self) -> None:
        reported = set()
        for flow in self.flows():
            if flow.durable:
                continue
            local = [st for st in flow.steps if st.store not in ("http", "messaging")]
            stores = list(dict.fromkeys(st.store for st in flow.steps))
            if not local or flow.units() < 2:
                continue
            if len({st.store for st in local}) < 2 and flow.units() < 3 and len(stores) > 1:
                # one local write + one external effect: http is up to the reader; database + message is a dual write,
                # which RES-CONS-01 only sees when both are in the same method
                if "messaging" not in stores or len({(st.file, st.via) for st in flow.steps}) == 1:
                    continue
            key = tuple((st.file, st.line) for st in flow.steps)
            if key in reported:
                continue
            reported.add(key)
            listener = flow.trigger in ("KafkaListener", "KafkaHandler", "RabbitListener", "SqsListener")
            names = ", ".join(f"{st.label} [{st.store}]" for st in flow.steps[:6]) + (", …" if len(flow.steps) > 6 else "")
            extra = "; @Transactional covers only one database" if any(st.transaction for st in flow.steps) and len(stores) > 1 else ""
            if listener:
                extra += "; redelivery repeats the steps already applied"
            self.add("RES-CONS-06", HIGH if listener or flow.units() >= 3 else MEDIUM, flow.file, flow.line,
                     f"{flow.entry}(): {len(flow.steps)} writes in {flow.units()} separate commits ({names}) — a failure or crash "
                     f"midway leaves the previous ones applied{extra}. Test a failure in each step (--flows)", "multi-store", MEDIUM)
        self._swallowed_steps()
        self._ignored_results()

    @staticmethod
    def _constants(src: SourceFile, code: str) -> str:
        """Values of the CONSTANTS of the file that the code mentions: that is where the SQL often is."""
        out = []
        for name in sorted(set(re.findall(r"\b[A-Z][A-Z0-9_]+\b", code))):
            m = re.search(r"\b" + name + r"\b(?:\s*:\s*\w+)?\s*=(?!=)", src.masked)
            if m:
                stop = re.compile(r"\n\s*(?:@|\}|(?:\w+\s+)*(?:val|var|fun|class|init)\b)" if src.kotlin else ";").search(src.masked, m.end())
                out.append(without_comments(src.text)[m.end():stop.start() if stop else len(src.text)])
        return "\n".join(out)

    def _reached_text(self, src: SourceFile, meth: Method, seen: Tuple[int, ...] = ()) -> str:
        """Code and annotations of the method and of what it calls in the project, reads and repository queries included."""
        if len(seen) > 6 or id(meth) in seen:
            return ""
        body = without_comments(meth.body)
        parts = [without_comments(meth.header), body, self._constants(src, body)]
        for _, typ, name, targets in self._callees(src, meth):
            parts.append(typ or "")
            parts += [self._reached_text(s, t, seen + (id(meth),)) for s, t in targets]
            for s in self.types.get(typ or "", []) if not targets else []:      # interface: the query is in the annotation
                for m in re.finditer(r"\b" + re.escape(name) + r"\s*\(", s.masked):
                    declaration = without_comments(s.text)[header_start(s.masked, m.start(), 0):m.end()]
                    parts += [declaration, self._constants(s, declaration)]
        return "\n".join(parts)

    def r_jobs(self) -> None:
        """A scheduled job runs on every instance: with an effect and no coordination, each one repeats it."""
        self._index_types()
        self._index_stores()
        self._index_events()
        by_file = {src.rel: src for src in self.sources}

        def inserts(st: FlowStep) -> bool:
            if not st.store.startswith("database"):
                return False
            source, name = by_file[st.file], st.label.split(".")[-1]
            line = sum(len(x) for x in source.text.splitlines(True)[:st.line - 1])
            call = re.compile(r"\b" + re.escape(name) + r"\s*\(").search(source.masked, line)
            args = without_comments(source.text)[call.end():match_brace(source.masked, call.end() - 1, "(", ")")] if call else ""
            sql = re.search(r"\"\s*(insert|update|delete|merge)\b", args + self._constants(source, args), re.I)
            return sql.group(1).lower() in ("insert", "merge") if sql else bool(INSERTS.match(name))

        for src in self.sources:
            for meth in src.methods:
                if not re.search(r"@Scheduled\b", without_comments(meth.header)):
                    continue
                steps = self._steps(src, meth)
                remote = [st for st in steps if st.store in ("http", "messaging", "mail")]
                first = next(iter(remote or [st for st in steps if inserts(st)]), None)
                if not first or JOB_COORDINATION.search(self._reached_text(src, meth)):
                    continue
                self.add("RES-JOB-01", MEDIUM if remote else LOW, src.rel, meth.line,
                         f"{meth.name}(): scheduled job with an effect and nothing that coordinates instances — if more than "
                         f"one instance runs, each one repeats it ({first.label} [{first.store}])", "job", MEDIUM)

    def _ignored_results(self) -> None:
        """The method turns the failure of a write into false/null and the caller does not look at it."""
        quiet: Dict[int, str] = {}
        for src in self.sources:
            for meth in src.methods:
                spans = [(a, b) for a, b, verdict, _, _ in ep.catch_spans(meth, src.methods) if verdict == "default"]
                if spans:
                    top: Dict[int, List[FlowStep]] = {}
                    self._steps(src, meth, top=top)
                    inside = [st for p in sorted(top) if any(a <= p <= b for a, b in spans) for st in top[p]]
                    if inside:
                        quiet[id(meth)] = LOW if self._accessory(inside) else HIGH
        for src in self.sources:
            for meth in src.methods:
                for pos, typ, name, targets in self._callees(src, meth):
                    levels = [quiet[id(t)] for _, t in targets if id(t) in quiet]
                    if levels and ep.discarded(meth.masked_body, pos, src.kotlin):
                        label = f"{typ}.{name}" if typ else name
                        self.add("RES-CONS-07", max(levels, key=SEVERITY_RANK.get), src.rel, meth.line_of(pos),
                                 f"{meth.name}(): {label} answers false/null/empty when it fails and nobody checks it — the flow goes "
                                 "on as if the step had succeeded", "ignored", MEDIUM)

    @staticmethod
    def _accessory(steps: List[FlowStep]) -> bool:
        return all(st.store in ("redis", "mail") for st in steps)

    def _swallowed_steps(self) -> None:
        for src in self.sources:
            if DURABLE_FLOW.search(src.masked) or DURABLE_FLOW.search(src.text[:src.text.find("{")]):
                continue
            for meth in src.methods:
                hidden = self._swallowing(meth, src.methods)
                fallback = re.search(r"fallbackMethod\s*=\s*\"(\w+)\"", meth.header)
                detached = ep.is_async(src, meth)
                threads = ep.background_spans(meth.masked_body)
                chained = re.search(r"\bonError\w+|\bwhenComplete|\bexceptionally|\bonStatus\b|\bsubscribe\b", meth.masked_body)
                if not (hidden or fallback or detached or threads or chained):
                    continue
                top: Dict[int, List[FlowStep]] = {}
                self._steps(src, meth, top=top)
                lost: List[Tuple[int, FlowStep]] = []
                for p in sorted(top):
                    end = ep.local_end(meth, p, src.methods)
                    reactive = ep.reactive_end(meth.masked_body, meth.body, p, src.methods)
                    if reactive == "swallowed":
                        self.add("RES-CONS-05", LOW if self._accessory(top[p]) else HIGH, src.rel, meth.line_of(p),
                                 f"{meth.name}(): error from {top[p][0].label} swallowed in the call chain (onError…/onStatus) — the "
                                 "flow goes on as if the step had succeeded; acceptable only for an accessory step", "swallow", MEDIUM)
                    elif "background" in (end, reactive) or (end is None and detached):
                        lost += [(p, st) for st in top[p]]
                if lost:
                    self.add("RES-CONS-08", LOW if self._accessory([st for _, st in lost]) else HIGH, src.rel, meth.line_of(lost[0][0]),
                             f"{meth.name}(): {', '.join(dict.fromkeys(st.label for _, st in lost))} runs in the background and its "
                             "error reaches nobody, at most the log — the caller answers, or the message is committed, before the step is done",
                             "background", MEDIUM)
                for a, b, catch in hidden:
                    inside = [st for p in sorted(top) if a <= p <= b for st in top[p]]
                    if inside:
                        self.add("RES-CONS-05", LOW if self._accessory(inside) else HIGH, src.rel, meth.line_of(catch),
                                 f"{meth.name}(): error from {inside[0].label} swallowed in the catch — the flow goes on as if the "
                                 "step had succeeded; acceptable only for an accessory step, never for payment or stock",
                                 "swallow", MEDIUM)
                if fallback and top:
                    target = next((x for x in src.methods if x.name == fallback.group(1)), None)
                    if target and not HONEST_FALLBACK.search(target.body):
                        self.add("RES-CONS-05", HIGH, src.rel, target.line,
                                 f"{target.name}(): fallback of a write ({next(iter(top.values()))[0].label}) with no error, pending "
                                 "or failed state — whoever calls it takes the step as done", "swallow", LOW)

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

    def _read_timeout(self, url: str) -> bool:
        """A timeout of the MySQL or Oracle driver; 0 is none. In Postgres, socketTimeout is not looked at."""
        def on(value: Any) -> bool:
            text = resolved(value)
            return text is None or bool(re.search(r"[1-9]", text))      # None: `${X}`, set somewhere else
        properties = r"\.datasourceproperties[.\[]"
        store = URL.search(url)
        in_url = re.search(r"[?&]sockettimeout=(\$\{[^}]*\}|[^&}]*)", url) if store and store.group(1) in ("mysql", "mariadb") else None
        return bool(in_url and on(in_url.group(1))) or any(
            on(entries[0].value) for key, entries in self.config.entries.items()
            if re.search(properties + r"oracle\.jdbc\.readtimeout$", key)
            or self.stores.dialect == "mysql" and re.search(properties + r"sockettimeout$", key))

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
                    or self.config.has("spring.transaction.defaulttimeout") or self._read_timeout(url)
                    or any(re.search(r"@Transactional\s*\([^)]*timeout", s.masked) for s in self.sources))
        if not has_stmt:
            dialect = self.stores.dialect
            other = {"mysql": " — statement_timeout belongs to Postgres; in MySQL, socketTimeout",
                     "oracle": " — statement_timeout belongs to Postgres; in Oracle, oracle.jdbc.ReadTimeout"}.get(dialect, "")
            self.add("RES-DB-02", LOW, entry.file, entry.line,
                     "no statement timeout (statement_timeout in the URL, query.timeout or "
                     "spring.transaction.default-timeout): a stuck query holds the pool's connection" + other,
                     f"statement-{dialect}" if other else "statement",
                     MEDIUM)

    def r_indexes(self) -> None:
        """A filter with no index reads the whole table: fast in tests, slow once the table grows."""
        ddl = value_str(getattr(self.config.get("spring.jpa.hibernate.ddlauto"), "value", "")).lower()
        found, unread = missing_indexes.find_missing(
            self.sources, self.clean,
            {key: entity for key, entity in self.repo_entities.items() if self.repo_stores[key] == "relational"}, self.sql_files,
            self.changelog_tables, ddl in ("create", "create-drop", "update"),
            self.stores.dialect)
        dialect = self.stores.dialect
        fix = f"index-{dialect}" if dialect else "index"
        for m in found:
            target = f"{m.table} ({', '.join(m.columns)})"
            if m.foreign_key:
                effect = ("deleting the parent row or changing its key locks the child table against writes and reads all of it"
                          if dialect == "oracle" else
                          "deleting the parent row or joining by it reads the whole table, with the parent locked meanwhile")
                effect += "" if dialect else " (MySQL creates this index by itself)"
                self.add("RES-DB-03", MEDIUM if dialect == "oracle" else LOW, m.file, m.line,
                         f"foreign key without an index: {target} — {effect}", fix, MEDIUM if dialect else LOW)
                continue
            locks = m.write and dialect == "mysql"
            notes = "; the update/delete locks every row it reads until the transaction ends (InnoDB, default isolation)" if locks else ""
            unsure = m.by_foreign_key and not dialect and "mysql" in self.stores.names
            notes += "; if the table is in MySQL, InnoDB already created the index of the foreign key" if unsure else ""
            notes += "; an index helps only if the value searched is rare" if m.few_values else ""
            notes += "; @Index/unique is on the entity, but the migrations do not create it" if m.annotated else ""
            notes += f"; {m.others} more with the same filter" if m.others else ""
            self.add("RES-DB-03", LOW if m.few_values and not locks or unsure else MEDIUM, m.file, m.line,
                     f"query filters by {target} and no index starts with it — it reads the whole table, and as the table grows it holds "
                     f"the pool's connections{notes}", fix, LOW if unsure else MEDIUM)
        if unread:
            self.warnings.append(f"indexes not verified: no readable DDL in the repository for {', '.join(unread)}")

    def r_stores(self) -> None:
        """The rules of each NoSQL store, in a module of its own."""
        for module in (rules_mongo, rules_redis, rules_elastic):
            hits, warnings = module.find(self)
            for h in hits:
                self.add(h.rule, h.severity, h.file, h.line, h.message, h.fix, h.confidence)
            self.warnings += warnings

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


def render(findings: List[Finding], fmt: str, repo: str, warnings: List[str], stores: List[str]) -> str:
    summary = summarize(findings)
    in_use = ", ".join(stores) or "none recognized"
    if fmt == "json":
        return json.dumps({"repo": repo, "summary": summary, "stores": stores, "warnings": warnings,
                           "findings": [asdict(f) for f in findings]}, ensure_ascii=False, indent=2) + "\n"
    if fmt == "markdown":
        out = [f"# Resilience risks — `{repo}`", "",
               f"**{len(findings)} finding(s):** {summary[HIGH]} high · {summary[MEDIUM]} medium · {summary[LOW]} low. "
               "Every finding is a hypothesis: confirm it in the code before fixing.", "", f"**Data stores:** {in_use}", ""]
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
    lines.append(f"stores: {in_use}")
    lines.append(f"{len(findings)} finding(s): {summary[HIGH]} high, {summary[MEDIUM]} medium, {summary[LOW]} low")
    return "\n".join(lines) + "\n"


def render_flows(flows: List[Flow], fmt: str, repo: str) -> str:
    """Inventory of the flows with two or more writes, step by step."""
    if fmt == "json":
        return json.dumps({"repo": repo, "flows": [dict(asdict(f), separate_commits=f.units()) for f in flows]},
                          ensure_ascii=False, indent=2) + "\n"
    notes = lambda st: ", ".join(n for n, on in (("error swallowed", st.swallowed), ("in a loop", st.loop)) if on)  # noqa: E731
    out: List[str] = []
    if fmt == "markdown":
        out += [f"# Flows with several writes — `{repo}`", "",
                "Every step needs a failure injected or a reason not to. The list is heuristic: confirm it in the code, "
                "especially `@Async`, reflection and calls the scanner could not resolve.", ""]
        for f in flows:
            out += [f"## `{f.entry}` ({f.trigger}) — {len(f.steps)} steps, {f.units()} separate commits", "",
                    f"`{f.file}:{f.line}`" + (" · goes through a persisted saga/workflow" if f.durable else ""), "",
                    "| # | Step | Store | Location | Transaction | Notes |", "|---|---|---|---|---|---|"]
            out += [f"| {i} | {(st.via + ' → ') if st.via else ''}{st.label} | {st.store} | `{st.file}:{st.line}` | "
                    f"{('`' + st.transaction + '`') if st.transaction else 'none'} | {notes(st)} |" for i, st in enumerate(f.steps, 1)]
            out.append("")
        return "\n".join(out + ([] if flows else ["No flow with two or more writes found.", ""]))
    for f in flows:
        out.append(f"{f.entry} ({f.trigger}) {f.file}:{f.line} — {len(f.steps)} steps, {f.units()} separate commits"
                   + (" [saga]" if f.durable else ""))
        out += [f"  {i:2}. {(st.via + ' → ') if st.via else ''}{st.label} [{st.store}] {st.file}:{st.line}"
                + (f"  ({notes(st)})" if notes(st) else "") for i, st in enumerate(f.steps, 1)]
    return "\n".join(out + [f"{len(flows)} flow(s) with two or more writes"]) + "\n"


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
    ap.add_argument("--flows", action="store_true",
                    help="lists, step by step, the listeners/endpoints/jobs with two or more writes (always exit 0)")
    ap.add_argument("--failure-points", action="store_true",
                    help="lists every external call, read or write: what was already done and who finds out if it fails (always exit 0)")
    ap.add_argument("--include-tests", action="store_true", help="includes src/test in the scan")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.repo):
        print(f"error: directory not found: {args.repo}", file=sys.stderr)
        return 2
    if args.failure_points:
        import failure_points
        scanner = Scanner(args.repo, args.include_tests)
        scanner.scan()
        findings, text = [], failure_points.render(failure_points.collect(scanner), args.format, args.repo)
    elif args.flows:
        scanner = Scanner(args.repo, args.include_tests)
        scanner.scan()
        findings, text = [], render_flows(scanner.flows(), args.format, args.repo)
    else:
        scanner = Scanner(args.repo, args.include_tests)
        findings = scanner.scan()
        text = render(findings, args.format, args.repo, scanner.warnings, scanner.stores.names)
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
