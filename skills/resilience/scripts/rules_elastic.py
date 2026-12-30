"""Rules for Elasticsearch: searches that read every term, exact filters on text, forced refresh, bulk errors nobody reads. Used by scan_risks.py.

Calls are read as chains, as in rules_redis.py; a client or a repository counts by its declared type. The type of a field comes from
@Field in the @Document classes the query mentions; when it is not there, the scan says nothing.
Not read: the JSON of @Query, `TermQuery.of(…)`, the query builders of the old client, Criteria kept in a variable, @Mapping files,
inherited and nested fields, `refresh(true)` as a boolean, a bulk response kept in a field, ReactiveElasticsearchClient.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any, Dict, Iterator, List, NamedTuple, Set, Tuple

from error_paths import match_brace
from missing_indexes import derived_methods, interfaces
from rules_redis import NAME, TEST_FILE, Code
from stores import Hit, annotations, document_store, entity_source, repo_key

Key = Tuple[str, str]                                 # (file, name) of a class
Doc = NamedTuple("Doc", [("words", Set[str]), ("stored", Dict[str, str]), ("properties", Dict[str, str])])      # name of the field → its type

CLIENT = re.compile(r"(?:Elasticsearch|OpenSearch)(?:Async)?Client|RestHighLevelClient")
ELASTIC_FILE = re.compile(r"[Ee]lastic|[Oo]pen[Ss]earch")
FORCED = re.compile(r"(?<![=!]=)(?<![=!]= )\b(?:RefreshPolicy\s*\.\s*IMMEDIATE|Refresh\s*\.\s*True)\b")
LEADING = re.compile(r"(?:String\.format\()?\"[*?]")
EVERYTHING = re.compile(r"\"\*+(?::\*)?\"")            # `*` and `*:*` read no terms
LITERAL_NAME = re.compile(r"\"([\w.]+)\"")
ENDS_IN_WILDCARD = re.compile(r"(\w+?)(?:Is)?(?:Containing|Contains|EndingWith|EndsWith)(?:(?:All)?Ignor(?:e|ing)Case)?")
FIELD_NOTE = re.compile(r"@(?:\w+:)?(?:[\w.]+\.)?(MultiField|Field)\b\s*")
OTHER_NOTE = re.compile(r"\s*@[\w.:]+\s*")
PROPERTY = {False: re.compile(r"[\w\s.\[\]?]*?\b(\w+)\s*[;=,)]"), True: re.compile(r"\s*(?:\w+\s+){0,5}?(?:val|var)\s+(\w+)")}
INNER = re.compile(r"\b(?:class|record|enum|interface)\s+\w+[^{};]{0,300}\{")
HARMLESS = {"took", "getTook", "ingestTook", "toString"}      # of a bulk response: they say nothing about the errors
CONTROL = ("if", "for", "while")


def find(scanner: Any) -> Tuple[List[Hit], List[str]]:
    """(findings, warnings); nothing when the project does not use Elasticsearch."""
    if "elasticsearch" not in scanner.stores.names:
        return [], []
    sources = [s for s in scanner.sources if scanner.include_tests or not TEST_FILE.search(s.rel)]
    repos = {key: scanner.repo_entities[key] for key, store in scanner.repo_stores.items() if store == "elasticsearch"}
    docs = {(s.rel, name): _doc(s, name, scanner.clean[s.rel]) for s in sources for name in re.findall(r"\b(?:class|record)\s+(\w+)", s.masked)
            if document_store(s, name) == "elasticsearch" or (s.rel, name) in repos.values()}
    names = {key.split("#")[1] for key in repos}
    # Spring Boot gives the template of the reactive repositories RefreshPolicy.NONE
    reactive = {s.rel for s in sources if re.search(r"\b(?:Reactive|Coroutine|RxJava)\w*Repository\b", s.masked)}
    blocking = {key for key in repos if key.split("#")[0] not in reactive}
    hits: List[Hit] = []
    saves: List[Tuple[Any, int]] = []
    for src in sources:
        hits += _derived(src, repos, docs)
        if ELASTIC_FILE.search(src.masked) or names & set(re.findall(r"\w+", src.masked)):
            code = ElasticCode(src, scanner.clean[src.rel], scanner.sources, repos, docs)
            hits += [*_queries(code), *_bulk(code)]
            saves += _saves(code, blocking)
            hits += [Hit("RES-ES-03", "medium", src.rel, src.line_at(m.start()),
                         "Elasticsearch refresh forced on each write — each one creates a small segment that has to be merged later, so with many "
                         "writes the indexing and the searches get slow", "es-refresh") for m in FORCED.finditer(src.masked)
                     if not src.masked[src.masked.rfind("\n", 0, m.start()) + 1:m.start()].lstrip().startswith("import ")]
    if saves and not any(re.search(r"[rR]efreshPolicy\b", s.masked) for s in sources):
        src, pos = saves[0]
        hits.append(Hit("RES-ES-03", "low", src.rel, src.line_at(pos),
                        "Elasticsearch repository with no refresh policy — Spring Data then refreshes the index on each save, which gets slow with many "
                        "writes" + (f"; {len(saves) - 1} more" if len(saves) > 1 else ""), "es-refresh"))
    return list({(h.rule, h.file, h.line, h.message): h for h in hits}.values()), []


# --------------------------------------------------------------------------- mapping


def _doc(src: Any, name: str, clean: str) -> Doc:
    """The @Field types of a class; "" for one that is not known, or that an exact search can use."""
    at = re.search(r"\b(?:class|record)\s+%s\b" % re.escape(name), src.masked).end()
    spans = []
    while True:                                       # the constructor of a record or a Kotlin class, then the body
        m = re.compile(r"(?:(?!\b(?:class|interface|object|fun)\b)[^({@;])*([({])").match(src.masked, at)
        if not m:
            break
        opener = m.group(1)
        at = match_brace(src.masked, m.end() - 1, opener, ")" if opener == "(" else "}") + 1
        spans.append((m.end(), at - 1))
        if opener == "{":
            break
    doc = Doc({w for a, b in spans for w in re.findall(r"\w+", src.masked[a:b])}, {}, {})
    if "@Mapping" in annotations(src, name):          # the mapping is in a file, and @Field is ignored
        return doc
    for start, end in spans:
        masked, inner = src.masked[:end], INNER.search(src.masked, start, end)
        while inner:
            close = match_brace(masked, inner.end() - 1) + 1
            masked = masked[:inner.start()] + " " * (close - inner.start()) + masked[close:]
            inner = INNER.search(masked, close)
        note = FIELD_NOTE.search(masked, start)
        while note:
            at = match_brace(masked, note.end(), "(", ")") + 1 if masked[note.end():note.end() + 1] == "(" else note.end()
            _field(doc, src.kotlin, note.group(1), clean[note.end():at], masked, at)
            note = FIELD_NOTE.search(masked, max(at, note.end()))
    return doc


def _field(doc: Doc, kotlin: bool, note: str, args: str, masked: str, at: int) -> None:
    if note == "MultiField":                          # the name without a suffix is the main field
        main = re.search(r"\bField\s*(?=\()", args)
        args = args[main.end():match_brace(args, main.end(), "(", ")") + 1] if main else ""
    other = OTHER_NOTE.match(masked, at)
    while other:
        at = match_brace(masked, other.end(), "(", ")") + 1 if masked[other.end():other.end() + 1] == "(" else other.end()
        other = OTHER_NOTE.match(masked, at)
    rest = masked[at:at + 300]
    for _ in range(3):
        rest = re.sub(r"<[^<>]*>", " ", rest)
    prop = PROPERTY[kotlin].match(rest)
    if prop:
        kind = re.search(r"\btype\s*=\s*(?:\w+\.)*(\w+)", args)
        exact = re.search(r"\bfielddata\s*=\s*true|\banalyzer\s*=\s*\"[^\"]*keyword", args, re.I)
        stored = re.search(r"(?:^\(|\b(?:name|value)\s*=)\s*\"([\w.]+)\"", args)
        doc.properties[prop.group(1)] = doc.stored[stored.group(1) if stored else prop.group(1)] = kind.group(1) if kind and not exact else ""


def _derived(src: Any, repos: Dict[str, Key], docs: Dict[Key, Doc]) -> Iterator[Hit]:
    """`findByNameContaining` searches `*value*`, and `OrderByName` sorts by the field as it is mapped."""
    for interface, start, end in interfaces(src):
        key = repo_key(src, interface)
        if key not in repos:
            continue
        doc = docs.get(repos[key])
        kind = lambda name: doc.properties.get(name[:1].lower() + name[1:], "") if doc else ""  # noqa: E731
        for criteria, pos, before in derived_methods(src, start, end):
            if "Query" in before:
                continue
            filters, _, order = criteria.partition("OrderBy")
            for part in re.split(r"(?:And|Or)(?=[A-Z])", filters):
                m = ENDS_IN_WILDCARD.fullmatch(part)
                if m and not m.group(1).endswith("Not") and kind(m.group(1)) != "Wildcard":
                    yield _wildcard(src, pos)
                    break
            for name in re.findall(r"([A-Z]\w*?)(?:(?:Asc|Desc)(?=[A-Z]|$)|$)", order):
                if kind(name) == "Text":
                    yield _on_text(src, pos, name[:1].lower() + name[1:])


def _wildcard(src: Any, pos: int) -> Hit:
    return Hit("RES-ES-01", "medium", src.rel, src.line_at(pos),
               "Elasticsearch search that starts with a wildcard — it compares the pattern with every term of the field, so it gets slower as the index "
               "grows and takes the CPU of the other searches", "es-wildcard")


def _on_text(src: Any, pos: int, field: str) -> Hit:
    return Hit("RES-ES-02", "medium", src.rel, src.line_at(pos),
               f"exact filter or sort on a text field of Elasticsearch: {field} — the text is stored as separate words, in lower case: an exact filter "
               "misses documents without an error, and a sort or an aggregation fails", "es-text")


# --------------------------------------------------------------------------- code


class ElasticCode(Code):
    """One file as tokens; the kind of a variable is "client" or the key of its repository."""

    def __init__(self, src: Any, clean: str, sources: List[Any], repos: Dict[str, Key], docs: Dict[Key, Doc]) -> None:
        self.src, self.sources, self.repos, self.docs = src, sources, repos, docs
        self.names, self.types = {key.split("#")[1] for key in repos}, {}
        super().__init__(src, clean)
        self.opener = {c: o for o, c in self.close.items()}
        self.block: List[int] = []                    # the innermost "{" around each token, or -1
        around = [-1]
        for i, t in enumerate(self.tok):
            if t == "}" and i in self.opener and len(around) > 1:
                around.pop()
            self.block.append(around[-1])
            if t == "{" and i in self.close:
                around.append(i)
        self.bodies = set(self._bodies())
        self.where: Dict[str, List[int]] = {}
        for i, t in enumerate(self.tok):
            self.where.setdefault(t, []).append(i)
        near = {name for _, name in docs} & set(self.where)
        self.mentioned = self._documents(near)
        self.of_method: Dict[int, List[Doc]] = {}
        self.unread: Dict[Tuple[str, int], bool] = {}

    def kind_of_type(self, name: str) -> str:         # type: ignore[override]
        if name not in self.types:
            kind = ""
            if CLIENT.fullmatch(name):                # a class of the project may have the same name
                kind = "" if entity_source(self.src, name, self.sources, "class|interface|object") else "client"
            elif name in self.names:
                owner = entity_source(self.src, name, self.sources, "interface")
                key = repo_key(owner, name) if owner else ""
                kind = key if key in self.repos else ""
            self.types[name] = kind
        return self.types[name]

    @staticmethod
    def step(kind: str, name: str) -> str:
        return ""

    def _bodies(self) -> Iterator[int]:
        """The "{" of each method."""
        for o, c in self.close.items():
            i = c + 1
            if self.tok[o] != "(":
                continue
            if self.src.kotlin:
                if "fun" not in self.tok[max(0, o - 8):o]:
                    continue
                while i < c + 40 and self.tok[i] not in ("{", "=", "}", "fun", ""):
                    i += 1
            else:
                if not NAME.match(self.tok[o - 1]) or self.tok[o - 1] in CONTROL + ("switch", "catch", "synchronized", "try") or \
                        self.tok[o - 2] in ("new", "."):
                    continue
                while self.tok[i] == "throws" or i > c + 1 and i < c + 40 and (NAME.match(self.tok[i]) or self.tok[i] in (",", ".")):
                    i += 1
            if self.tok[i] == "{":
                yield i

    def method(self, i: int) -> int:
        """The "{" of the method around a token, or -1."""
        at = self.block[i]
        for _ in range(100):
            if at < 0 or at in self.bodies:
                return at
            at = self.block[at]
        return -1

    def _documents(self, names: Set[str]) -> List[Doc]:
        owners = [(entity_source(self.src, name, self.sources), name) for name in sorted(names)]
        return [self.docs[o.rel, name] for o, name in owners if o and (o.rel, name) in self.docs]

    def documents(self, i: int) -> List[Doc]:
        """Of the classes the method names (`Product.class`); when it names none, of the ones in the file."""
        body = self.method(i)
        if body not in self.of_method:
            text = self.src.masked[self.pos[body]:self.pos[self.close[body]]] if body in self.close else ""
            names = set(re.findall(r"\b([A-Z]\w*)\s*(?:\.|::)\s*class\b", text))
            self.of_method[body] = self._documents(names) if names else self.mentioned
        return self.of_method[body]

    def kinds_of(self, field: str, docs: List[Doc], stored: bool = True) -> Set[str]:
        out = {(d.stored if stored else d.properties).get(field) for d in docs}
        # a document with the field and without @Field: its type is not known
        unknown = any(field not in d.properties and field not in d.stored and field in d.words for d in docs)
        return {k for k in out if k is not None} | ({""} if unknown else set())

    def inside(self, args: List[Tuple[int, int]], names: Tuple[str, ...]) -> Iterator[Tuple[int, str]]:
        """(token, first argument) of the calls `.name(…)` inside the arguments."""
        for start, end in args:
            for i in range(start, min(end, start + 200)):
                if self.tok[i] in names and self.tok[i - 1] == "." and self.tok[i + 1] == "(" and i + 1 in self.close:
                    given = self.split(i + 1)
                    if given:
                        yield i, self.text(given[0])


def _queries(code: ElasticCode) -> Iterator[Hit]:
    def for_wildcards(field: str, at: int) -> bool:
        return "Wildcard" in code.kinds_of(field, code.documents(at) or list(code.docs.values()))

    for kind, chain in code.calls():
        call, args = chain[-1], chain[-1].args or []
        fields = [m.group(1) for _, text in code.inside(args, ("field", "fields")) for m in [LITERAL_NAME.fullmatch(text)] if m]
        if call.name in ("wildcard", "queryString"):
            values = [text for _, text in code.inside(args, ("query",) if call.name == "queryString" else ("value", "wildcard"))]
            if any(LEADING.match(v) and not EVERYTHING.fullmatch(v) for v in values) and not any(for_wildcards(f, call.at) for f in fields):
                yield _wildcard(code.src, code.pos[call.at])
        elif call.name in ("term", "terms", "sort", "withSort"):
            for field in fields:
                if code.kinds_of(field, code.documents(call.at)) == {"Text"}:
                    yield _on_text(code.src, code.pos[call.at], field)
        if call.name in ("sort", "withSort") or kind in code.repos:              # Sort.by(…) has the names of the properties
            entity = code.docs.get(code.repos[kind]) if kind in code.repos else None
            for at, _ in code.inside(args, ("by",)):
                if code.tok[at - 2] == "Sort":
                    text = code.clean[code.pos[at]:code.pos[code.close[at + 1]]]
                    for field in LITERAL_NAME.findall(text):
                        if code.kinds_of(field, [entity] if entity else code.documents(at), stored=False) == {"Text"}:
                            yield _on_text(code.src, code.pos[at], field)
    if "data.elasticsearch" in code.src.masked:
        for i in code.where.get("Criteria", []):
            field = ""
            for call in code.chain(i) if code.tok[i - 1] != "." else ():
                if call.name in ("Criteria", "where", "and", "or") and call.args:
                    field = code.text(call.args[0]).strip('"')
                elif call.name in ("contains", "endsWith") and call.args and field and not for_wildcards(field, i):
                    yield _wildcard(code.src, code.pos[call.at])


def _saves(code: ElasticCode, blocking: Set[str]) -> List[Tuple[Any, int]]:
    """Writes of a repository without a policy of their own."""
    found = [chain[-1].at for kind, chain in code.calls() if chain[-1].name in ("save", "saveAll") and len(chain[-1].args or []) == 1 and
             kind in blocking]
    found += [i for name in ("save", "saveAll") for i in code.where.get(name, []) if code.tok[i - 2:i] == [":", ":"] and
              len(code.kinds.get(code.tok[i - 3], ())) == 1 and code.kinds[code.tok[i - 3]] <= blocking]      # all.forEach(repo::save)
    return [(code.src, code.pos[i]) for i in sorted(found)]


# --------------------------------------------------------------------------- bulk


def _bulk(code: ElasticCode) -> Iterator[Hit]:
    for at in code.where.get("bulk", []):
        start = at - 2                                # client.bulk( or this.client.bulk(
        if code.tok[at - 1] != "." or code.tok[at + 1] != "(" or at + 1 not in code.close or code.kinds.get(code.tok[start]) != {"client"}:
            continue
        if code.tok[start - 1] == ".":
            start -= 2
            if code.tok[start] != "this" or code.tok[start - 1] == ".":
                continue
        end = code.close[at + 1] + 1
        if _discarded(code, start, end) or _never_read(code, start, end):
            yield Hit("RES-ES-04", "high", code.src.rel, code.src.line_at(code.pos[at]),
                      "Elasticsearch bulk whose errors nobody reads — the call succeeds even when some documents were refused, and they are lost "
                      "without a trace", "es-bulk")


def _new_line(code: ElasticCode, i: int) -> bool:
    """Whether the token starts a line that does not continue the one before."""
    return "\n" in code.src.masked[code.pos[i - 1]:code.pos[i]] and code.tok[i] not in (".", "?", ":", "!", "&", "|", "+", "-", "=", "else")


def _discarded(code: ElasticCode, start: int, end: int) -> bool:
    """Whether the expression is a statement: nobody gets its value."""
    tok = code.tok
    for _ in range(100):
        before = tok[start - 1]
        control = before == ")" and tok[code.opener.get(start - 1, 0) - 1] in CONTROL       # if (…) client.bulk(r)
        if not code.src.kotlin:
            return tok[end] == ";" and (before in ("{", "}", ";", "else") or control)
        if before not in ("{", "}", ";") and not (
                _new_line(code, start) and not control and before not in ("return", "throw", "in", "is", "as", "else") and re.match(r"[\w)\]\"]", before)):
            return False
        if tok[end] != "}":
            return tok[end] == ";" or _new_line(code, end)
        block = code.opener.get(end, -1)              # the last one of a block: its value, except in a method or a loop
        if block in code.bodies:
            return True
        word = code.opener.get(block - 1, 0) - 1 if tok[block - 1] == ")" else -1
        if word < 0 or tok[word] != "if":
            return word >= 0 and tok[word] in CONTROL
        start, end = word, end + 1
    return False


def _never_read(code: ElasticCode, start: int, end: int) -> bool:
    """`var x = client.bulk(r);` in a method that declares x and does nothing with it, or reads only the time."""
    tok, name = code.tok, code.tok[start - 2]
    body = code.method(start)
    if tok[start - 1] != "=" or not NAME.match(name) or body < 0 or not (tok[end] in (";", "}") or code.src.kotlin and _new_line(code, end)):
        return False
    if (name, body) not in code.unread:
        code.unread[name, body] = _unread(code, name, body)
    return code.unread[name, body]


def _unread(code: ElasticCode, name: str, body: int) -> bool:
    tok, places, declared = code.tok, code.where[name], False
    for i in places[bisect_left(places, body):bisect_left(places, code.close[body])]:
        before, after = tok[i - 1], i + 1
        while tok[after] in ("?", "!"):
            after += 1
        if tok[after] == "." and before != "." and tok[after + 1] in HARMLESS:
            continue
        if tok[after] not in ("=", ";", ":") or before in ("return", ".", "=", ":", "?") or tok[after + 1] == "=":
            return False
        declared = declared or before != "return" and bool(NAME.match(before) or before in (">", "]"))
    return declared
