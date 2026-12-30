"""Rules for MongoDB: filters without an index, indexes that nobody creates, no operation timeout. Used by scan_risks.py.

Indexes: annotations of the document (they create something only with auto-index-creation), indexOps(...).ensureIndex/createIndex and the
driver's createIndex in Java/Kotlin, and the .js migrations. Filters: derived methods and @Query of the MongoDB repositories, and
Criteria passed to a MongoTemplate. Field names are the stored ones (@Field), nested ones with the path (address.city).

A filter whose collection, fields or criteria cannot be read gives nothing. An index whose collection or keys cannot be read turns the
filters it could serve into "not verified". Not read: aggregations, Filters of the driver, Querydsl, indexes created by shell scripts
that are not .js or by Liquibase, the predicate of a partial index.
"""
from __future__ import annotations

import os
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from missing_indexes import FEW_VALUES, Entity, Table, derived_filters, derived_methods, interfaces, snake
from stores import Hit, annotations, document_store, entity_source, repo_key, resolved

Span = Tuple[int, int]
Branches = Optional[List[Tuple[str, ...]]]            # fields of each Or branch; None: not known
MAX_BRANCHES, MAX_DEPTH, MAX_FIELDS = 64, 25, 1500

SPACE, WORD = re.compile(r"\s*"), re.compile(r"`?([A-Za-z_$][\w$]*)`?")
GENERIC = re.compile(r"<([\w\s.,?*<>]{0,200})>(?=\s{0,50}\()")
CLASS_HEADER = re.compile(r"\b(?:class|interface|enum|record)\s+\w|\bobject\b\s*(?:\w+\s*)?(?::|$)")
UNDO = re.compile(r"\b(?:down|rollback\w*|undo\w*|revert\w*)\b|@Rollback", re.I)
MODIFIER = re.compile(r"(?:private|protected|public|final|static|transient|volatile|override|lateinit|open|internal|const|abstract)\b")
COLLECTION_OF = re.compile(r"(?:[\w.]*(?:List|Set|Collection|Iterable|Array))\s*<\s*(?:out\s+|\?\s*extends\s+)?([\w.]+)\s*\??\s*>|([\w.]+)\s*\[\s*\]")
CLASS_REF = re.compile(r"\s*([\w.]+)\s*(?:\.\s*class|::\s*class(?:\s*\.\s*java)?)\s*")
PROPERTY_REF = re.compile(r"\s*\(?\s*[\w.]+::\w+(?:\s*/\s*[\w.]+::\w+)*")
TEMPLATE = re.compile(r"(?:Reactive)?Mongo(?:Template|Operations)$")
OTHER_STORE = re.compile(r"\bspringframework\.data\.(?:r2dbc|relational|elasticsearch|cassandra|couchbase)\b")
OPERATION = re.compile(r"\.\s*(find|findOne|exists|count|exactCount|remove|updateFirst|updateMulti|upsert|findAndModify|findAndReplace|findAndRemove|"
                       r"findAllAndRemove|findDistinct|stream|replace|scroll|query|update)\b(?=\s*[<(])")
OPERATION_NAME = {"find", "findOne", "exists", "count", "exactCount", "remove", "stream", "scroll", "matching", "Query", "query"}
CREATE = re.compile(r"\b(ensureIndex|createIndex|createIndexes|dropIndex|runCommand)\b(?=\s*\()")

USABLE = {"is", "isEqualTo", "in", "inValues", "gt", "gte", "lt", "lte", "all", "isNull", "isNullValue"}
UNUSABLE = {"ne", "nin", "exists", "size", "type", "mod", "near", "nearSphere", "within", "intersects", "maxDistance", "minDistance", "bits",
            "norOperator", "alike"}
NOT_A_FILTER = {"with", "limit", "skip", "fields", "include", "exclude", "withHint", "collation", "maxTime", "maxTimeMsec", "noCursorTimeout",
                "allowDiskUse", "diskUse", "cursorBatchSize", "comment", "allowSecondaryReads", "withReadPreference", "withReadConcern"}
# In a derived method these compare with a pattern nobody can see, or need no value: an index does not help.
DERIVED_UNUSABLE = re.compile(r"(?:IsLike|Like|MatchesRegex|Regex|Exists)(?=(?:IgnoreCase|IgnoringCase)?(?:(?:And|Or)[A-Z]|OrderBy|$))")
JSON_USABLE = {"$eq", "$in", "$gt", "$gte", "$lt", "$lte", "$all"}
NOT_FOR_FILTERS = {"text", "2d", "2dsphere", "geoHaystack"}
SERVES_NOTHING = ("",)
TIMEOUT_OPTION = r"[?&;]%s=(\$\{[^}]*\}|[^&;]*)"
MONGO_URI = re.compile(r"mongodb(?:\+srv)?://")


# --------------------------------------------------------------------------- reading code


class Call(NamedTuple):
    name: str                                         # "[]" for an index: db["orders"]
    args: Optional[Span]                              # None: a plain name
    generic: str = ""


