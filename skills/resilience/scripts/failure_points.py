"""Inventory of every external call of a project: what fails, what was already done, and who finds out.

Used by `scan_risks.py <repo> --failure-points`. A failure point is not a finding: it is a place where something
outside the process can fail, read or write. Nothing the scan sees is dropped: calls that no entry point reaches go
in their own list, and types it does not know are listed as `possible`.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import error_paths as ep
import scan_risks as sr

EXTERNAL_TYPES = [(re.compile(rx), kind) for rx, kind in (
    (r"^(?:Rest(?:Template|Client|Operations)|WebClient|(?:Closeable|Ok|Async)?HttpClient|OkHttpClient)$", "http"),
    (r"^WebServiceTemplate$", "soap"),
    (r"^\w*(?:Blocking|Future|Coroutine)\w*Stub$|^\w+Grpc$", "grpc"),
    (r"^Jms(?:Template|Operations|Client|MessagingTemplate)$|^PubSubTemplate$|^PulsarTemplate$|^ServiceBusSenderClient$|"
     r"^(?:Amazon)?(?:SQS|SNS|Sqs|Sns)(?:Async)?(?:Client)?$", "messaging"),
    (r"^Ldap(?:Template|Operations|Client)$", "ldap"),
    (r"^SecretsManager(?:Async)?Client$|^AWSSecretsManager$|^Vault(?:Template|Operations)$|^SsmClient$|^SecretClient$", "secrets"),
    (r"^(?:BlobClient|BlobContainerClient|S3TransferManager)$", "storage"),
    (r"^(?:Sftp|Ftp)RemoteFileTemplate$|^FTPClient$|^ChannelSftp$|^SFTPClient$", "file"),
    (r"^SolrClient$", "search"),
    (r"^Neo4j(?:Template|Client)$|^InfluxDBClient$|^SessionFactory$|^(?:Prepared|Callable)?Statement$|^SqlSession(?:Template)?$|"
     r"^DatabaseClient$", "database"))] + sr.STORE_TYPES
SDK_IMPORT = r"\bimport\s+(?:software\.amazon\.awssdk\.services|com\.amazonaws\.services|com\.google\.cloud|com\.azure|com\.stripe|com\.twilio)\.[\w.]*\.%s\s*;?"
SUSPECT = re.compile(r"(?:Client|Gateway|Api|API|Stub|Template|Adapter|Connector)$")
NOT_EXTERNAL = re.compile(r"^(?:Transaction|Retry|Reactive\w*Transaction)\w*(?:Template|Operator)$|^\w*(?:Uri|String|Html|Message)Template$")
HTTP_CALL = re.compile(r"^(?:get|head|options|post|put|patch|delete|method|exchange\w*|execute|send|sendAsync|newCall|"
                       r"\w+For(?:Object|Entity|Location|Allow|Headers)|sendAndReceive|marshalSendAndReceive)$")
# set-up of the client itself, not a trip to the outside
SETUP = re.compile(r"^(?:set[A-Z]\w*|mutate|builder|toString|equals|hashCode|close|withDeadline\w*|withInterceptors|withCallCredentials|"
                   r"clear|detach|getReference|unwrap|of|getDataSource|getMessageConverters|getInterceptors|metrics|getConnectionFactory)$")
WRITE_VERB = re.compile(
    r"^(?:save|insert|update|upsert|delete|remove|persist|merge|batchUpdate|index|bulk|put|post|patch|upload|copy|send|convertAndSend|"
    r"publish|write|store|set|add|increment|decrement|expire|create|register|credit|debit|charge|reserve|release|cancel|schedule|"
    r"issue|notify|enqueue|pay|refund|submit|bind|move|append|executeUpdate|executeBatch|flush|commit|decrease|increase)", re.I)
CHAIN_WRITES = re.compile(r"\.\s*(?:executeUpdate|update|set\w*|put\w*|add|increment|decrement|leftPush\w*|rightPush\w*|remove|delete|"
                          r"insert|save|upsert)\s*\(")
HTTP_VERB = re.compile(r"HttpMethod\s*\.\s*(\w+)")
FILE_CALL = re.compile(r"\bFiles\s*\.\s*(\w+)\s*\(|\bnew\s+(File(?:Output|Input)Stream|FileWriter|FileReader|RandomAccessFile)\s*\(")
FILE_WRITES = re.compile(r"^(?:write|copy|move|delete|create|newBufferedWriter|newOutputStream|FileOutput|FileWriter|Random)")
FILE_IGNORED = re.compile(r"^(?:exists|notExists|is[A-Z]|probe)")
PROCESS_CALL = re.compile(r"\bRuntime\s*\.\s*getRuntime\s*\(\s*\)\s*\.\s*exec\s*\(|\bnew\s+ProcessBuilder\s*\(")
LISTENER = re.compile(r"@(KafkaListener|KafkaHandler|RabbitListener|RabbitHandler|SqsListener|JmsListener|PulsarListener|StreamListener|"
                      r"ServiceActivator)\b")
ENDPOINT = re.compile(r"@((?:Get|Post|Put|Patch|Delete|Request|Query|Mutation|Schema|Message)Mapping|GET|POST|PUT|PATCH|DELETE)\b")
CACHE_ANN = re.compile(r"@(Cacheable|CachePut|CacheEvict|Caching)\b")
SILENT = ("swallowed", "ignored", "background")
WHO = {
    "caller": "the client gets an error",
    "redelivery": "the message is redelivered",
    "logged": "only the log: the job fails and waits for the next run",
    "startup": "the app does not start",
    "swallowed": "nobody: the error is swallowed (at most a log line)",
    "ignored": "nobody: the failure result is ignored",
    "background": "nobody: the error is lost in the background",
    "default": "the code gets false, null or a default: check what it does with it",
    "recorded": "recorded or compensated in the code: check it",
    "fallback": "a fallback answers: check what it returns",
    "unknown": "unknown",
}
NOTICE = ("Not followed: reflection, aspects, writes that JPA makes by itself at the commit, and calls hidden inside "
          "libraries that are not in this repository. Confirm every line in the code.")
MAX_DEPTH = 8


@dataclass
class Point:
    """One external call, seen from one entry point."""
    label: str
    kind: str                 # http, database, redis, ... or `possible`
    operation: str            # read, write, unknown
    file: str
    line: int
    via: str = ""
    error: str = "unknown"    # key of WHO
    done: List[str] = field(default_factory=list)          # writes that stay if this one fails
    rolled_back: List[str] = field(default_factory=list)   # writes the transaction undoes
    timeout: str = "unknown"
    notes: List[str] = field(default_factory=list)
    transaction: str = ""

    @property
    def silent(self) -> bool:
        return self.error in SILENT

    @property
    def site(self) -> Tuple[str, int, str]:
        return self.file, self.line, self.label


@dataclass
class EntryFlow:
    entry: str
    trigger: str
    file: str
    line: int
    points: List[Point]


@dataclass
class Inventory:
    flows: List[EntryFlow]
    unreached: List[Point]


Frame = Tuple[Any, Any, int]      # source, method, position of the call in the method


class Collector:
    def __init__(self, scanner: Any) -> None:
        self.s = scanner
        scanner._index_types()
        scanner._index_stores()
        scanner._index_events()
        self.parents: Dict[str, List[str]] = {}
        for src in scanner.sources:
            for m in re.finditer(r"\bclass\s+(\w+)([^{;]*)", src.masked):
                tail = re.search(r"\b(?:implements|extends)\b(.*)|\)\s*:(.*)|^\s*:(.*)", m.group(2), re.S)
                self.parents.setdefault(m.group(1), []).extend(re.findall(r"\b[A-Z]\w*", tail.group(0) if tail else ""))
        self.visited: set = set()
        self._reach: Dict[int, bool] = {}
        self._cache_calls: Dict[int, Any] = {}
        ids = {f.id for f in scanner.findings}
        text = " ".join(src.masked for src in scanner.sources if sr.HTTP_CREATION.search(src.masked) or "RestTemplateBuilder" in src.masked)
        has = scanner.config.any_key
        http_ok = has(r"^spring\.http\.(?:reactive)?clients?\.(?:[\w.]*\.)?(?:connect|read)timeout$") or sr.TIMEOUT_TOKENS.search(text)
        self.timeouts = {
            "http": "missing" if ids & {"RES-HTTP-01", "RES-HTTP-02"} else "configured" if http_ok else "unknown",
            "redis": "missing" if "RES-CACHE-01" in ids else "configured" if has(r"redis\.timeout$") else "unknown",
            "database": "missing" if "RES-DB-02" in ids else
                        "configured" if has(r"transaction\.defaulttimeout$|query\.timeout$|querytimeout$") else "unknown",
        }
        self.redis = bool(has(r"^spring\.(?:data\.)?redis\.")) or any(sr.REDIS_CODE.search(x.masked) for x in scanner.sources)
        self.local_cache = any("Caffeine" in x.masked for x in scanner.sources) or \
            any("caffeine" in str(e.value).lower() for e in scanner.config.entries.get("spring.cache.type", []))

    # ---- what is an external call
    def _type_of(self, src: Any, var: str) -> str:
        """Declared type, or the one the name suggests (inherited field, constructor in another file)."""
        return self.s._var_type(src, var) or var[:1].upper() + var[1:]

    def _methods(self, typ: str, name: str, seen: Tuple[str, ...] = ()) -> List[Any]:
        """Methods that may serve `typ.name()`: the type, its implementations or, if none declares it, what it inherits."""
        found = [(s, x) for s in self.s.types.get(typ, []) + self.s.impls.get(typ, []) for x in s.methods if x.name == name]
        if found or typ in seen:
            return found
        return [t for parent in self.parents.get(typ, []) for t in self._methods(parent, name, seen + (typ,))]

    def _own(self, src: Any, name: str) -> List[Any]:
        """Methods that may serve an unqualified call: same file, inherited, or implemented by a subclass."""
        found = [(src, x) for x in src.methods if x.name == name]
        cls = re.search(r"\bclass\s+(\w+)", src.masked)
        if found or not cls:
            return found
        return [t for parent in self.parents.get(cls.group(1), []) for t in self._methods(parent, name)] or \
            [(s, x) for s in self.s.impls.get(cls.group(1), []) for x in s.methods if x.name == name]

    @staticmethod
    def _getter_type(src: Any, before: str) -> Optional[str]:
        """Type of `getRepository()` or `client()` in `getRepository().save(x)`."""
        m = re.search(r"(?:^|[^\w.\s]|\b(?:return|this\s*\.)|\n)\s*(\w+)\s*\(\s*\)\s*\.$", before)
        if not m:
            return None
        name = m.group(1)
        typ = re.search(r"\bfun\s+" + name + r"\s*\(\s*\)\s*:\s*([A-Z]\w*)", src.masked) or \
            re.search(r"\b([A-Z]\w*)(?:\s*<[^;=(){}]*>)?\s+" + name + r"\s*\(\s*\)", src.masked)
        bare = re.sub(r"^get(?=[A-Z])", "", name)
        return typ.group(1) if typ else bare[:1].upper() + bare[1:]

    def _kind(self, src: Any, typ: str) -> Optional[str]:
        if NOT_EXTERNAL.match(typ):
            return None
        kind = next((k for rx, k in EXTERNAL_TYPES if rx.match(typ)), None)
        if kind:
            return kind
        if typ in self.s.repos or typ in self.s.repo_interfaces or sr.REPO_TYPE.search(typ):
            return self.s.repo_store.get(typ, "database").split(":")[0]
        if re.search(SDK_IMPORT % re.escape(typ), src.text):
            return "cloud"
        return None

    @staticmethod
    def _top_level(chain: str) -> str:
        """The chain without what is inside its parentheses: a lambda has calls of its own."""
        out, depth = [], 0
        for ch in chain:
            depth -= ch in ")}"
            if depth <= 0:
                out.append(ch)
            depth += ch in "({"
        return "".join(out)

    def _operation(self, kind: str, name: str, rest: str) -> str:
        if kind == "http":
            verb = HTTP_VERB.search(rest)
            if name in ("exchange", "method", "execute") and verb:
                return "read" if verb.group(1) in ("GET", "HEAD", "OPTIONS") else "write"
            if re.match(r"get|head|options", name):
                return "read"
            return "write" if re.match(r"post|put|patch|delete", name) else "unknown"
        if CHAIN_WRITES.search(self._top_level(rest)):
            return "write"
        if sr.READ_VERB.match(name) or re.match(r"opsFor|bound|select|scan|stream|receive|head|lookup$", name):
            return "unknown" if name == "lookup" else "read"
        return "write" if WRITE_VERB.match(name) else "unknown"

    def _calls(self, src: Any, meth: Any) -> List[Tuple[int, str, str, str, List[Any], bool]]:
        """(position, label, kind, operation, methods to follow, all of them run?) of each call that matters in the body.

        `kind` is empty when the call is only followed.
        """
        if id(meth) in self._cache_calls:
            return self._cache_calls[id(meth)]
        body, out, taken = meth.masked_body, [], set()
        for m in FILE_CALL.finditer(body):
            name = m.group(1) or m.group(2)
            if not FILE_IGNORED.match(name):
                out.append((m.start(), f"Files.{name}" if m.group(1) else name, "file",
                            "write" if FILE_WRITES.match(name) else "read", [], False))
                taken.add(m.start())
        for m in PROCESS_CALL.finditer(body):
            out.append((m.start(), "process", "process", "unknown", [], False))
        for m in re.finditer(r"(?:\b(\w+)\s*\.\s*)?\b([A-Za-z_]\w*)\s*\(", body):
            var, name, pos = m.group(1), m.group(2), m.start()
            before = body[:pos].rstrip()
            if pos in taken:
                continue
            if not var or var == "this":
                typ = self._getter_type(src, before) if before.endswith(".") and not var else None
                if typ and self._kind(src, typ) and not SETUP.match(name):
                    kind = self._kind(src, typ)
                    if kind != "http" or HTTP_CALL.match(name):
                        out.append((pos, f"{typ}.{name}", kind, self._operation(kind, name, body[m.end() - 1:ep.statement(body, pos)[1]]), [], False))
                    continue
                if name in sr.KEYWORDS or before.endswith((".", "new")):
                    continue
                targets = self._same_arity([t for t in self._own(src, name) if t[1] is not meth], body, m.end() - 1)
                if targets:
                    out.append((pos, name, "", "", targets, False))
                continue
            if before.endswith(".") and not before.endswith("this."):
                continue
            typ = self._type_of(src, var)
            _, stop = ep.statement(body, pos)
            rest = body[m.end() - 1:stop]
            kind = self._kind(src, typ)
            targets = self._same_arity([t for t in self._methods(typ, name) if t[1] is not meth], body, m.end() - 1)
            if typ in self.s.client_ops:
                write = self.s.client_ops[typ].get(name)
                out.append((pos, f"{typ}.{name}", "http", "unknown" if write is None else "write" if write else "read", [], False))
            elif kind:
                if SETUP.match(name) or (kind == "http" and not HTTP_CALL.match(name)):
                    continue
                if kind == "database" and targets and self._other_than_database(targets):
                    out.append((pos, f"{typ}.{name}", "", "", targets, False))
                else:
                    self.visited.update(id(t) for _, t in targets)
                    out.append((pos, f"{typ}.{name}", kind, self._operation(kind, name, rest), [], False))
            elif targets:
                out.append((pos, f"{typ}.{name}", "", "", targets, False))
            elif SUSPECT.search(typ) and not NOT_EXTERNAL.match(typ) and not SETUP.match(name):
                out.append((pos, f"{typ}.{name}", "possible", self._operation("possible", name, ""), [], False))
        for pos, name, targets, every in self.s._fan_out(src, meth):
            if targets and not any(p == pos for p, *_ in out):
                out.append((pos, name, "", "", targets, every))
        positions = {p for p, *_ in out}
        http = [(p, ep.call_end(body, p)) for p, _, kind, *_ in out if kind == "http"]
        for m in sr.REMOTE_WRITE_ANY.finditer(body):           # client reached through a chain, e.g. client().post()
            start, _ = ep.statement(body, m.start())
            if not any(start <= p <= m.start() for p in positions) and not any(a <= m.start() <= b for a, b in http):
                out.append((m.start(), re.sub(r"\s+", "", m.group(0)).strip(".("), "http", "write", [], False))
        out.sort(key=lambda c: (ep.call_end(body, c[0]), c[0]))   # an argument runs before the call that receives it
        self._cache_calls[id(meth)] = out
        return out

    def _other_than_database(self, targets: List[Any]) -> bool:
        """A hand-written repository that also talks to something else has to be opened."""
        return any(kind and kind != "database" for s, t in targets for _, _, kind, _, _, _ in self._calls(s, t))

    @staticmethod
    def _same_arity(targets: List[Any], body: str, paren: int) -> List[Any]:
        """With overloads, keeps the ones with the same number of arguments."""
        if len(targets) < 2:
            return targets
        def count(text: str) -> int:
            depth, n = 0, 1 if text.strip() else 0
            for ch in text:
                depth += {"(": 1, "<": 1, "{": 1, "[": 1, ")": -1, ">": -1, "}": -1, "]": -1}.get(ch, 0)
                n += ch == "," and depth == 0
            return n
        def params(meth: Any) -> int:
            m = re.search(r"\b" + re.escape(meth.name) + r"\s*\(", meth.header)
            return count(meth.header[m.end():ep.match_brace(meth.header, m.end() - 1, "(", ")")]) if m else -1
        args = count(body[paren + 1:ep.match_brace(body, paren, "(", ")")].replace("->", ""))
        same = [t for t in targets if params(t[1]) == args]
        return same or targets

    def _reaches(self, src: Any, meth: Any, seen: Tuple[int, ...] = ()) -> bool:
        """Does the method get to any external call? Prunes the walk."""
        if id(meth) in self._reach:
            return self._reach[id(meth)]
        if id(meth) in seen:
            return False
        found = bool(CACHE_ANN.search(meth.header)) or any(
            kind or any(self._reaches(s, t, seen + (id(meth),)) for s, t in targets)
            for _, _, kind, _, targets, _ in self._calls(src, meth))
        if found or not seen:
            self._reach[id(meth)] = found
        return found

    # ---- where the error ends
    def _end(self, frames: List[Frame], kind: str, label: str, trigger: str) -> str:
        """Follows the error from the call outwards until something stops it."""
        for depth, (src, meth, pos) in enumerate(reversed(frames)):
            body = meth.masked_body
            if depth == 0 and kind == "messaging" and re.search(r"Kafka\w*\.send", label) and ep.discarded(body, pos, src.kotlin):
                return "background"                          # send() is asynchronous: the error is in the future it returns
            end = ep.local_end(meth, pos, src.methods)
            if end is None:
                fallback = re.search(r"fallbackMethod\s*=\s*\"(\w+)\"", meth.header)
                if fallback:
                    target = next((x for x in src.methods if x.name == fallback.group(1)), None)
                    if not (target and re.search(r"\bthrow\b", target.masked_body)):
                        return "fallback"
                if ep.is_async(src, meth):
                    return "background"
            outer = frames[len(frames) - depth - 2] if depth + 1 < len(frames) else None
            future = ep.FUTURE.search(meth.header[:meth.header.rfind(meth.name)])
            if outer and (end == "default" or (end is None and future)) and ep.discarded(outer[1].masked_body, outer[2], outer[0].kotlin):
                return "ignored" if end == "default" else "background"
            if end:
                return end
        return trigger

    # ---- walk
    def walk(self, src: Any, meth: Any, trigger: str, frames: List[Frame], before: List[Point], via: Tuple[str, ...], tx: str,
             notes: Tuple[str, ...]) -> List[Point]:
        self.visited.add(id(meth))
        body = meth.masked_body
        if self.s._transactional(src, meth) and (not tx or "REQUIRES_NEW" in (meth.annotation("Transactional") or "")):
            tx = f"{src.rel}:{meth.line}"
        out: List[Point] = []
        cached = CACHE_ANN.search(meth.header)
        if cached and not self.local_cache:
            out.append(self._point(f"@{cached.group(1)} {meth.name}", "cache" if self.redis else "possible",
                                   "read" if cached.group(1) == "Cacheable" else "write", src, meth.line, via,
                                   self._end(frames, "cache", "", trigger) if frames else trigger, before, tx, notes))
        branches = self._branches(body)
        catches = [(a, b) for _, _, _, a, b in ep.catch_spans(meth, src.methods)]
        loops = self._loops(body)
        placed: List[Tuple[int, Point]] = [(-1, p) for p in out]
        for pos, label, kind, op, targets, every in self._calls(src, meth):
            prior = before + [p for q, p in placed if p.operation == "write"
                              and not any(a <= q < b and c <= pos < d for a, b, c, d in branches)
                              and not any(a <= q < b and not a <= pos < b for a, b in catches)]
            here = notes + (("in a loop",) if any(a <= pos <= b for a, b in loops) and "in a loop" not in notes else ())
            chain = frames + [(src, meth, pos)]
            if kind:
                got = [self._point(label, kind, op, src, meth.line_of(pos), via, self._end(chain, kind, label, trigger), prior, tx, here)]
            else:
                got = []
                for s, t in targets:
                    if any(t is f[1] for f in chain) or len(chain) > MAX_DEPTH or not self._reaches(s, t):
                        continue
                    earlier = [p for p in got if p.operation == "write"] if every else []      # implementations are alternatives
                    got += self.walk(s, t, trigger, chain, prior + earlier, via + (label,), tx, here)
            placed += [(pos, p) for p in got]
            out += got
        return out

    def _point(self, label: str, kind: str, op: str, src: Any, line: int, via: Tuple[str, ...], error: str, prior: List[Point],
               tx: str, notes: Tuple[str, ...]) -> Point:
        undone = [] if error in SILENT + ("default", "recorded", "fallback") or self.s.multi_db else \
            [p for p in prior if tx and p.kind == "database" and p.transaction == tx]
        extra = list(notes)
        if tx and kind != "database":
            extra.append("in a transaction")
        # the wrapper says more than the library: PaymentClient.charge, not RestTemplate.postForObject
        name = lambda p: p.via.split(" → ")[-1] if p.via and p.kind in ("http", "soap", "grpc") else p.label  # noqa: E731
        return Point(label, kind, op, src.rel, line, " → ".join(via), error,
                     list(dict.fromkeys(name(p) for p in prior if p not in undone)), list(dict.fromkeys(name(p) for p in undone)),
                     self.timeouts.get("redis" if kind == "cache" else kind, "unknown"), extra, tx)

    @staticmethod
    def _branches(body: str) -> List[Tuple[int, int, int, int]]:
        """(if start, if end, else start, else end) of each if/else: the two sides never run together."""
        out = []
        for m in re.finditer(r"\}\s*else\b[^{;]*\{", body):
            depth, i = 0, m.start()
            while i >= 0:
                depth += {"}": 1, "{": -1}.get(body[i], 0)
                if depth == 0:
                    break
                i -= 1
            out.append((i, m.start(), m.end(), sr.match_brace(body, m.end() - 1)))
        return out

    @staticmethod
    def _loops(body: str) -> List[Tuple[int, int]]:
        out = [(m.start(), sr.match_brace(body, m.end() - 1, body[m.end() - 1], ")" if body[m.end() - 1] == "(" else "}"))
               for m in re.finditer(r"\.\s*forEach\w*\s*[({]", body)]
        for m in re.finditer(r"\b(?:for|while)\s*\(", body):
            close = sr.match_brace(body, m.end() - 1, "(", ")")
            block = re.match(r"\s*\{", body[close + 1:])
            out.append((close, sr.match_brace(body, close + block.end()) if block else body.find(";", close)))
        return out

    # ---- entry points
    @staticmethod
    def _entry(src: Any, meth: Any) -> Optional[Tuple[str, str]]:
        """(name shown, where an error that nobody stops ends)."""
        m = LISTENER.search(meth.header)
        if m:
            return m.group(1), "redelivery"
        m = re.search(r"@Scheduled\b", meth.header)
        if m:
            return "Scheduled", "logged"
        m = ENDPOINT.search(meth.header)
        if m:
            return m.group(1), "caller"
        if re.search(r"@PostConstruct\b", meth.header) or \
                (meth.name == "run" and re.search(r"\b(?:Application|CommandLine)Runner\b", src.masked)) or \
                re.search(r"@Bean\b[^;{]*\b(?:Application|CommandLine)Runner\s+\w+\s*\(", meth.header):
            return "startup", "startup"
        if re.search(r"@(?:Rest)?Controller\b", src.masked) and re.search(r"@Override\b|\boverride\b", meth.header):
            return "endpoint", "caller"
        if meth.name in ("doFilterInternal", "doFilter", "preHandle"):
            return "filter", "caller"
        if re.search(r"\bextends\s+\w+ImplBase\b", src.masked) and re.search(r"@Override\b", meth.header):
            return "grpc", "caller"
        m = re.search(r"@Bean\b[^;{]*\b(Consumer|Function)\s*<", meth.header)
        if m:
            return f"stream {m.group(1)}", "redelivery"
        return None

    def collect(self) -> Inventory:
        flows: List[EntryFlow] = []

        def add(src: Any, meth: Any, name: str, end: str) -> None:
            cls = re.search(r"\bclass\s+(\w+)", src.masked)
            points = self.walk(src, meth, end, [], [], (), "", ())
            if points:
                flows.append(EntryFlow(f"{cls.group(1) + '.' if cls else ''}{meth.name}", name, src.rel, meth.line, points))

        everything = [(s, m) for s in self.s.sources for m in s.methods]
        for src, meth in everything:
            entry = self._entry(src, meth)
            if entry:
                add(src, meth, *entry)
        for src, meth in everything:                          # events published by the framework or by another service
            if sr.EVENT_LISTENER.search(meth.header) and id(meth) not in self.visited:
                add(src, meth, "event", "startup" if "Application" in meth.header else "unknown")
        unreached = []
        for src, meth in everything:
            if id(meth) in self.visited:
                continue
            for pos, label, kind, op, _, _ in self._calls(src, meth):
                if kind:
                    end = ep.local_end(meth, pos, src.methods) or "unknown"
                    unreached.append(self._point(label, kind, op, src, meth.line_of(pos), (meth.name,), end, [], "", ()))
        flows.sort(key=lambda f: (-sum(p.silent and p.operation != "read" for p in f.points),
                                  -sum(p.operation == "write" for p in f.points), f.file, f.line))
        return Inventory(flows, unreached)


def collect(scanner: Any) -> Inventory:
    """Inventory of a repository already scanned (`scanner.scan()`)."""
    return Collector(scanner).collect()


# --------------------------------------------------------------------------- output


def render(inv: Inventory, fmt: str, repo: str) -> str:
    points = [p for f in inv.flows for p in f.points]
    sites = {p.site for p in points + inv.unreached}
    silent = {p.site for p in points if p.silent and p.operation != "read"}
    total = {"entry_points": len(inv.flows), "external_calls": len(sites), "silent": len(silent), "no_entry_point": len(inv.unreached)}
    if fmt == "json":
        return json.dumps({"repo": repo, "summary": total, "notice": NOTICE, "flows": [asdict(f) for f in inv.flows],
                           "no_entry_point": [asdict(p) for p in inv.unreached]}, ensure_ascii=False, indent=2) + "\n"
    head = (f"{len(sites)} external call(s) in {len(inv.flows)} entry point(s); {len(silent)} not read-only whose failure nobody finds out; "
            f"{len(inv.unreached)} call(s) with no entry point found")

    def name(p: Point) -> str:
        return f"{p.via + ' → ' if p.via else ''}{p.label}"

    def done(p: Point) -> str:
        text = ", ".join(p.done) or "nothing"
        return text + (f" (rolled back: {', '.join(p.rolled_back)})" if p.rolled_back else "")

    out: List[str] = []
    if fmt == "markdown":
        cell = lambda s: s.replace("|", "\\|")  # noqa: E731
        out += [f"# Failure points — `{repo}`", "", f"**{head}.**", "",
                "Every external call can fail. A line here is not a finding: it is a place to decide what must happen. " + NOTICE, ""]
        columns = ["| # | If this fails | Kind | Already done | Who finds out | Timeout | Notes |", "|---|---|---|---|---|---|---|"]
        row = lambda i, p: (f"| {i} | {cell(name(p))} `{p.file}:{p.line}` | {p.kind}, {p.operation} | {cell(done(p))} | "  # noqa: E731
                            f"{('**' + WHO[p.error] + '**') if p.silent else WHO[p.error]} | {p.timeout} | {', '.join(p.notes)} |")
        for f in inv.flows:
            out += [f"## `{f.entry}` ({f.trigger}) — {len(f.points)} external calls", "", f"`{f.file}:{f.line}`", ""] + columns
            out += [row(i, p) for i, p in enumerate(f.points, 1)] + [""]
        if inv.unreached:
            out += [f"## No entry point found — {len(inv.unreached)}", "", "Find out who calls them.", ""] + columns
            out += [row(i, p) for i, p in enumerate(inv.unreached, 1)] + [""]
        return "\n".join(out)

    def lines(i: int, p: Point) -> List[str]:
        return [f"  {i:2}. {name(p)} [{p.kind}, {p.operation}] {p.file}:{p.line}",
                f"      already done: {done(p)} · who finds out: {WHO[p.error]} · timeout: {p.timeout}"
                + (f" · {', '.join(p.notes)}" if p.notes else "")]

    for f in inv.flows:
        out.append(f"{f.entry} ({f.trigger}) {f.file}:{f.line} — {len(f.points)} external calls")
        out += [ln for i, p in enumerate(f.points, 1) for ln in lines(i, p)]
    if inv.unreached:
        out.append("No entry point found (find out who calls them)")
        out += [ln for i, p in enumerate(inv.unreached, 1) for ln in lines(i, p)]
    return "\n".join(out + [head, NOTICE]) + "\n"
