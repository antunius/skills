"""Rules for Redis: commands that stop everybody, data and locks that never expire. Used by scan_risks.py.

Calls are read as chains (`redis.opsForValue().set(k, v)`) and count only when the first name has a Redis type in the file: a field, a
parameter, a local variable, a Kotlin property. A name declared with two different types in the same file gives nothing.
Not read: a template inherited from another class or returned by a method, a cast receiver, scope functions (`redis.apply { }`, Jedis inside
`use { it.keys(p) }`), Kotlin's `ops[key] = value` and `val ops get() = …`, method references (`RedisServerCommands::flushDb`), the callback
of `redis.<T>execute(c -> …)`, Lua scripts, `redisson.getKeys().flushall()` and the writes of Jedis, Lettuce and Redisson.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from stores import Hit, local_only, resolved

Args = List[Tuple[int, int]]                          # first and last token (exclusive) of each argument

TOKEN = re.compile(r"[A-Za-z_$][\w$]*|\d[\w.]*|\S")
NAME = re.compile(r"[A-Za-z_$]")
REDIS_FILE = re.compile(r"Redis|Jedis|ValueOperations|\b(?:server|key)Commands\b")
JAVA_VARIABLE = re.compile(r"\b([A-Z]\w*)(?:\s*<[^;=(){}]{0,200}>)?(?:\s+|(?<=>))(\w+)\s*(?=[;=,)])")
KOTLIN_VARIABLE = re.compile(r"\b(\w+)\s*:\s*(?:[a-z]\w*\.)*([A-Z]\w*)")
KIND = [(re.compile(rx), kind) for rx, kind in (
    (r"(?:String|Reactive|ReactiveString)?RedisTemplate|(?:Reactive)?RedisOperations", "template"),
    (r"(?:Reactive)?ValueOperations", "value"), (r"BoundValueOperations", "bound"),
    (r"Redisson(?:Reactive|Rx)?Client", "redisson"), (r"RBucket(?:Reactive|Rx)?", "bucket"),
    (r"Jedis|JedisPooled|UnifiedJedis|(?:String|DefaultString|Reactive|Cluster)?RedisConnection|RedisClusterConnection|"
     r"(?:Reactive)?Redis\w*Commands", "commands"),
    (r"JedisPool|(?:Reactive)?RedisConnectionFactory|(?:Lettuce|Jedis)ConnectionFactory|StatefulRedis\w*Connection", "source"))]
STEP = {("template", "opsForValue"): "value", ("template", "boundValueOps"): "bound", ("value", "getOperations"): "template",
        ("value", "operations"): "template", ("redisson", "getBucket"): "bucket",
        **{("template", name): "source" for name in ("getConnectionFactory", "getRequiredConnectionFactory", "connectionFactory",
                                                     "requiredConnectionFactory")},
        **{("source", name): "commands" for name in ("getConnection", "connection", "getResource", "resource", "getReactiveConnection",
                                                     "reactiveConnection", "sync", "async", "reactive")}}
FLUSH = re.compile(r"flush(?:all|db)", re.I)
EXPIRE = {"expire", "expireAt", "pExpire", "pExpireAt", "getAndExpire"}
NUMBER = re.compile(r"\d[\d_]*[lL]?(?:\*\d[\d_]*[lL]?)*")
TEST_FILE = re.compile(r"(?:^|/)src/(?:it|\w*[tT]est\w*)/|(?:Test|Tests|IT)\.(?:java|kt)$")
AWAIT = re.compile(r"(?:AndAwait|AsFlow)$")             # Kotlin's names for the reactive operations: setAndAwait, keysAsFlow
OTHER_MANAGER = re.compile(r"\b(?!RedisCacheManager\b|Abstract)[A-Z]\w*CacheManager\b")      # RedissonSpringCacheManager is another
TTL_IN_CODE = re.compile(r"\bentryTtl\s*\((?!\s*Duration\s*\.\s*ZERO\b)")
OLD_TTL = re.compile(r"\bset(?:DefaultExpiration\s*\((?!\s*0\s*\))|Expires\s*\()")      # of the RedisCacheManager of Spring Data Redis 1.x
JPA_CACHEABLE = re.compile(r"\bimport\s+(?:jakarta|javax)\.persistence\.Cacheable\b")
SPRING_CACHE = re.compile(r"\bimport\s+org\.springframework\.cache\.annotation\.(?:Cacheable\b|\*)")


class Call(NamedTuple):
    name: str
    at: int                                           # its token
    args: Optional[Args]                              # None: a name without parentheses


class Code:
    """One file as tokens, with the type of each variable."""

    def __init__(self, src: Any, clean: str) -> None:
        self.src, self.clean = src, clean
        tokens = [(m.group(0), m.start()) for m in TOKEN.finditer(src.masked)]
        self.tok, self.pos = [t for t, _ in tokens] + [""] * 4, [p for _, p in tokens] + [len(src.masked)] * 4
        self.close: Dict[int, int] = {}
        opened: List[int] = []
        for i, t in enumerate(self.tok):
            if t and t in "([{":
                opened.append(i)
            elif t and t in ")]}" and opened and self.tok[opened[-1]] + t in ("()", "[]", "{}"):
                self.close[opened.pop()] = i
        self.kinds: Dict[str, Set[str]] = {}
        for m in (KOTLIN_VARIABLE if src.kotlin else JAVA_VARIABLE).finditer(src.masked):
            name, kind = m.groups() if src.kotlin else m.groups()[::-1]
            self.kinds.setdefault(name, set()).add(self.kind_of_type(kind))
        for i, t in enumerate(self.tok):
            if t in ("val", "var") and self.tok[i + 2] == "=":
                calls = self.chain(i + 3 + (self.tok[i + 3] == "new"))
                self.kinds.setdefault(self.tok[i + 1], set()).add(self.kind(calls) if calls else "")
            elif t == "-" and self.tok[i + 1] == ">" and i:
                self._lambda(i)

    @staticmethod
    def kind_of_type(name: str) -> str:
        return next((kind for rx, kind in KIND if rx.fullmatch(name)), "")

    def _lambda(self, arrow: int) -> None:
        """`c -> …` has no type; in `redis.execute(c -> …)` and after the cast `(RedisCallback<T>)` it is the connection."""
        first = arrow - 3 if arrow > 2 and self.tok[arrow - 1] == ")" and self.tok[arrow - 3] == "(" else arrow - 1
        name = self.tok[arrow - 2 if first < arrow - 1 else arrow - 1]
        before = self.tok[max(0, first - 8):first]
        given = "RedisCallback" in before or len(before) > 3 and before[-1] in ("(", "{") and before[-2].startswith("execute") and \
            before[-3] == "." and self.kinds.get(before[-4]) == {"template"}
        if NAME.match(name):
            self.kinds.setdefault(name, set()).add("commands" if given else "")

    def generic(self, i: int) -> int:
        """The token after the type arguments that start at `i`; `i` when they are not type arguments."""
        depth = 0
        for j in range(i, min(i + 60, len(self.tok))):
            t = self.tok[j]
            depth += (t == "<") - (t == ">")
            if not depth:
                return j + 1 if j > i else i
            if not (t in ("<", ">", ",", "?", ".", "[", "]", "*") or NAME.match(t)) or j == i + 1 and not re.match(r"[A-Z?]", t):
                break
        return i

    def chain(self, i: int) -> List[Call]:
        """The names and calls joined by dots from the token `i` on, without `this`."""
        calls: List[Call] = []
        while NAME.match(self.tok[i]):
            name, at, args = AWAIT.sub("", self.tok[i]), i, None
            i = self.generic(i + 1)                   # opsForHash<String, String>()
            if self.tok[i] == "(" and i in self.close:
                args, i = self.split(i), self.close[i] + 1
            if self.src.kotlin and self.tok[i] == "{" and i in self.close:      # the last argument, outside the parentheses
                args, i = (args or []) + [(i, self.close[i] + 1)], self.close[i] + 1
            if name != "this":
                calls.append(Call(name, at, args))
            while self.tok[i] in ("!", "?"):
                i += 1
            if self.tok[i] != ".":
                break
            i = self.generic(i + 1)                   # Java: redis.<String, String>opsForHash()
        return calls

    def split(self, opener: int) -> Args:
        out, start, i, end = [], opener + 1, opener + 1, self.close[opener]
        while i < end:
            if self.tok[i] == ",":
                out.append((start, i))
                start = i + 1
            after = self.generic(i) if self.tok[i] == "<" else i
            i = after if after > i else self.close.get(i, i) + 1
        return out + [(start, end)] if end > start else out

    def kind(self, calls: List[Call]) -> str:
        """What the chain gives: a template, its value operations, a connection…; "" when it is not Redis."""
        first = calls[0]
        kinds = self.kinds.get(first.name, set()) if first.args is None else {self.kind_of_type(first.name)}
        kind = next(iter(kinds)) if len(kinds) == 1 else ""
        for call in calls[1:]:
            kind = self.step(kind, call.name)
        return kind

    @staticmethod
    def step(kind: str, name: str) -> str:
        return "commands" if name in ("serverCommands", "keyCommands") else STEP.get((kind, name), "")

    def text(self, arg: Tuple[int, int]) -> str:
        """Without spaces; only the start, which is enough to compare keys."""
        start = self.pos[arg[0]]
        return re.sub(r"\s+", "", self.clean[start:min(self.pos[arg[1]], start + 300)])

    def calls(self) -> Iterator[Tuple[str, List[Call]]]:
        """(what receives the call, the name before it and the call) of each call in the file."""
        for i, t in enumerate(self.tok):
            if NAME.match(t) and (not i or self.tok[i - 1] != "."):
                chain = self.chain(i)
                if chain and chain[0].args is not None:
                    yield "", chain[:1]
                kind = self.kind(chain[:1]) if chain else ""
                for n in range(1, len(chain)):
                    if chain[n].args is not None:
                        yield kind, chain[n - 1:n + 1]
                    kind = self.step(kind, chain[n].name)


def _other_key(a: str, b: str) -> bool:
    """Surely different keys: both start with a text, or with a call, and not the same one."""
    texts = [re.match(r"\"([^\"$%{]+)", key) for key in (a, b)]
    if texts[0] and texts[1]:
        one, two = texts[0].group(1), texts[1].group(1)
        return not one.startswith(two) and not two.startswith(one)
    names = [re.match(r"\w+\(", key) for key in (a, b)]        # key(id) is also in raw(key(id))
    return bool(names[0] and names[1] and names[0].group(0) not in b and names[1].group(0) not in a)


def find(scanner: Any) -> Tuple[List[Hit], List[str]]:
    """(findings, warnings); nothing when the project does not use Redis."""
    if "redis" not in scanner.stores.names:
        return [], []
    sources = [s for s in scanner.sources if scanner.include_tests or not TEST_FILE.search(s.rel)]
    helpers = {m.name for s in sources for m in s.methods if re.search(r"\.\s*expire(?:At)?(?:AndAwait)?\s*\(", m.masked_body)}
    hits, warnings = _cache(scanner, sources)
    for src in sources:
        if REDIS_FILE.search(src.masked):
            hits += _commands(Code(src, scanner.clean[src.rel]), helpers)
    return hits, warnings


def _commands(code: Code, helpers: Set[str]) -> List[Hit]:
    hits: List[Hit] = []
    writes: List[Tuple[int, str, str]] = []           # (token, key or "" when not known, note)
    expires: Set[str] = set()                         # keys that get an expiration; "" is any
    same: Set[str] = set()                            # what is passed to a method that sets one
    scripted = False
    atomic: Set[int] = set()                          # methods with a MULTI
    starts, end = [], 0
    for m in code.src.methods:
        starts.append(code.src.text.find(m.header + m.body, end))
        end = starts[-1] + len(m.header + m.body)

    def hit(rule: str, severity: str, at: int, message: str, fix: str) -> None:
        hits.append(Hit(rule, severity, code.src.rel, code.src.line_at(code.pos[at]), message, fix))

    for kind, chain in code.calls():
        call, args = chain[-1], chain[-1].args or []
        if not kind:
            if call.name in helpers:
                same.update(code.text(a) for a in args)
            continue
        if kind in ("template", "commands"):
            if call.name == "keys" and len(args) == 1:
                hit("RES-REDIS-01", "high", call.at, "KEYS on Redis — it goes through every key of the database, and Redis runs one command at "
                    "a time: every other client waits until it ends", "redis-block")
            elif FLUSH.fullmatch(call.name) and not any("ASYNC" in code.text(a) for a in args):
                hit("RES-REDIS-01", "high", call.at, "FLUSHALL or FLUSHDB on Redis — it deletes everything, so all the reads go to the origin at once; "
                    "before Redis 7.4 every other client also waits until it ends", "redis-block")
        if call.name == "multi":
            atomic.add(bisect_right(starts, code.pos[call.at]))
        scripted = scripted or call.name == "execute" and "RedisScript" in code.src.masked
        # the key of `redis.boundValueOps(k).set(v)` is in the call before; a variable does not tell it
        own = chain[0].args if chain[0].name in ("boundValueOps", "getBucket") else None
        key = code.text(args[0]) if args and kind not in ("bound", "bucket") else code.text(own[0]) if own else ""
        if call.name in EXPIRE:
            expires.add(key)
        elif kind in ("value", "bound") and call.name in ("set", "setIfAbsent"):
            given = len(args) - (2 if kind == "value" else 1)
            offset = given == 1 and call.name == "set" and NUMBER.fullmatch(code.text(args[-1]))
            if given == 0 and call.name == "setIfAbsent":
                writes.append((call.at, key, "lock"))
            elif given == 0 or offset:
                writes.append((call.at, key, "; the number is an offset in the value, not a duration" if offset else ""))
    for at, key, note in writes:
        # with very many keys, comparing them all takes too long: silence
        limited = key in same or len(expires) > 50 or any(not k or not key or not _other_key(k, key) for k in expires)
        if note == "lock":
            if not (limited and bisect_right(starts, code.pos[at]) in atomic):
                hit("RES-REDIS-03", "medium", at, "setIfAbsent without an expiration — if the process dies before it removes the key, the lock or "
                    "mark stays forever; an expire in a separate call leaves the same gap", "redis-lock")
        elif not limited and not scripted:
            hit("RES-REDIS-02", "low", at, "value written to Redis without an expiration — if it is not permanent on purpose, the memory grows until "
                f"Redis evicts other data or refuses writes{note}", "redis-ttl")
    return hits


def _cached(masked: str) -> bool:
    """Whether the file uses the cache of Spring: JPA has a @Cacheable too, for entities."""
    if re.search(r"@CachePut\b|@org\.springframework\.cache\.annotation\.Cache", masked):
        return True
    return bool(re.search(r"@Cacheable\b", masked)) and not JPA_CACHEABLE.search(masked) and \
        bool(SPRING_CACHE.search(masked) or not re.search(r"@Entity\b|\bimport\s+(?:jakarta|javax)\.persistence\.\*", masked))


def _cache(scanner: Any, sources: List[Any]) -> Tuple[List[Hit], List[str]]:
    """@Cacheable kept in Redis with no expiration: one finding for the project."""
    if not any(_cached(s.masked) for s in sources) or \
            any(OTHER_MANAGER.search(s.masked) or TTL_IN_CODE.search(s.masked) or
                "RedisCacheManager" in s.masked and OLD_TTL.search(s.masked) for s in sources):
        return [], []
    entries = scanner.config.entries
    for e in entries.get("spring.cache.redis.timetolive", []):
        value = resolved(e.value)
        if not local_only(e) and (value is None or re.search(r"[1-9]", value)):
            return [], []
    types = [e for e in entries.get("spring.cache.type", []) if not local_only(e)]
    manager = next(((s, m) for s in sources for m in [re.search(r"(?<![\w.])RedisCacheManager\b", s.masked)] if m), None)
    typed = next((e for e in types if (resolved(e.value) or "").lower() == "redis"), None)
    if manager:
        file, line = manager[0].rel, manager[0].line_at(manager[1].start())
    elif typed:
        file, line = typed.file, typed.line
    elif types and all(resolved(e.value) for e in types):
        return [], []                                 # another provider
    else:
        return [], ["Redis cache expiration not verified: the repository does not say where @Cacheable keeps the data; if it is in Redis, "
                    "check that spring.cache.redis.time-to-live or entryTtl is set"]
    return [Hit("RES-REDIS-02", "medium", file, line,
                "cache in Redis without an expiration — by default the entries never expire: old data stays until somebody evicts it, and the "
                "memory grows", "redis-ttl")], []