class Code:
    """A file without comments, with its brackets paired in a single pass: malformed code does not make the scan slow."""

    def __init__(self, src: Any, text: str) -> None:
        self.src, self.text, self.masked = src, text, src.masked
        self.close: Dict[int, int] = {}
        self.open: Dict[int, int] = {}
        self.blocks: List[int] = []                   # position of each `{`
        self.parent: Dict[int, Optional[int]] = {}
        self.header: Dict[int, str] = {}
        self.function: Dict[int, Optional[int]] = {}  # block → block of the method it is in; None: directly in a class
        stack: List[Tuple[str, int]] = []
        waiting = {"(": 0, "[": 0, "{": 0}
        braces: List[int] = []
        last = 0
        for m in re.finditer(r"[(){}\[\];]", self.masked):
            ch, pos = m.group(0), m.start()
            if ch in waiting:
                if ch == "{":
                    parent = braces[-1] if braces else None
                    self.blocks.append(pos)
                    self.parent[pos], self.header[pos] = parent, self.masked[last:pos]
                    if CLASS_HEADER.search(self.header[pos]):
                        self.function[pos] = None
                    else:
                        self.function[pos] = self.function.get(parent) if parent is not None and self.function.get(parent) is not None else pos
                    braces.append(pos)
                stack.append((ch, pos))
                waiting[ch] += 1
            elif ch != ";":
                opener = {")": "(", "]": "[", "}": "{"}[ch]
                while waiting[opener]:
                    top, at = stack.pop()
                    waiting[top] -= 1
                    if top == "{":
                        braces.pop()
                    if top == opener:
                        self.close[at], self.open[pos] = pos, at
                        break
            if ch in ";{}":
                last = pos + 1

    def skip(self, i: int) -> int:
        return SPACE.match(self.masked, i).end()      # type: ignore[union-attr]

    def at(self, i: int, text: str) -> bool:
        return self.masked.startswith(text, i)

    def block(self, pos: int) -> Optional[int]:
        """The innermost `{` around `pos`."""
        i = bisect_right(self.blocks, pos - 1) - 1
        block = self.blocks[i] if i >= 0 else None
        while block is not None and self.close.get(block, len(self.masked)) < pos:
            block = self.parent[block]
        return block

    def method(self, pos: int) -> Optional[int]:
        block = self.block(pos)
        return self.function[block] if block is not None else None

    def undoes(self, pos: int) -> bool:
        """Inside the rollback of a migration."""
        block = self.block(pos)
        while block is not None:
            if UNDO.search(self.header[block]):
                return True
            block = self.parent[block]
        return False

    def split(self, span: Span, sep: str = ",") -> List[Span]:
        out, (start, end) = [], span
        i, rx = start, re.compile(r"[(\[{%s]" % re.escape(sep))
        while True:
            m = rx.search(self.masked, i, end)
            if not m:
                break
            if m.group(0) == sep:
                out.append((start, m.start()))
                start = i = m.end()
            else:
                i = self.close.get(m.start(), m.start()) + 1
        return [s for s in out + [(start, end)] if self.text[s[0]:s[1]].strip()]

    def chain(self, start: int, end: int) -> Tuple[List[Call], int]:
        """`a.b(x).c<T>(y)` → its elements, and where it ends."""
        calls: List[Call] = []
        i = self.skip(start)
        if re.compile(r"(?:new|await)\s").match(self.masked, i):
            i = self.skip(i + (3 if self.at(i, "new") else 5))
        while i < end:
            word = WORD.match(self.masked, i, end)
            if not word:
                break
            i, generic, args = self.skip(word.end()), "", None
            g = GENERIC.match(self.masked, i, end)
            if g:
                generic, i = g.group(1), self.skip(g.end())
            if self.at(i, "(") and self.close.get(i, end) < end:
                args, i = (i + 1, self.close[i]), self.skip(self.close[i] + 1)
            calls.append(Call(word.group(1), args, generic))
            if self.at(i, "[") and self.close.get(i, end) < end:
                calls.append(Call("[]", (i + 1, self.close[i])))
                i = self.skip(self.close[i] + 1)
            step = next((s for s in ("?.", "!!.", ".") if self.at(i, s)), None)
            if not step or i >= end:
                break
            i = self.skip(i + len(step))
        return calls, min(i, end)

    def chain_start(self, dot: int) -> int:
        """Start of the expression that ends right before the `.` at `dot`."""
        i = start = dot
        while True:
            i = self._back(i)
            if self.masked[i - 1:i] in ("?", "!"):
                i = self._back(i - (2 if self.masked[i - 1:i] == "!" else 1))
            while self.masked[i - 1:i] in (")", "]") and i - 1 in self.open:
                i = self._back(self.open[i - 1])
            if self.masked[i - 1:i] == ">":
                i = max(self.masked.rfind("<", max(0, i - 200), i), 0)
            begin = i
            while begin > 0 and (self.masked[begin - 1].isalnum() or self.masked[begin - 1] in "_$`"):
                begin -= 1
            if begin == i:
                return start
            start, i = begin, self._back(begin)
            if self.masked[i - 1:i] != ".":
                return start
            i -= 1

    def _back(self, i: int) -> int:
        while i > 0 and self.masked[i - 1].isspace():
            i -= 1
        return i

    def value_after(self, start: int) -> Span:
        """The expression assigned at `start`. Kotlin and JavaScript end it at the line, unless the next one goes on."""
        i, by_line = start, not self.src.rel.endswith(".java")
        rx = re.compile(r"[(\[{;})\]\n]" if by_line else r"[(\[{;})\]]")
        while True:
            m = rx.search(self.masked, i)
            if not m:
                return start, len(self.masked)
            if m.group(0) in "([{":
                i = self.close.get(m.start(), m.start()) + 1
            elif m.group(0) == "\n":
                i = self.skip(m.start())
                before = self._back(m.start())
                if not (self.at(i, ".") or self.at(i, "?.") or self.masked[before - 1:before] in tuple("=,+(")):
                    return start, m.start()
            else:
                return start, m.start()

    def assigned(self, name: str, start: int, end: int) -> List[int]:
        """Where a value is given to `name`: position right after each `=`."""
        rx = re.compile(r"(?<![\w.$])%s\b\s*(?::\s*[\w.<>?]+\s*)?=(?!=)" % re.escape(name))
        return [m.end() for m in rx.finditer(self.masked, start, end)]


# --------------------------------------------------------------------------- MongoDB's JSON

# A node: ("{", [(key, node)]), ("[", [node]), ("s", text) or ("r", anything else, as written).


def parse_json(text: str) -> Optional[Tuple[str, Any]]:
    """What the shell and @Query accept: keys with or without quotes, any expression as a value. None when malformed."""
    def value(i: int, depth: int) -> Tuple[Tuple[str, Any], int]:
        i = SPACE.match(text, i).end()                # type: ignore[union-attr]
        if depth > MAX_DEPTH:
            raise ValueError
        ch = text[i:i + 1]
        if ch in ("{", "["):
            items: List[Any] = []
            i = SPACE.match(text, i + 1).end()        # type: ignore[union-attr]
            while text[i:i + 1] != ("}" if ch == "{" else "]"):
                if ch == "{":
                    key = KEY.match(text, i)
                    if not key:
                        raise ValueError
                    node, i = value(key.end(), depth + 1)
                    items.append((key.group(1) or key.group(2) or key.group(3) or "", node))
                else:
                    node, i = value(i, depth + 1)
                    items.append(node)
                i = SPACE.match(text, i).end()        # type: ignore[union-attr]
                if text[i:i + 1] == ",":
                    i = SPACE.match(text, i + 1).end()      # type: ignore[union-attr]
                elif text[i:i + 1] not in ("}", "]"):
                    raise ValueError
            return (ch, items), i + 1
        start, nested, quote = i, 0, ""
        while i < len(text):
            c = text[i]
            if quote:
                i += c == "\\"
                quote = "" if c == quote else quote
            elif c in "\"'`":
                quote = c
            elif c in "([{":
                nested += 1
            elif c in ")]}" and nested:
                nested -= 1
            elif c in ",)]}" and not nested:
                break
            i += 1
        raw = text[start:i].strip()
        if not raw or quote:
            raise ValueError
        quoted = len(raw) > 1 and raw[0] in "\"'`" and raw.find(raw[0], 1) == len(raw) - 1
        return (("s", raw[1:-1]) if quoted else ("r", raw)), i

    try:
        node, end = value(0, 0)
    except ValueError:
        return None
    return node if not text[end:].strip(" \t\r\n;") else None


KEY = re.compile(r"(?:\"([^\"\n]*)\"|'([^'\n]*)'|([\w$.*-]+))\s*:")


def both(parts: List[Branches]) -> Branches:
    """Criteria joined by And: every combination of their Or branches."""
    out: List[Tuple[str, ...]] = [()]
    for part in parts:
        if part is None or len(out) * len(part) > MAX_BRANCHES:
            return None
        out = [a + b for a in out for b in part]
    return out


def either(parts: List[Branches]) -> Branches:
    return [b for p in parts for b in p or []] if parts and all(p is not None for p in parts) else None


def anchored(pattern: str) -> bool:
    return pattern.startswith("^")


def json_filter(node: Optional[Tuple[str, Any]], prefix: str = "") -> Branches:
    if not node or node[0] != "{":
        return None
    parts: List[Branches] = [[()]]
    for key, (kind, value) in node[1]:
        if key in ("$and", "$or"):
            if kind != "[":
                return None
            branches = [json_filter(item, prefix) for item in value]
            parts.append(both(branches) if key == "$and" else either(branches))
        elif key.startswith("$"):
            continue                                  # $text, $expr, $nor: not an ordinary index
        elif not re.fullmatch(r"[\w.$-]+", key):
            return None                               # the name comes from a parameter
        elif kind == "{" and value and value[0][0].startswith("$"):
            operators = dict(value)
            inner = operators.get("$elemMatch")
            if inner and inner[0] == "{" and inner[1] and not inner[1][0][0].startswith("$"):
                parts.append(json_filter(inner, f"{prefix}{key}."))
            elif JSON_USABLE & set(operators) or inner or "$options" not in operators and anchored(str(operators.get("$regex", ("", ""))[1])):
                parts.append([(prefix + key,)])
        elif kind != "r" or not value.startswith("/") or anchored(value[1:]) and not re.search(r"/\w*i\w*$", value):
            parts.append([(prefix + key,)])
    return both(parts)


def json_keys(node: Optional[Tuple[str, Any]]) -> Optional[Tuple[str, ...]]:
    """Keys of `{ email: 1, status: -1 }`."""
    if not node or node[0] != "{" or not node[1]:
        return None
    kind, value = node[1][0][1]
    return SERVES_NOTHING if kind == "s" and value in NOT_FOR_FILTERS else tuple(key for key, _ in node[1])


# --------------------------------------------------------------------------- documents and indexes


@dataclass
class Index:
    collection: Optional[str]                         # None: not known
    keys: Optional[Tuple[str, ...]]                   # None: not known; SERVES_NOTHING: text and geo
    name: str = ""
    file: str = ""
    line: int = 0
    notes: str = ""

    def serves(self, columns: Tuple[str, ...]) -> bool:
        first = self.keys[0] if self.keys else ""
        return first in columns if not first.endswith("$**") else any(c.startswith(first[:-3]) for c in columns)

    def named(self, name: str) -> bool:
        default = "_".join(re.escape(k) + r"_(?:-?1|hashed|text|2dsphere)" for k in self.keys or ())
        return name == self.name or bool(not self.name and default and re.fullmatch(default, name))


@dataclass
class Doc:
    """A class stored in MongoDB."""
    src: Any
    name: str
    entity: Entity                                    # property path → stored path; `addressCity` too, as derived methods write it
    collection: Optional[str] = None                  # None: comes from an expression
    mapped: bool = False                              # has @Document: without it Spring creates no index for the class
    abstract: bool = False
    open: Set[str] = field(default_factory=set)       # properties whose type is not in the project: Map, String
    indexes: List[Index] = field(default_factory=list)       # what the annotations declare

    @property
    def label(self) -> str:
        return self.collection or self.name

    def path(self, written: str) -> Optional[str]:
        """Stored path of what a query calls `items.0.sku`; None when it is not in the class."""
        known = self.entity.fields
        written = re.sub(r"\.(?:\d+|\$(?:\[\w*\])?)(?=\.|$)", "", written)
        if written in known:
            return known[written]
        if written in ("id", "_id"):
            return "_id"
        if written in known.values():
            return written
        head = written
        while "." in head:
            head = head.rpartition(".")[0]
            prop = head if head in known else next((p for p, stored in known.items() if stored == head), None)
            if prop:
                rest = written[len(head):]
                return known[prop] + rest if prop in self.open or rest == ".$id" else None
        return None


class Reader:
    """Documents, indexes and filters of the project."""

    def __init__(self, scanner: Any, naming: Any) -> None:
        self.scanner, self.naming = scanner, naming
        self.codes = {src.rel: Code(src, scanner.clean[src.rel]) for src in scanner.sources}
        self.docs: Dict[Tuple[str, str], Doc] = {}
        self.all_resolved = False                     # resolveIndexFor(...) with a class that is not known
        self.resolved: Set[Tuple[str, str]] = set()   # documents whose annotations the code turns into indexes

    # ---- values
    def text(self, code: Code, span: Span, depth: int = 0) -> Optional[str]:
        """The string an expression is worth: literals and constants, joined or not."""
        out = []
        for a, b in code.split(span, "+"):
            piece = code.text[a:b].strip()
            literal = re.fullmatch(r"\"\"\"(.*?)\"\"\"(?:\s*\.\s*trim\w*\(\))?|\"((?:\\.|[^\"\\\n])*)\"|'((?:\\.|[^'\\\n])*)'|`([^`]*)`", piece, re.S)
            if literal:
                value = next(g for g in literal.groups() if g is not None)
                value = value.replace("${'$'}", "$") if code.src.kotlin else value
                if code.src.kotlin and re.search(r"(?<!\\)\$[{A-Za-z]", value) and not re.search(r"\$(?:or|and|\w+)\b\s*['\"]?\s*:", value):
                    return None                       # a template
                if literal.group(4) and "${" in value:
                    return None
                out.append(re.sub(r"\\(.)", lambda m: " " if m.group(1) in "nrt" else m.group(1), value, flags=re.S))
                continue
            constant = self.constant(code, a, piece, depth) if depth < 5 and re.fullmatch(r"[\w.]+", piece) else None
            if constant is None:
                return None
            out.append(constant)
        return "".join(out) if out else None

    def constant(self, code: Code, pos: int, name: str, depth: int) -> Optional[str]:
        qualifier, _, simple = name.rpartition(".")
        sources = self.scanner.sources
        if not qualifier:
            block = code.method(pos)
            if block is not None:
                local = code.assigned(simple, block, pos)
                if local:
                    return self.text(code, code.value_after(local[-1]), depth + 1)
                if re.search(r"\b%s\b" % re.escape(simple), code.header[block]):
                    return None                       # a parameter
            imported = re.search(r"\bimport\s+(?:static\s+)?([\w.]+)\.%s\b" % re.escape(simple), code.masked)
            if imported:
                qualifier = imported.group(1)
        if qualifier:
            owner = entity_source(code.src, qualifier, sources, "class|record|interface|object|enum")
            if not owner:
                return None
            code = self.codes[owner.rel]
        values = {self.text(code, code.value_after(p), depth + 1) for p in code.assigned(simple, 0, len(code.masked)) if code.method(p) is None}
        return values.pop() if len(values) == 1 else None

    def field(self, code: Code, span: Span) -> Optional[str]:
        """A field name: text, or `Order::address / Address::city`."""
        if PROPERTY_REF.match(code.masked, span[0], span[1]):
            return ".".join(re.findall(r"::(\w+)", code.masked[span[0]:span[1]]))
        return self.text(code, span)

    def class_ref(self, code: Code, span: Span) -> Optional[str]:
        m = CLASS_REF.fullmatch(code.masked, span[0], span[1])
        return m.group(1) if m else None

    # ---- documents
    def doc(self, src: Any, name: str) -> Optional[Doc]:
        """The document that `src` calls `name`."""
        owner = entity_source(src, name, self.scanner.sources)
        if not owner:
            return None
        key = (owner.rel, name.split(".")[-1])
        if key not in self.docs:
            doc = self.docs[key] = Doc(owner, key[1], Entity(key[1], {}, set(), Table(), self.naming))
            self._fill(doc, owner, key[1], "", "", (key,))
            self._collection(doc)
            for prop, stored in list(doc.entity.fields.items()):
                if "." in prop:                       # findByAddressCity, findByAddress_City
                    first, *rest = prop.split(".")
                    doc.entity.fields.setdefault(first + "".join(p[:1].upper() + p[1:] for p in rest), stored)
                    doc.entity.fields.setdefault("_".join([first] + [p[:1].upper() + p[1:] for p in rest]), stored)
            for index in doc.indexes:                 # Spring translates the properties of a compound index too
                index.collection = doc.collection
                index.keys = index.keys and (index.keys if index.keys == SERVES_NOTHING else tuple(doc.path(k) or k for k in index.keys))
        return self.docs[key]

    def _family(self, src: Any, name: str) -> Iterator[Tuple[Code, str, Optional[Span], Optional[Span], Span]]:
        """(file, class, constructor, body, annotations) of the class and of the ones it extends, in the project."""
        seen: Set[Tuple[str, str]] = set()
        while src and (src.rel, name) not in seen:
            seen.add((src.rel, name))
            code = self.codes[src.rel]
            m = re.search(r"\b(?:class|record)\s+%s\b" % re.escape(name), code.masked)
            if not m:
                return
            i = code.skip(m.end())
            if code.at(i, "<"):
                i = code.skip(code.masked.find(">", i) + 1 or len(code.masked))
            constructor = re.compile(r"(?:[\w@]+\s+){0,3}constructor\s*(?=\()").match(code.masked, i)
            i = constructor.end() if constructor else i
            params = body = None
            if code.at(i, "(") and i in code.close:
                params, i = (i + 1, code.close[i]), code.skip(code.close[i] + 1)
            parent = ""
            if src.kotlin:
                while code.at(i, ":") or code.at(i, ","):
                    calls, i = code.chain(i + 1, len(code.masked))
                    if calls and calls[-1].args:
                        parent = ".".join(c.name for c in calls)
                    if code.at(i, "<"):
                        i = code.skip(code.masked.find(">", i) + 1 or len(code.masked))
                brace = i if code.at(i, "{") else -1
            else:
                brace = code.masked.find("{", i)
                extends = re.search(r"\bextends\s+([\w.]+)", code.masked[i:brace]) if brace >= 0 else None
                parent = extends.group(1) if extends else ""
            if brace in code.close:
                body = (brace + 1, code.close[brace])
            yield code, name, params, body, (m.start() - len(annotations(src, name)), m.start())
            src, name = (entity_source(src, parent, self.scanner.sources), parent.split(".")[-1]) if parent else (None, "")

    def _notes(self, code: Code, span: Span) -> Iterator[Tuple[str, int, Dict[str, Span]]]:
        """(annotation, position, its arguments by name); CompoundIndex also without @, as Kotlin nests it."""
        for m in re.compile(r"@[\w.:]+|\bCompoundIndex\b").finditer(code.masked, *span):
            i = code.skip(m.end())
            args: Dict[str, Span] = {}
            if code.at(i, "(") and i in code.close:
                for a, b in code.split((i + 1, code.close[i])):
                    named = re.compile(r"\s*(\w+)\s*=(?!=)").match(code.masked, a, b)
                    args[named.group(1) if named else "value"] = (named.end(), b) if named else (a, b)
            yield re.split(r"[.:@]", m.group(0))[-1], m.start(), args

    def _collection(self, doc: Doc) -> None:
        doc.collection = doc.name[:1].lower() + doc.name[1:]
        for i, (code, _, _, _, head) in enumerate(self._family(doc.src, doc.name)):
            doc.abstract |= i == 0 and bool(re.search(r"\b(?:abstract|sealed)\b", code.masked[slice(*head)]))
            for name, _, args in self._notes(code, head):
                if name == "Document" and "indexName" not in args:
                    doc.mapped = True
                    given = args.get("collection") or args.get("value")
                    if given:
                        text = self.text(code, given)
                        doc.collection = None if text is None or "{" in text else text or doc.collection
                    return

    def _fill(self, doc: Doc, src: Any, name: str, prop: str, stored: str, path: Tuple[Tuple[str, str], ...]) -> None:
        """Fields and annotated indexes of the class, and of the objects inside it."""
        fields = doc.entity.fields
        for code, _, params, body, head in self._family(src, name):
            for note, pos, args in self._notes(code, head):
                if note == "CompoundIndex" and ("def" in args or "value" in args):
                    keys = json_keys(parse_json(self.text(code, args.get("def") or args["value"]) or ""))
                    self._declare(doc, code, pos, tuple(stored + k for k in keys) if keys and keys != SERVES_NOTHING else keys, args)
                elif note == "WildcardIndexed":
                    self._declare(doc, code, pos, (stored + "$**",), args)
            for notes, type_name, member in self._members(code, params, body):
                annotated = {n: (pos, args) for n, pos, args in self._notes(code, notes)}
                if "Transient" in annotated or prop + member in fields or len(fields) > MAX_FIELDS:
                    continue
                given = annotated.get("Field", (0, {}))[1]
                given = given.get("name") or given.get("value")
                own = self.text(code, given) if given else None
                if {"Id", "MongoId"} & set(annotated) or member in ("id", "_id") and not own:
                    own = "_id"
                elif given and not own:
                    continue                          # a name that cannot be read
                here, full = prop + member, stored + (own or self.naming(member))
                fields[here] = full
                for note, key in (("Indexed", full), ("HashIndexed", full), ("WildcardIndexed", full + ".$**")):
                    if note in annotated:
                        self._declare(doc, code, annotated[note][0], (key,), annotated[note][1])
                if {"DBRef", "DocumentReference", "Unwrapped"} & set(annotated):
                    continue
                element = COLLECTION_OF.search(type_name)
                inner = (element.group(1) or element.group(2)) if element else re.sub(r"[?\s]", "", type_name)
                owner = entity_source(src, inner, self.scanner.sources) if re.fullmatch(r"(?:\w+\.)*[A-Z]\w*", inner) else None
                key_ = (owner.rel, inner.split(".")[-1]) if owner else None
                if key_ and key_ not in path and len(path) < 5:
                    self._fill(doc, owner, key_[1], here + ".", full + ".", path + (key_,))
                else:
                    doc.open.add(here)

    def _declare(self, doc: Doc, code: Code, pos: int, keys: Optional[Tuple[str, ...]], args: Dict[str, Span]) -> None:
        notes = [text for on, text in (
            ("unique" in args and "true" in code.text[slice(*args["unique"])], "and repeated values are accepted, because the index is unique"),
            ("expireAfter" in args or "expireAfterSeconds" in args, "and nothing is deleted, because the index is what expires the documents")) if on]
        doc.indexes.append(Index(None, keys, "", code.src.rel, code.src.line_at(pos), ", ".join(notes)))

    def _members(self, code: Code, params: Optional[Span], body: Optional[Span]) -> Iterator[Tuple[Span, str, str]]:
        """(annotations, type, name) of each stored field."""
        if params:
            for span in code.split(params):
                yield from self._member(code, *span)
        if body and code.src.kotlin:
            yield from self._kotlin_body(code, *body)
        elif body:
            start, equals = body[0], None
            i, rx = start, re.compile(r"[({\[;=]")
            while True:
                m = rx.search(code.masked, i, body[1])
                if not m:
                    return
                i = m.end()
                if m.group(0) == "=":
                    equals = equals or m.start()
                elif m.group(0) == ";":
                    yield from self._member(code, start, equals or m.start())
                    start, equals = i, None
                else:
                    i = code.close.get(m.start(), m.start()) + 1
                    if m.group(0) == "{" and not equals:
                        start = i                     # the body of a method

    def _member(self, code: Code, start: int, end: int) -> Iterator[Tuple[Span, str, str]]:
        i, modifiers = code.skip(start), set()
        while i < end:
            if code.at(i, "@"):
                i = self._after_note(code, i)
            else:
                m = MODIFIER.match(code.masked, i, end)
                if not m:
                    break
                modifiers.add(m.group(0))
                i = code.skip(m.end())
        if {"static", "transient"} & modifiers or i >= end:
            return
        rest = code.masked[i:end]
        if code.src.kotlin:
            m = re.match(r"va[lr]\s+(\w+)\s*:([^=]*)", rest)
            if m:
                yield (start, i), m.group(2).strip(), m.group(1)
        elif re.fullmatch(r"[\w.<>\[\],?&\s]+", rest) and len(rest.split()) > 1:
            several = re.search(r"\s(\w+(?:\s*,\s*\w+)+)\s*$", rest)      # String number, series;
            type_name = rest[:several.start()] if several else rest.rsplit(None, 1)[0]
            for name in re.split(r"\s*,\s*", several.group(1)) if several else rest.split()[-1:]:
                if name.isidentifier():
                    yield (start, i), type_name, name

    @staticmethod
    def _after_note(code: Code, i: int) -> int:
        i = code.skip(re.compile(r"@[\w.:]*").match(code.masked, i).end())      # type: ignore[union-attr]
        return code.skip(code.close[i] + 1) if code.at(i, "(") and i in code.close else i

    def _kotlin_body(self, code: Code, i: int, end: int) -> Iterator[Tuple[Span, str, str]]:
        notes, i = None, code.skip(i)
        prop, word = re.compile(r"va[lr]\s+(\w+)\s*:([^\n={]*)"), re.compile(r"\w+")
        while i < end:
            if code.at(i, "@"):
                notes, i = i if notes is None else notes, self._after_note(code, i)
                continue
            m = prop.match(code.masked, i, end)
            if m:
                if not re.compile(r"\s*get\s*\(").match(code.masked, m.end()):
                    yield (i if notes is None else notes, i), m.group(2).strip(), m.group(1)
                notes, i = None, code.skip(m.end())
                continue
            modifier, w = MODIFIER.match(code.masked, i, end), word.match(code.masked, i, end)
            notes = notes if modifier else None
            i = code.skip(w.end() if w else code.close.get(i, i) + 1)

    # ---- indexes created in code
    def created(self) -> List[Index]:
        """Indexes that exist after running the migrations, in the order of the file names."""
        out: List[Index] = []
        scripts = [Code(js, self.scanner.clean[js.rel]) for js in self.scanner.js_files]
        natural = lambda c: [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.findall(r"\d+|\D+", c.src.rel)]  # noqa: E731
        for code in sorted(scripts + list(self.codes.values()), key=natural):
            if "Index" not in code.masked:
                continue
            for m in CREATE.finditer(code.masked):
                paren = code.skip(m.end())
                if paren not in code.close or code.undoes(m.start()):
                    continue
                args = code.split((paren + 1, code.close[paren]))
                if not args:
                    continue
                if m.group(1) == "runCommand":
                    out += self._command(code, args[0])
                    continue
                known, collection, receiver = self._receiver(code, m.start())
                if m.group(1) == "dropIndex":
                    name = self.text(code, args[0])
                    keys = json_keys(parse_json(code.text[slice(*args[0])])) if name is None else None
                    out = [x for x in out if not (known and x.collection == collection and (x.named(name) if name else keys and x.keys == keys))]
                    continue
                found = self._definitions(code, args[0])
                if not known and (found == [(None, "")] or code.src.rel.endswith(".js") and not receiver):
                    continue                          # a method of something else that has the same name
                option = re.search(r"\bname\s*[:(]\s*[\"']([^\"'\n]+)[\"']", code.text[args[0][1]:args[-1][1]])
                for keys, name in found:
                    if keys and keys != SERVES_NOTHING and known and "indexOps" in receiver:
                        keys = self._mapped(collection, keys)      # Spring translates properties; the driver does not
                    out.append(Index(collection, keys, name or (option.group(1) if option else ""), code.src.rel, code.src.line_at(m.start())))
            for m in re.finditer(r"\bresolveIndexFor\s*(?=\()", code.masked):
                if m.end() in code.close:
                    name = self.class_ref(code, (m.end() + 1, code.close[m.end()]))
                    doc = self.doc(code.src, name) if name else None
                    if doc:
                        self.resolved.add((doc.src.rel, doc.name))
                    else:
                        self.all_resolved = True
        return out

    def _mapped(self, collection: Optional[str], keys: Tuple[str, ...]) -> Tuple[str, ...]:
        doc = next((d for d in self.docs.values() if d.collection == collection), None) if collection else None
        return tuple((doc.path(k) if doc else None) or ("_id" if k == "id" else k) for k in keys)

    def _receiver(self, code: Code, pos: int) -> Tuple[bool, Optional[str], str]:
        """(whether it is a collection of MongoDB, its name, the expression) of what creates the index."""
        before = code._back(pos)
        if code.masked[before - 1:before] == ".":
            start = code.chain_start(before - 1)
            return self._target(code, start, before - 1, 0)
        if not code.src.kotlin or re.search(r"\bfun\s*$", code.masked[max(0, before - 10):before]):
            return False, None, ""
        block = code.block(pos)                       # template.indexOps(Order::class.java).apply { ensureIndex(...) }
        header = code.header[block] if block is not None else ""
        if block is None or "indexOps" not in header:
            return False, None, ""
        start = block - len(header) + header.rfind("indexOps")
        return self._target(code, start, block, 0)

    def _target(self, code: Code, start: int, end: int, depth: int) -> Tuple[bool, Optional[str], str]:
        calls, _ = code.chain(start, end)
        written = code.masked[start:end]
        for i, call in enumerate(calls):
            if call.name in ("indexOps", "reactiveIndexOps", "getCollection", "collection", "[]"):
                if call.generic:
                    return True, self._collection_of_class(code, call.generic.strip()), written
                if call.args:
                    return True, self._collection_name(code, call.args), written
        names = [c.name for c in calls]
        if names[:1] == ["db"] and len(names) == 2 and calls[1].args is None and code.src.rel.endswith(".js"):
            return True, names[1], written
        if names[:1] == ["this"]:
            names = names[1:]
        if len(names) != 1 or depth > 3:
            return False, None, written if names[:1] == ["db"] else ""
        block = code.method(start)
        given = code.assigned(names[0], block, start) if block is not None else []
        if not given:                                 # a field: the only value it receives
            given = [m.end() for m in re.compile(r"\b%s\s*(?::\s*[\w.<>?]+\s*)?=(?!=)" % re.escape(names[0])).finditer(code.masked)]
            given = given if len(given) == 1 else []
        if given:
            return self._target(code, *code.value_after(given[-1]), depth + 1)
        kind = self.scanner._var_type(code.src, names[0]) or ""
        return bool(re.fullmatch(r"(?:Reactive)?IndexOperations|MongoCollection", kind)), None, kind

    def _collection_of_class(self, code: Code, name: str) -> Optional[str]:
        doc = self.doc(code.src, name)
        return doc.collection if doc else None

    def _collection_name(self, code: Code, span: Span) -> Optional[str]:
        """Of `Order.class`, `"orders"`, `Order.COLLECTION` or `template.getCollectionName(Order.class)`."""
        parts = code.split(span)
        if not parts:
            return None
        calls, _ = code.chain(*parts[0])
        if calls and calls[-1].name == "getCollectionName" and calls[-1].args:
            return self._collection_name(code, calls[-1].args)
        name = self.class_ref(code, parts[0])
        return self._collection_of_class(code, name) if name else self.text(code, parts[0])

    def _command(self, code: Code, span: Span) -> List[Index]:
        """`db.runCommand({ createIndexes: "orders", indexes: [{ key: { email: 1 } }] })`."""
        node = parse_json(code.text[slice(*span)])
        command = dict(node[1]) if node and node[0] == "{" else {}
        target, listed = command.get("createIndexes"), command.get("indexes")
        if not target:
            return []
        collection, line = target[1] if target[0] == "s" else None, code.src.line_at(span[0])
        if not listed or listed[0] != "[":
            return [Index(collection, None, "", code.src.rel, line)]
        return [Index(collection, json_keys(dict(i[1]).get("key")) if i[0] == "{" else None, "", code.src.rel, line) for i in listed[1]]

    def _definitions(self, code: Code, span: Span, depth: int = 0) -> List[Tuple[Optional[Tuple[str, ...]], str]]:
        """(keys, name) of each index an argument of createIndex describes; keys None when they cannot be read."""
        unknown: List[Tuple[Optional[Tuple[str, ...]], str]] = [(None, "")]
        start = code.skip(span[0])
        if code.at(start, "{") or code.at(start, "["):
            node = parse_json(code.text[start:span[1]])
            nodes = node[1] if node and node[0] == "[" else [node]
            out = []
            for item in nodes:
                spec = dict(item[1]) if item and item[0] == "{" else {}
                whole = spec["key"] if "key" in spec and spec["key"][0] == "{" else item
                out.append((json_keys(whole), spec["name"][1] if whole is not item and "name" in spec else ""))
            return out or unknown
        calls, _ = code.chain(start, span[1])
        if not calls or depth > 5:
            return unknown
        named = next((c for c in calls if c.name in ("named", "name") and c.args), None)
        name = (self.text(code, named.args) or "" if named and named.args else "")
        i, first = next(((i, c) for i, c in enumerate(calls) if c.args is not None), (-1, None))
        if not first or not first.args:
            block = code.method(start)
            given = code.assigned(calls[0].name, block, start) if len(calls) == 1 and block is not None else []
            return self._definitions(code, code.value_after(given[-1]), depth + 1) if given else unknown
        args = code.split(first.args)
        qualifier = calls[i - 1].name if i else ""
        if first.name in ("Index", "Document", "BasicDBObject", "HashedIndex"):
            later = [c for c in calls[i + 1:] if c.name in ("on", "append") and c.args]
            keys = [self.field(code, args[0])] if args else []
            values = [code.text[slice(*args[1])]] if len(args) > 1 else []
            for c in later:
                parts = code.split(c.args or (0, 0))
                keys.append(self.field(code, parts[0]) if parts else None)
                values += [code.text[slice(*p)] for p in parts[1:2]]
            if first.name in ("Document", "BasicDBObject") and values and values[0].strip(" \"") in NOT_FOR_FILTERS:
                return [(SERVES_NOTHING, name)]
            return [(tuple(k for k in keys if k) if keys and all(keys) else None, name)]
        if first.name == "parse" and args:
            return [(json_keys(parse_json(self.text(code, args[0]) or "")), name)]
        if first.name in ("text", "geo2dsphere", "geo2d", "GeospatialIndex", "TextIndexDefinitionBuilder", "forAllFields") or \
                any(c.name == "TextIndexDefinition" for c in calls):
            return [(SERVES_NOTHING, name)]
        if first.name == "WildcardIndex":
            path = self.field(code, args[0]) if args else ""
            return [(None if path is None else (path + ".$**" if path else "$**",), name)]
        if first.name in ("ascending", "descending", "hashed") and args:
            keys = [self.field(code, a) for a in args]
            return [(tuple(k for k in keys if k) if all(keys) else None, name)]
        if first.name == "compoundIndex" and args:
            inner = [self._definitions(code, a, depth + 1)[0][0] for a in args]
            return [(sum((k for k in inner if k), ()) if all(inner) else None, name)]
        if first.name in ("CompoundIndexDefinition", "IndexModel") and args:
            keys_ = self._definitions(code, args[0], depth + 1)[0][0]
            option = self._option_name(code, args[1]) if len(args) > 1 else ""
            return [(keys_, name or option)]
        if first.name in ("asList", "listOf") or first.name == "of" and qualifier in ("List", "Set"):
            return [d for a in args for d in self._definitions(code, a, depth + 1)] or unknown
        return unknown

    def _option_name(self, code: Code, span: Span) -> str:
        call = next((c for c in code.chain(*span)[0] if c.name == "name" and c.args), None)
        return self.text(code, call.args) or "" if call and call.args else ""

    # ---- filters
    def filters(self) -> Iterator[Tuple[Optional[Doc], str, Tuple[str, ...], Any, int]]:
        """(document, collection, stored fields, file, position) of each Or branch of each filter that can be read."""
        repos = self.scanner.repo_entities
        for src in self.scanner.sources:
            code = self.codes[src.rel]
            for interface, start, end in interfaces(src):
                key = repo_key(src, interface)
                if self.scanner.repo_stores.get(key) != "mongodb":
                    continue
                rel, name = repos[key]
                doc = self.doc(self.codes[rel].src, name) if rel else None
                if doc:
                    yield from self._repository(code, doc, start, end)
            if "mongo" in src.masked.lower():
                yield from self._template(code)

    def _repository(self, code: Code, doc: Doc, start: int, end: int) -> Iterator[Tuple[Optional[Doc], str, Tuple[str, ...], Any, int]]:
        for m in re.compile(r"@(?:[\w.]*\.)?Query\s*(?=\()").finditer(code.masked, start, end):
            args = next(self._notes(code, (m.start(), m.end())))[2]
            if "value" in args:
                yield from self._stored(doc, doc.label, json_filter(parse_json(self.text(code, args["value"]) or "")), code, m.start())
        stored = set(doc.entity.fields.values())
        for criteria, pos, before in derived_methods(code.src, start, end):
            query = re.search(r"@(?:[\w.]*\.)?(Query|Aggregation)\b\s*(\()?", before)
            if query and (query.group(1) == "Aggregation" or query.group(2) and self._has_value(before[query.end():])):
                continue
            for columns in derived_filters(doc.entity, DERIVED_UNUSABLE.sub("Not", criteria)):
                columns = [c for c in columns if "(" not in c]         # IgnoreCase is a regex: no index serves it
                if all(c in stored for c in columns):
                    yield doc, doc.label, tuple(columns), code.src, pos

    @staticmethod
    def _has_value(arguments: str) -> bool:
        return not re.match(r"\s*\w+\s*=", arguments) or bool(re.search(r"\bvalue\s*=", arguments))

    def _stored(self, doc: Optional[Doc], label: str, branches: Branches, code: Code, pos: int) -> Iterator[Tuple[Optional[Doc], str, Tuple[str, ...], Any, int]]:
        for branch in branches or []:
            columns = [doc.path(c) if doc else "_id" if c == "id" else c for c in branch]
            if all(columns):
                yield doc, label, tuple(c for c in columns if c), code.src, pos

    def _template(self, code: Code) -> Iterator[Tuple[Optional[Doc], str, Tuple[str, ...], Any, int]]:
        for m in OPERATION.finditer(code.masked):
            start, name = code.chain_start(m.start()), m.group(1)
            receiver, _ = code.chain(start, m.start())
            variable = next((c.name for c in receiver if c.name != "this"), "")
            kind = self.scanner._var_type(code.src, variable) if variable and len([c for c in receiver if c.name != "this"]) == 1 else None
            if not (TEMPLATE.search(kind) if kind else "data.mongodb" in code.masked and not OTHER_STORE.search(code.masked)):
                continue
            calls, _ = code.chain(m.start(1), code.close.get(code.masked.find("(", m.end()), 0) + 1)
            if not calls or calls[0].args is None:
                continue
            args = code.split(calls[0].args)
            domain = calls[0].generic.strip() if re.fullmatch(r"\s*[\w.]+\s*", calls[0].generic) else ""
            collection: Optional[Span] = None
            if name in ("query", "update") or name == "remove" and (not args or len(args) == 1 and self.class_ref(code, args[0])):
                domain = domain or (self.class_ref(code, args[0]) or "" if args else "")
                calls, _ = code.chain(m.start(1), code.value_after(m.start(1))[1])
                matching = next((c for c in calls if c.name == "matching" and c.args), None)
                collection = next((c.args for c in calls if c.name == "inCollection"), None)
                if not domain or not matching or not matching.args:
                    continue
                query = matching.args
            else:
                if not args:
                    continue
                query, others = args[0], args[2 if name == "findDistinct" else 1:]
                at = next((i for i, a in enumerate(others) if self.class_ref(code, a)), None)
                if at is not None:
                    domain = self.class_ref(code, others[at]) or ""
                    rest = others[at + 1:] if name != "findDistinct" else others[:at]
                    collection = rest[0] if rest else None
                elif not domain:
                    collection = others[-1] if others else None
                    if not collection:
                        continue
            label = self.text(code, collection) if collection else None
            if collection and not label:
                continue
            doc = self.doc(code.src, domain) if domain else next((d for d in self.docs.values() if d.collection == label), None)
            if domain and not doc:
                continue
            yield from self._stored(doc, label or (doc.label if doc else ""), self.criteria(code, query), code, m.start())

    def criteria(self, code: Code, span: Span, depth: int = 0) -> Branches:
        """Fields of a Query or Criteria expression that an index can serve."""
        if depth > MAX_DEPTH:
            return None
        start, end = code.skip(span[0]), span[1]
        infix = PROPERTY_REF.match(code.masked, start, end)
        if infix:                                     # Kotlin: Order::email isEqualTo x
            operator = re.compile(r"\s+(\w+)\b").match(code.masked, infix.end(), end)
            if not operator:
                return None
            return self._field(self.field(code, (start, infix.end())), operator.group(1))
        calls, stop = code.chain(start, end)
        while len(calls) > 1 and calls[0].args is None and re.match(r"[a-z]+$|Criteria$|Query$|CriteriaKt$", calls[0].name) \
                and calls[1].name in ("where", "query", "org", "springframework", "data", "mongodb", "core", "Query", "Criteria"):
            calls = calls[1:]
        if not calls:
            return None
        if calls[0].args is None:
            base = self._variable(code, calls[0].name, start, depth)
            calls = calls[1:]
            parts, key = [base], None
        else:
            args = code.split(calls[0].args)
            parts, key = [], None
            if calls[0].name in ("where", "Criteria"):
                key = self.field(code, args[0]) if args else None
                if args and not key:
                    return None
            elif calls[0].name in ("Query", "query"):
                parts = [self.criteria(code, args[0], depth + 1)] if args else []
            elif calls[0].name == "BasicQuery" and args:
                parts = [json_filter(parse_json(self.text(code, args[0]) or ""))]
            else:
                return None
            calls = calls[1:]
        rest = code.masked[stop:end].strip()
        if rest:                                      # where("email") isEqualTo x
            operator = re.match(r"(\w+)\s", rest)
            if not operator or operator.group(1) not in USABLE | UNUSABLE:
                return None
            calls = calls + [Call(operator.group(1), None)]
        return self._apply(code, calls, parts, key, depth)

    @staticmethod
    def _field(key: Optional[str], operator: str) -> Branches:
        if not key or operator not in USABLE | UNUSABLE | {"regex"}:
            return None
        return [(key,)] if operator in USABLE else [()]

    def _apply(self, code: Code, calls: List[Call], parts: List[Branches], key: Optional[str], depth: int) -> Branches:
        negated = False
        for call in calls:
            args = code.split(call.args) if call.args else []
            if call.name == "and":
                key, negated = self.field(code, args[0]) if args else None, False
                if not key:
                    return None
            elif call.name == "not":
                negated = True
            elif call.name in USABLE or call.name == "regex":
                if not key:
                    return None
                pattern = self.text(code, args[0]) if call.name == "regex" and len(args) == 1 else None
                if not negated and (call.name in USABLE or pattern and anchored(pattern)):
                    parts.append([(key,)])
                negated = False
            elif call.name == "elemMatch" and args and key:
                inner = self.criteria(code, args[0], depth + 1)
                parts.append(None if inner is None else [tuple(f"{key}.{c}" for c in b) for b in inner])
            elif call.name in ("andOperator", "orOperator"):
                branches = [self.criteria(code, a, depth + 1) for a in args]
                parts.append(both(branches) if call.name == "andOperator" else either(branches))
            elif call.name == "addCriteria" and args:
                parts.append(self.criteria(code, args[0], depth + 1))
            elif call.name in UNUSABLE:
                negated = False
            elif call.name not in NOT_A_FILTER:
                return None
        return both(parts)

    def _variable(self, code: Code, name: str, pos: int, depth: int) -> Branches:
        """What a local variable holds at `pos`: its last value plus the criteria added to it since then."""
        block = code.method(pos)
        given = code.assigned(name, block, pos) if block is not None and depth < 8 else []
        if not given:
            return None                               # a parameter or a field
        start, end = code.value_after(given[-1])
        if end > pos:
            return None
        parts = [self.criteria(code, (start, end), depth + 1)]
        for m in re.compile(r"(?<![\w.$])%s\b" % re.escape(name)).finditer(code.masked, end, pos):
            i = code.skip(m.end())
            before = code._back(m.start())
            if code.at(i, "."):
                calls, _ = code.chain(m.start(), code.value_after(m.start())[1])
                if len(calls) > 1 and not calls[1].name.startswith("get"):
                    parts.append(self._apply(code, calls[1:], [], None, depth + 1))
            elif code.masked[before - 1:before] in ("(", ","):       # another method may add criteria to it
                opener = before - 1 if code.masked[before - 1] == "(" else None
                callee = re.search(r"(\w+)\s*$", code.masked[max(0, opener - 60):opener]) if opener is not None else None
                if not callee or callee.group(1) not in OPERATION_NAME:
                    return None
        return both(parts)


# --------------------------------------------------------------------------- rules


def find(scanner: Any) -> Tuple[List[Hit], List[str]]:
    """(findings, warnings); nothing when the project does not use MongoDB."""
    if "mongodb" not in scanner.stores.names:
        return [], []
    hits, warnings = _timeout(scanner)
    strategy = scanner.config.get("spring.data.mongodb.fieldnamingstrategy")
    if strategy and "SnakeCase" not in str(strategy.value):
        return hits, warnings + ["MongoDB indexes not verified: a field naming strategy of the project gives the names of the fields"]
    more, unverified = _indexes(scanner, Reader(scanner, snake if strategy else lambda name: name))
    return hits + more, warnings + unverified


def _auto_index(scanner: Any) -> Optional[bool]:
    """Whether Spring creates the annotated indexes; None when it depends on the profile or on a variable."""
    if any(re.search(r"\bautoIndexCreation\s*\(\s*\)\s*(?::\s*Boolean\s*)?(?:=|\{\s*return)\s*true\b|"
                     r"\bsetAutoIndexCreation\s*\(\s*true\b|\bisAutoIndexCreation\s*=\s*true\b", s.masked) for s in scanner.sources):
        return True
    entries = scanner.config.entries.get("spring.data.mongodb.autoindexcreation", [])
    values = {(resolved(e.value) or "").lower() for e in entries}
    if values <= {"false"}:
        return False
    return True if values == {"true"} and any(_every_profile(e.file) for e in entries) else None


def _every_profile(file: str) -> bool:
    return bool(re.match(r"application\.\w+$", os.path.basename(file)))


def _indexes(scanner: Any, reader: Reader) -> Tuple[List[Hit], List[str]]:
    for src in scanner.sources:
        for name in re.findall(r"\b(?:class|record)\s+(\w+)", src.masked):
            if document_store(src, name) == "mongodb":
                reader.doc(src, name)
    filters = list(reader.filters())                  # before the indexes: finds the documents without @Document
    created = reader.created()
    auto = _auto_index(scanner)
    effective, idle, unsure = list(created), [], []
    for key, doc in reader.docs.items():
        if reader.all_resolved or key in reader.resolved or auto and doc.mapped:
            effective += doc.indexes
        elif auto is None and doc.mapped:
            unsure += doc.indexes
        else:
            idle += [(doc, index) for index in doc.indexes]

    hits: List[Hit] = []
    unread: Set[str] = set()
    for doc, index in idle:
        if not index.keys or index.keys == SERVES_NOTHING or doc.abstract:
            continue
        near = [x for x in created if x.collection == doc.collection or None in (x.collection, doc.collection)]
        if any(x.keys and x.keys[:len(index.keys)] == index.keys for x in near):
            continue
        if any(x.keys is None for x in near):         # it may be this one
            unread.add(f"{doc.label} ({', '.join(index.keys)})")
            continue
        why = "auto-index-creation is on, but the class has no @Document" if auto else "auto-index-creation is off by default"
        hits.append(Hit("RES-MONGO-02", "medium", index.file, index.line,
                        f"index declared only in an annotation: {doc.label} ({', '.join(index.keys)}) — nothing creates it ({why}), so the queries "
                        f"read the whole collection{index.notes and ', ' + index.notes}", "mongo-annotation"))

    found: Dict[Tuple[str, Tuple[str, ...]], Tuple[Any, int, int]] = {}
    outside: Set[str] = set()
    for doc, label, columns, src, pos in filters:
        columns = tuple(dict.fromkeys(columns))
        collection = doc.collection if doc and label == doc.label else label
        same = lambda x: x.collection == collection or collection is None  # noqa: E731
        if not columns or "_id" in columns or any(same(x) and x.keys and x.serves(columns) for x in effective):
            continue
        if any(same(x) and (x.keys is None or x.serves(columns)) for x in [i for _, i in idle] + unsure):
            continue                                  # it is RES-MONGO-02, or in the warning about auto-index-creation
        target = f"{label} ({', '.join(columns)})"
        if collection is None:
            continue
        if any((same(x) or x.collection is None) and (x.keys is None or x.serves(columns)) for x in effective):
            unread.add(target)
        elif not effective:
            outside.add(target)
        else:
            first = found.get((label, tuple(sorted(columns))))
            found[label, tuple(sorted(columns))] = (first[0], first[1], first[2] + 1) if first else ((src, columns), pos, 0)
    for (label, _), ((src, columns), pos, others) in found.items():
        few = all(FEW_VALUES.search(snake(c.split(".")[-1])) for c in columns)
        notes = "; an index helps only if the value searched is rare" if few else ""
        notes += f"; {others} more with the same filter" if others else ""
        hits.append(Hit("RES-MONGO-01", "low" if few else "medium", src.rel, src.line_at(pos),
                        f"query filters by {label} ({', '.join(columns)}) and no index starts with it — it reads the whole collection, and as the "
                        f"collection grows it holds the connections of the pool{notes}", "mongo-index"))

    warnings = []
    if unsure:
        listed = sorted({f"{doc.label} ({', '.join(i.keys)})" for doc in reader.docs.values() for i in doc.indexes
                         if i in unsure and i.keys and i.keys != SERVES_NOTHING})
        if listed:
            warnings.append("MongoDB indexes not verified: auto-index-creation comes from a variable or is not the same in every profile, so the "
                            f"annotated ones may not exist: {', '.join(listed)}")
    if outside:
        warnings.append("MongoDB indexes not verified: nothing in the repository creates one, so they are probably managed outside it; check these "
                        f"filters: {', '.join(sorted(outside))}")
    if unread:
        warnings.append("MongoDB indexes not verified: the scan cannot read the collection or the fields of an index created in the code; check "
                        f"these filters: {', '.join(sorted(unread))}")
    return hits, warnings


def _limited(uri: str) -> Optional[bool]:
    """Whether the address has an operation timeout; None when its options are not in the repository."""
    def value(option: str) -> Optional[str]:
        m = re.search(TIMEOUT_OPTION % option, uri, re.I)
        return m.group(1) if m else None
    whole, socket = value("timeoutMS"), value("socketTimeoutMS")
    given = whole if whole is not None else socket    # with timeoutMS, the driver ignores the other
    if given is not None:
        number = resolved(given)
        return number is None or bool(re.search(r"[1-9]", number))
    _, has_options, options = re.sub(r"\$\{[^}]*\}", "\0", uri).partition("?")
    return None if has_options and "\0" in options else False


def _timeout(scanner: Any) -> Tuple[List[Hit], List[str]]:
    for src in scanner.sources:
        text = src.masked
        if re.search(r"\bapplyToSocketSettings\b", text) and re.search(r"\breadTimeout\s*\(\s*(?!0\s*[,)])", text) or \
                re.search(r"\bMongoClientSettings", text) and re.search(r"\.\s*timeout\s*\(\s*(?!0\s*[,)])", text):
            return [], []
    unknown = "MongoDB timeout not verified: the address of the database is not in the repository; check that it has timeoutMS or socketTimeoutMS"
    config = scanner.config
    uris = [e for key in ("spring.data.mongodb.uri", "spring.mongodb.uri") for e in config.entries.get(key, [])] or \
           [e for entries in config.entries.values() for e in entries if MONGO_URI.match(resolved(e.value) or "")]
    place: Optional[Tuple[str, int]] = None
    if uris:
        entry = next((e for e in uris if _every_profile(e.file)), uris[0])       # not the one of a developer's machine
        uri = resolved(entry.value)
        limited = _limited(uri) if uri else None
        place = (entry.file, entry.line)
    else:
        code = next(((s, m) for s in scanner.sources for m in [re.search(r"\"(%s[^\"\n]*)\"" % MONGO_URI.pattern, scanner.clean[s.rel])] if m), None)
        host = config.any_key(r"^spring\.(?:data\.)?mongodb\.(?:host|port|additionalhosts)\b")
        limited = _limited(code[1].group(1)) if code else False if host else None
        if code:
            place = (code[0].rel, code[0].line_at(code[1].start()))
        elif host:
            place = (host[1].file, host[1].line)
    if limited is None or not place:
        return [], [unknown]
    return [] if limited else [Hit("RES-MONGO-03", "medium", place[0], place[1],
                                   "MongoDB without an operation timeout — the driver waits for an answer with no limit, so a slow query or a server "
                                   "that hangs keeps the thread and the connection", "mongo-timeout")], []
