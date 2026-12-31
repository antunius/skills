"""Queries that filter by a column no index starts with (RES-DB-03). Used by scan_risks.py.

Schema: the project's .sql files, in version order. The JPA annotations (@Index, unique = true) count only when
Hibernate creates the schema (ddl-auto create/create-drop/update): with Flyway or Liquibase they create nothing.
Queries: derived methods of Spring Data repositories, and SQL/JPQL in string literals (@Query, JdbcTemplate).

It stays silent about what it cannot read: a column it does not find in the table, a query built with variables,
criteria/QueryDSL. In a join, one table with an index that serves is enough: the others are reached by their keys, unless that
table is the optional side of a `left join`. A join to a subquery, to a CTE or to a function is not judged. A queried table whose DDL is not in the repository, or runs inside PL/SQL, is listed as not verified.
The syntax of every dialect is read in any project, except for strings, comments and names, which mean different things.
An index counts when its first column is in the filter, or when it is partial and its columns and predicate hold the
whole filter. Whether the query implies the predicate of a partial index is not checked.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from error_paths import match_brace
from stores import entity_source, is_entity, repo_key

NAME = r"[\w.\"`\[\]]+"
# Strings, quoted names and comments of each dialect. A quote after a backslash never opens a string (that keeps it linear).
_STRING, _COMMENT = r"'(?:''|[^'])*'", r"--[^\n]*|/\*.*?\*/"
TOKENS = {
    "postgres": re.compile(r"(?P<string>%s)|(?P<name>\"[^\"\n]*\")|%s" % (_STRING, _COMMENT), re.S),
    "mysql": re.compile(r"(?P<string>(?<!\\)'(?:''|\\.|[^'\\])*'|(?<!\\)\"(?:\"\"|\\.|[^\"\\])*\")|(?P<name>`[^`\n]*`)|"
                        # /*!80000 ... */ is run by MySQL: only its marks are taken out
                        r"--[^\n]*|#[^\n]*|/\*!\d*|/\*.*?\*/|\*/", re.S),
    "": re.compile(r"(?P<string>\bn?q'(?:\[.*?\]|\{.*?\}|\(.*?\)|<.*?>|(?P<mark>[^\s\[{(<]).*?(?P=mark))'|" + _STRING + r")|"
                   r"(?P<name>\"[^\"\n]*\"|`[^`\n]*`)|^[ \t]*(?P<line>rem|remark|prompt)\b|" + _COMMENT, re.S | re.M | re.I)}
# What a name may have besides \w, as letters no one uses, so that every other pattern reads it as one word.
ODD = dict(zip(map(ord, "$#- "), "\u01c0\u01c1\u01c2\u01c3"))
PLAIN = {ord(v): chr(k) for k, v in ODD.items()}
ODD_NAME = re.compile(r"(?<!\w)\$\w*\$|(?<=\w)([$#])(?!\$)")          # not the $body$ and $$ that delimit a function
STATEMENT_END = re.compile(r";|^[ \t]*/[ \t\r]*$", re.M)
STATEMENT = re.compile(r"\b(?:create|alter|insert|update|delete|select|merge|comment|declare|begin)\b", re.I)
DDL = re.compile(
    r"\bcreate\s+(?:\w+\s+){0,2}?table\s+(?:if\s+not\s+exists\s+)?(?P<table>%(n)s)\s*(?=\()|"
    r"\bcreate\s+(?P<replace>or\s+replace\s+)?(?:(?P<kind>\w+)\s+)?index\s+(?:concurrently\s+)?(?:if\s+not\s+exists\s+)?(?:(?!on\s)(?P<index>%(n)s)\s+)?"
    r"(?:using\s+\w+\s+)?on\s+(?:only\s+)?(?P<on>%(n)s)\s*(?:using\s+\w+\s*)?(?=\()|"
    r"\balter\s+table\s+(?:if\s+exists\s+)?(?:only\s+)?(?P<alter>%(n)s)\s+(?P<actions>(?:(?!\n[ \t]*/[ \t\r]*(?:\n|$))[^;])*)|"
    r"\balter\s+index\s+(?:if\s+exists\s+)?(?P<alterindex>%(n)s)\s+(?P<state>invisible|unusable|visible|rebuild)\b|"
    r"\bdrop\s+index\s+(?:concurrently\s+)?(?:if\s+exists\s+)?(?P<dropindex>%(n)s)(?:\s+on\s+(?P<dropon>%(n)s))?|"
    r"\bdrop\s+table\s+(?:if\s+exists\s+)?(?P<droptable>%(n)s)" % {"n": NAME}, re.I)
DYNAMIC = re.compile(r"\bexecute\s+immediate\b|\bprepare\s+[\w`]+\s+from\b", re.I)
JOINED = re.compile(r"\s*\|\|\s*(?P<unknown>[\w.]+(?:\([^()]*\))?\s*\|\|\s*)*")
# What a string that PL/SQL or a prepared statement executes does to a table or an index.
DYNAMIC_DDL = re.compile(
    r"^\W*(?:(?:(?P<drop>drop)|create|alter)\s+(?:\w+\s+){0,3}?table\s+(?:if\s+(?:not\s+)?exists\s+)?(?P<table>%(n)s)|"
    r"create\s+(?:\w+\s+){0,3}?index\s+(?:if\s+not\s+exists\s+)?%(n)s\s+on\s+(?P<on>%(n)s)|"
    r"(?:drop|alter)\s+index\s+(?:if\s+exists\s+)?(?P<index>%(n)s)(?:\s+on\s+(?P<indexon>%(n)s))?)" % {"n": NAME}, re.I)
# Oracle takes several clauses without a comma: `add (...) modify (...) add constraint ...`.
ACTION = r",|(?=\b(?:(?:add|modify|drop)\s*\(|(?:add|drop)\s+constraint\b))"
DISABLED = re.compile(r"\b(invisible|unusable|disable)\b", re.I)
RESTORES = {"visible": "invisible", "rebuild": "unusable", "enable": "disable"}
NOT_FOR_FILTERS = ("fulltext", "spatial")
TABLE_KEY = re.compile(
    r"^(?:constraint\s+(?P<name>%s)\s+)?(?:primary\s+key|unique(?:\s+(?:key|index))?|(?:(?P<kind>fulltext|spatial)\s+)?(?:key|index))"
    r"\s*(?P<key>(?!\()%s)?\s*(?:using\s+\w+\s*)?(?=\()" % (NAME, NAME), re.I)
FOREIGN_KEY = re.compile(r"^(?:constraint\s+(%s)\s+)?foreign\s+key\s*(?:%s\s*)?\(\s*((%s)[^)]*)" % (NAME, NAME, NAME), re.I)
NOT_A_COLUMN = re.compile(r"^(?:constraint|check|exclude|like|period|partition)\b", re.I)
# A filter an ordinary index can serve, at the start of the predicate: `col = ?`, `lower(col) = ?`, `col in (...)`.
PREDICATE = re.compile(
    r"^(?:(lower|upper)\s*\(\s*)?([A-Za-z_\"`][\w.\"`]*)\s*(\))?\s*(=|<=|>=|<(?!>)|>|in\b|between\b|like\b|is\s+null\b)\s*(.*)$",
    re.I | re.S)
CLAUSE_END = re.compile(r"\b(?:group\s+by|order\s+by|having|limit|offset|fetch|for\s+(?:no\s+key\s+)?(?:update|share)|returning|window)\b", re.I)
JOIN_ON = re.compile(r"\bon\b(.*?)(?=\b(?:join|left|right|full|inner|cross)\b|$)", re.I | re.S)
OPTIONAL = re.compile(r"\b(?:left|full)\s+(?:outer\s+)?$", re.I)          # before a join: the query cannot enter by that table
FUNCTION = re.compile(r"(?:\bfrom|\bjoin|,)\s+[\w.]+\s*\(", re.I)         # a function used as a table: `from unnest(?)`
GIVEN_FIRST = re.compile(r"^(?:\?\d*|:\w+|'[^']*'|\d+)\s*=\s*([A-Za-z_][\w.]*)$")
SOURCE = re.compile(r"(?:\bfrom|\busing|\bjoin(?:\s+fetch)?|^\s*update|,)\s+(?:only\s+)?([A-Za-z_\"`][\w.\"`]*)(?:\s+(?:as\s+)?(\w+))?", re.I)
UNKNOWN = "_entity_"                     # #{#entityName}: the entity of the repository, not resolved
NOT_AN_ALIAS = {"where", "set", "join", "inner", "left", "right", "full", "cross", "on", "using", "order", "group", "limit", "for"}
LITERAL = r'(?:"""(?:.|\n)*?"""|"(?:\\.|[^"\\\n])*")'
LITERALS = re.compile(r"%s(?:\s*\+\s*%s)*" % (LITERAL, LITERAL))
DERIVED = re.compile(r"\b(?:find|read|get|query|search|stream|exists|count|delete|remove)\w*?By([A-Z]\w*)\s*\(")
# An index does not serve these; the filter is ignored.
UNUSABLE = re.compile(r"(?:IsNot|Not|NotIn|IsNotNull|NotNull|NotLike|\w*Containing|Contains|EndingWith|EndsWith|MatchesRegex|Matches|"
                      r"IsNotEmpty|IsEmpty|NotEmpty|Empty|Near|Within)$")
OPERATOR = re.compile(r"(?:IsLessThanEqual|LessThanEqual|IsLessThan|LessThan|IsGreaterThanEqual|GreaterThanEqual|IsGreaterThan|"
                      r"GreaterThan|IsBetween|Between|IsBefore|Before|IsAfter|After|StartingWith|StartsWith|IsLike|Like|IsNull|Null|"
                      r"IsTrue|True|IsFalse|False|IsIn|In|Equals|Is)$")
# Few distinct values: an index helps only when the wanted value is rare (a partial index).
FEW_VALUES = re.compile(r"(?:^|_)(?:status|state|type|kind|active|enabled|deleted|flag)$|^(?:is|has)_")
ANNOTATIONS = r"((?:@[\w.:]+(?:\s*\((?:[^()]|\([^()]*\))*\))?\s*)*)"
JAVA_FIELD = re.compile(ANNOTATIONS + r"(?:(?:private|protected|public|final)\s+)*([A-Z]\w*(?:<[^;=]*?>)?|long|int|boolean|short|double)"
                                      r"\s+(\w+)\s*(?:=[^;]*)?;")
KOTLIN_FIELD = re.compile(ANNOTATIONS + r"(?:(?:private|protected|override|lateinit|open)\s+)*va[lr]\s+(\w+)\s*:\s*(\w+(?:<[\w\s.<>?*]*>)?)")


@dataclass
class Table:
    columns: Set[str] = field(default_factory=set)
    indexes: List[Tuple[str, str]] = field(default_factory=list)            # (name, first column or expression)
    partial: List[Tuple[str, Set[str]]] = field(default_factory=list)       # (name, first column + words of the predicate)
    foreign_keys: List[Tuple[str, str, str, int]] = field(default_factory=list)   # (constraint, first column, file, line)
    disabled: Set[Tuple[str, str]] = field(default_factory=set)             # (index or constraint, invisible/unusable/disable)
    readable: bool = True                                                   # False: renamed, or altered outside .sql

    def covers(self, columns: List[str]) -> bool:
        off = {name for name, _ in self.disabled}
        return any(first in columns and name not in off for name, first in self.indexes) or \
            any(set(columns) <= words and name not in off for name, words in self.partial)

    def foreign_key_columns(self) -> Dict[str, Tuple[str, int]]:
        """Column → where it is declared."""
        off = {name for name, _ in self.disabled}
        return {column: (file, line) for name, column, file, line in self.foreign_keys if name not in off}

    def drop(self, name: str) -> None:
        self.indexes = [i for i in self.indexes if i[0] != name]
        self.partial = [i for i in self.partial if i[0] != name]
        self.disabled = {d for d in self.disabled if d[0] != name}

    def drop_constraint(self, name: str) -> None:
        """Of a foreign key only the constraint goes: InnoDB keeps the index it created."""
        left = [fk for fk in self.foreign_keys if fk[0] != name]
        if len(left) == len(self.foreign_keys):
            self.drop(name)
        self.foreign_keys = left

    def drop_column(self, column: str) -> None:
        self.columns.discard(column)
        self.indexes = [i for i in self.indexes if re.sub(r"^\w+\((.*)\)$", r"\1", i[1]) != column]
        self.partial = [i for i in self.partial if column not in i[1]]
        self.foreign_keys = [fk for fk in self.foreign_keys if fk[1] != column]

    def switch(self, name: str, state: str) -> None:
        """An index or constraint that exists starts or stops working."""
        if state in RESTORES:
            self.disabled.discard((name, RESTORES[state]))
        elif name in {n for n, _ in self.indexes} | {fk[0] for fk in self.foreign_keys}:
            self.disabled.add((name, state))


@dataclass
class Entity:
    table: str
    fields: Dict[str, str]                 # property → column
    associations: Set[str]
    schema: Table                          # what the annotations declare
    naming: Callable[[str], str] = field(default=lambda name: snake(name))      # column of a property without a given name
    targets: Dict[str, str] = field(default_factory=dict)                        # association, collections included → class at the other end


@dataclass
class Missing:
    table: str
    columns: List[str]
    file: str
    line: int
    few_values: bool
    foreign_key: bool = False
    annotated: bool = False                # the entity declares the index, and nothing creates it
    others: int = 0                        # other queries with the same filter
    write: bool = False                    # one of them is an update or a delete
    by_foreign_key: bool = False           # InnoDB would have the index


def ident(raw: str) -> str:
    return raw.split(".")[-1].strip("\"`[]").translate(PLAIN).lower()


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def split_top(text: str, sep: str = r",") -> List[str]:
    """Splits by `sep` outside parentheses."""
    out, depth, last = [], 0, 0
    for m in re.finditer(r"[()]|" + sep, text, re.I):
        if m.group(0) in ("(", ")"):
            depth += 1 if m.group(0) == "(" else -1
        elif depth == 0:
            out.append(text[last:m.start()])
            last = m.end()
    return out + [text[last:]]


def first_key(inside: str) -> str:
    """First column of `(a desc, b)`, or the expression without spaces: `lower(email)`."""
    head = split_top(inside)[0].strip()
    expr = re.match(r"^\(*\s*(lower|upper)\s*\(\s*\(?\s*([\w.\"`]+)", head, re.I)
    if expr:
        return f"{expr.group(1).lower()}({ident(expr.group(2))})"
    return ident(re.split(r"[\s(]", head)[0]) if head else ""


# --------------------------------------------------------------------------- schema


def _lex(sql: str, dialect: str) -> Tuple[str, List[Tuple[int, int, str]]]:
    """(text without comments and without the content of strings, positions kept; (start, end, text) of each string)."""
    tokens = TOKENS.get(dialect, TOKENS[""])
    out: List[str] = []
    strings: List[Tuple[int, int, str]] = []
    pos = at = 0
    inside = False                                    # in the middle of a statement
    while True:
        m = tokens.search(sql, at)
        gap = sql[pos:m.start() if m else len(sql)]
        if tokens is TOKENS[""]:
            *ended, last = STATEMENT_END.split(gap)
            inside = bool(STATEMENT.search(last)) or inside and not ended
            if m and m.lastgroup == "line" and inside:
                at = m.end()                          # a column named `remark`, not the SQL*Plus command
                continue
        out.append(ODD_NAME.sub(lambda c: c.group(0).translate(ODD) if c.group(1) else c.group(0), gap))
        if not m:
            return "".join(out), strings
        text, pos = m.group(0), m.end()
        if m.lastgroup == "line":
            newline = sql.find("\n", pos)
            pos = newline if newline >= 0 else len(sql)
            out.append(" " * (pos - m.start()))
        elif m.lastgroup == "name":
            out.append(text.translate(ODD))
        elif m.lastgroup == "string":
            strings.append((m.start(), pos, text))
            out.append("'" + re.sub(r"[^\n]", " ", text[1:-1]) + "'")
        else:
            out.append(re.sub(r"[^\n]", " ", text))
        at = pos


def _content(literal: str) -> str:
    quoted = re.match(r"n?q'.", literal, re.I | re.S)
    return literal[quoted.end():-2] if quoted else literal[1:-1].replace(literal[0] * 2, literal[0]).replace("\\" + literal[0], literal[0])


def _dynamic_ddl(sql: str, strings: List[Tuple[int, int, str]], dialect: str) -> List[Tuple[int, Any]]:
    """(position, DDL) in the strings of a file that executes strings. Whether and when it runs is not known."""
    if not DYNAMIC.search(sql):
        return []
    found, end = [], -1
    for start, stop, literal in strings:              # 'create index ' || name || ' on t' is one text
        joined = JOINED.fullmatch(sql, end, start) if end >= 0 else None
        if joined:
            found[-1][1] += ("x" if joined.group("unknown") else "") + _content(literal)
        else:
            found.append([start, _content(literal)])
        end = stop
    return [(start, ddl) for start, text in found if re.match(r"\W*(?:create|alter|drop)\b", text, re.I)
            for ddl in [DYNAMIC_DDL.match(_lex(text, dialect)[0])] if ddl]


def _item(table: Table, item: str, file: str, line: int, dialect: str, owner: str) -> None:
    """One entry of `create table (...)`, or what comes after `add` in the `alter table` of `owner`."""
    item = item.strip()
    key = TABLE_KEY.match(item)
    if key:
        if (key.group("kind") or "").lower() in NOT_FOR_FILTERS:
            return
        close = match_brace(item, key.end(), "(", ")")
        name = ident(key.group("name") or key.group("key") or "")
        off = DISABLED.search(item, close) if dialect != "postgres" else None
        if name or not off:
            table.indexes.append((name, first_key(item[key.end() + 1:close])))
            if off:
                table.switch(name, off.group(1).lower())
        return
    fk = FOREIGN_KEY.match(item)
    if fk:
        name = ident(fk.group(1)) if fk.group(1) else "_".join([owner] + [ident(c.strip()) for c in fk.group(2).split(",")] + ["fkey"])
        _foreign_key(table, name, ident(fk.group(3)), item[fk.end():], file, line, dialect)
        return
    col = re.match(r"^(?:column\s+)?(?:if\s+not\s+exists\s+)?(%s)\s+\w" % NAME, item, re.I)
    if not col or NOT_A_COLUMN.match(item):
        return
    name = ident(col.group(1))
    table.columns.add(name)
    off = dialect != "postgres" and re.search(r"\bdisable\b", item[col.end(1):], re.I)
    if re.search(r"\bprimary\s+key\b|\bunique\b", item, re.I) and not off:
        table.indexes.append(("", name))
    if re.search(r"\breferences\b", item, re.I):
        named = re.search(r"\bconstraint\s+(%s)\s+references\b" % NAME, item, re.I)
        _foreign_key(table, ident(named.group(1)) if named else f"{owner}_{name}_fkey", name, item[col.end(1):], file, line, dialect)


def _foreign_key(table: Table, name: str, column: str, rest: str, file: str, line: int, dialect: str) -> None:
    """Without a name, the one Postgres gives."""
    table.foreign_keys.append((name, column, file, line))
    if dialect == "mysql":
        table.indexes.append((name, column))          # InnoDB creates it
    elif dialect != "postgres" and re.search(r"\bdisable\b", rest, re.I):
        table.switch(name, "disable")


def _alter(table: Table, owner: str, action: str, file: str, line: int, dialect: str) -> None:
    """One action of `alter table`."""
    several = re.match(r"^\s*(add(?:\s+column)?|modify|drop|set\s+unused)\s*(?=\()", action, re.I)
    if several:
        for item in split_top(action[several.end() + 1:match_brace(action, several.end(), "(", ")")]):
            if several.group(1).lower().startswith(("add", "modify")):
                _item(table, item, file, line, dialect, owner)
            else:
                table.drop_column(ident(item.strip()))
        return
    state = re.match(r"^\s*(?:alter\s+index|modify\s+constraint)\s+(?P<name>%s)\s[^,]*?\b(?P<state>visible|invisible|enable|disable)\b|"
                     r"^\s*(?P<state2>enable|disable)\s+(?:(?:no)?validate\s+)?constraint\s+(?P<name2>%s)" % (NAME, NAME), action, re.I)
    added = re.match(r"^\s*(?:add|modify)\s+(.*)$", action, re.I | re.S)
    dropped = re.match(r"^\s*drop\s+(constraint|foreign\s+key|index|key)\s+(?:if\s+exists\s+)?(%s)" % NAME, action, re.I)
    column = re.match(r"^\s*(?:drop|set\s+unused)\s+(?:column\s+)?(?:if\s+exists\s+)?(%s)" % NAME, action, re.I)
    if state:
        table.switch(ident(state.group("name") or state.group("name2")), (state.group("state") or state.group("state2")).lower())
    elif added:
        _item(table, added.group(1), file, line, dialect, owner)
    elif dropped and dropped.group(1).lower() in ("index", "key"):
        table.drop(ident(dropped.group(2)))
    elif dropped:
        table.drop_constraint(ident(dropped.group(2)))
    elif column:
        table.drop_column(ident(column.group(1)))
    elif re.match(r"^\s*rename\b", action, re.I):
        table.readable = False


def _not_verified(tables: Dict[str, Table], gone: Set[str], ddl: Any) -> None:
    """The tables a DDL inside a string names are no longer readable."""
    if ddl.group("index") and not ddl.group("indexon"):
        for table in tables.values():
            table.readable &= ident(ddl.group("index")) not in {name for name, _ in table.indexes}
        return
    name = ident(ddl.group("table") or ddl.group("on") or ddl.group("indexon"))
    tables.setdefault(name, Table()).readable = False
    if ddl.group("drop"):
        gone.add(name)


def read_schema(files: List[Tuple[str, str]], dialect: str = "") -> Dict[str, Table]:
    """Tables after applying every .sql file, V2 before V10."""
    tables: Dict[str, Table] = {}
    gone: Set[str] = set()                 # inside PL/SQL: a plain `create table` afterwards starts from zero
    natural = lambda f: [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.findall(r"\d+|\D+", f[0])]  # noqa: E731
    for file, raw in sorted(files, key=natural):
        sql, strings = _lex(raw, dialect)
        dynamic = _dynamic_ddl(sql, strings, dialect)
        for m in DDL.finditer(sql):
            while dynamic and dynamic[0][0] < m.start():
                _not_verified(tables, gone, dynamic.pop(0)[1])
            line = sql.count("\n", 0, m.start()) + 1
            if m.group("table"):
                if ident(m.group("table")) in gone:
                    gone.remove(ident(m.group("table")))
                    tables.pop(ident(m.group("table")), None)
                owner = ident(m.group("table"))
                table = tables.setdefault(owner, Table())
                at = m.end() + 1
                for item in split_top(sql[at:match_brace(sql, m.end(), "(", ")")]):
                    _item(table, item, file, sql.count("\n", 0, at + len(item) - len(item.lstrip())) + 1, dialect, owner)
                    at += len(item) + 1
            elif m.group("on"):
                if (m.group("kind") or "").lower() in NOT_FOR_FILTERS:
                    continue
                close = match_brace(sql, m.end(), "(", ")")
                table, name, first = tables.setdefault(ident(m.group("on")), Table()), ident(m.group("index") or ""), first_key(sql[m.end() + 1:close])
                if m.group("replace"):
                    table.drop(name)
                table.indexes.append((name, first))
                rest = STATEMENT_END.split(sql[close + 1:sql.find(";", close) + 1 or len(sql)], maxsplit=1)[0]
                off = DISABLED.search(rest) if dialect != "postgres" else None
                if off:
                    table.switch(name, off.group(1).lower())
                predicate = re.match(r"[^;]*?\bwhere\b([^;]*)", sql[close + 1:], re.I)
                if predicate:
                    table.partial.append((name, {first} | set(re.findall(r"\w+", predicate.group(1).lower()))))
            elif m.group("alter"):
                table = tables.setdefault(ident(m.group("alter")), Table())
                for action in split_top(m.group("actions"), ACTION):
                    _alter(table, ident(m.group("alter")), action, file, line, dialect)
            elif m.group("alterindex"):
                for table in tables.values():
                    table.switch(ident(m.group("alterindex")), m.group("state").lower())
            elif m.group("dropindex"):
                on = m.group("dropon")
                for table in [t for t in [tables.get(ident(on))] if t] if on else tables.values():
                    table.drop(ident(m.group("dropindex")))
            else:
                tables.pop(ident(m.group("droptable")), None)
                gone.discard(ident(m.group("droptable")))
        for _, ddl in dynamic:
            _not_verified(tables, gone, ddl)
    return tables


def read_entity(src: Any, name: str, code: str) -> Optional[Entity]:
    """Table, columns and annotated indexes of the class `name`; `code` is the file without comments."""
    cls = re.search(r"\b(?:class|record)\s+%s\b" % re.escape(name), src.masked)
    if not cls:
        return None
    start = max(src.masked.rfind(c, 0, cls.start()) for c in ";}") + 1
    head = code[start:cls.start()]
    brace = src.masked.find("{", cls.end())
    body = code[cls.end():match_brace(src.masked, brace) if brace >= 0 else len(code)]
    named = re.search(r"@Table\s*\(\s*(?:[^()]*?\bname\s*=\s*)?\"([^\"]+)\"", head)
    entity = Entity(ident(named.group(1)) if named else snake(name), {}, set(), Table())
    for m in (KOTLIN_FIELD if src.kotlin else JAVA_FIELD).finditer(body):
        notes, prop = m.group(1), m.group(2) if src.kotlin else m.group(3)
        if re.search(r"@(?:\w+:)?(?:One|Many)To(?:One|Many)\b", notes):
            entity.targets[prop] = (re.findall(r"[A-Z]\w*", m.group(3) if src.kotlin else m.group(2)) or [""])[-1]
        linked = bool(re.search(r"@(?:\w+:)?(?:ManyToOne|OneToOne|JoinColumn)\b", notes))
        if re.search(r"@(?:\w+:)?(?:OneToMany|ManyToMany|Transient|ElementCollection)\b|mappedBy", notes):
            continue
        given = re.search(r"@(?:\w+:)?(?:Join)?Column\s*\(\s*(?:[^()]*?\bname\s*=\s*)?\"([^\"]+)\"", notes)
        column = ident(given.group(1)) if given else snake(prop) + ("_id" if linked else "")
        entity.fields[prop] = column
        entity.schema.columns.add(column)
        if linked:
            entity.associations.add(prop)
        if re.search(r"@(?:\w+:)?(?:Id|EmbeddedId|NaturalId)\b|\bunique\s*=\s*true", notes):
            entity.schema.indexes.append(("", column))
    for columns in re.findall(r"columnList\s*=\s*\"([^\"]+)\"|columnNames\s*=\s*[{\[]?\s*\"([^\"]+)\"", head):
        first = re.split(r"[,\s]", (columns[0] or columns[1]).strip())[0]
        entity.schema.indexes.append(("", entity.fields.get(first, ident(first))))
    return entity


# --------------------------------------------------------------------------- queries


def property_column(entity: Entity, path: str) -> str:
    """Column of `customerId`, `customer.id` or `customer`; '' when it belongs to another table."""
    prop = path[:1].lower() + path[1:]
    if prop in entity.fields:
        return entity.fields[prop]
    owner = re.match(r"^(\w+?)(?:\.id|Id|_Id)$", prop)
    if owner and owner.group(1) in entity.associations:
        return entity.fields[owner.group(1)]
    return "" if "." in prop else entity.naming(prop)


def derived_filters(entity: Entity, criteria: str) -> Iterator[List[str]]:
    """Columns of each Or branch of `CustomerIdAndStatus`; only what an index can serve."""
    criteria = re.sub(r"OrderBy[A-Z]\w*$", "", criteria)
    all_ignore = criteria.endswith("AllIgnoreCase")
    criteria = re.sub(r"(?:AllIgnoreCase|AllIgnoringCase)$", "", criteria)
    for branch in re.split(r"Or(?=[A-Z])", criteria):
        columns = []
        for part in re.split(r"And(?=[A-Z])", branch):
            bare = re.sub(r"(?:IgnoreCase|IgnoringCase)$", "", part)
            exact = bare[:1].lower() + bare[1:] in entity.fields
            if not exact and UNUSABLE.search(bare):
                continue
            column = property_column(entity, bare if exact else OPERATOR.sub("", bare) or bare)
            if column:
                columns.append(f"upper({column})" if all_ignore or bare != part else column)
        yield columns


class Branch(NamedTuple):
    """One Or branch of a statement. The query needs an index in one table only: it reaches the others by their keys."""
    filters: Dict[str, List[str]]          # table, entity or association (`Order>items`) → columns
    # Conditions that may serve the query, but are not filters to report. Each is a list of alternatives (`a or b`), and an alternative is a
    # list of (one of `tables`, or "" when not known; column, or "" for the primary key).
    helps: List[List[List[Tuple[str, str]]]]
    tables: List[str]
    write: bool                            # an update or a delete


def sql_filters(sql: str) -> Iterator[Branch]:
    """Of each select/update/delete, subqueries included."""
    sql = re.sub(r"'(%?)(?:''|[^'])*'", r"'\1'", re.sub(r"--[^\n]*", " ", sql)).replace("#{#entityName}", UNKNOWN)
    outer = {m.group(2).lower(): m.group(1) for m in SOURCE.finditer(sql) if m.group(2) and "." not in m.group(1)}
    ctes = {ident(n) for n in re.findall(r"(\w+)\s*(?:\([\w\s,]*\)\s*)?\bas\s+(?:not\s+)?(?:materialized\s+)?\(", sql, re.I)} \
        if re.match(r"\s*with\b", sql, re.I) else set()
    pending = [(sql, False)]
    while pending:
        text, nested = pending.pop()
        while True:   # each subquery is a statement of its own
            sub = re.search(r"\(\s*(?=(?:select|update|delete)\b)", text, re.I)
            if not sub:
                break
            end = match_brace(text, sub.start(), "(", ")")
            pending.append((text[sub.end():end], True))
            text = text[:sub.start()] + " \0 " + text[end + 1:]
        for statement in re.split(r"\bunion(?:\s+all)?\b|\bintersect\b|\bexcept\b", text, flags=re.I):
            head, *rest = re.split(r"\bwhere\b", statement, maxsplit=1, flags=re.I)
            if not rest:
                continue
            origin = re.search(r"\bfrom\b", head, re.I)
            write = bool(re.search(r"(?:^|\0)\s*(?:update|delete)\b", head, re.I))      # \0: after the CTEs
            # the commas of a select list or of a set are not tables
            listed = (re.match(r"\s*update\s+[^,]*?(?=\bset\b)", head, re.I) or [""])[0] + (head[origin.start():] if origin else "")
            sources = JOIN_ON.sub(" ", listed)
            names: Dict[str, str] = {}
            aliases: Set[str] = set()
            optional: Set[str] = set()
            for m in SOURCE.finditer(sources):
                alias = (m.group(2) or "").lower()
                parent, _, path = m.group(1).partition(".")           # `o.items` of JPQL, or `public.orders`
                above = names.get(parent.lower()) or nested and outer.get(parent.lower())
                if alias and alias not in NOT_AN_ALIAS:
                    aliases.add(alias)
                else:
                    alias = ident(m.group(1))
                names[alias] = f"{above}>{path}" if path and above else m.group(1)
                if OPTIONAL.search(sources, max(0, m.start() - 20), m.start()):
                    optional.add(alias)
            if ("\0" in sources or FUNCTION.search(sources)) and names or len(names) > 1 and any(ident(t) in ctes for t in names.values()):
                continue                                              # joined to a subquery, which may be where the query enters
            only = next(iter(names.values())) if len(names) == 1 else None

            def read(part: str) -> Optional[Tuple[str, str, bool]]:
                """(table, column, whether it is a filter to report) of a predicate an index can serve."""
                part = GIVEN_FIRST.sub(r"\1 = ?", part.strip())
                p = PREDICATE.match(part)
                if not p or bool(p.group(1)) != bool(p.group(3)) or re.match(r"like", p.group(4), re.I) and "%" in p.group(5)[:3]:
                    return None                                       # or a pattern that starts with %
                owner, _, column = p.group(2).partition(".")
                if not column or owner.lower() not in names:
                    owner, column = "", p.group(2)
                elif p.group(4).lower().startswith("is") and owner.lower() in optional:
                    return None                                       # the rows of the other table with nothing on this side
                if p.group(2).lower() in aliases and p.group(4).lower() in ("=", "in"):
                    return names[p.group(2).lower()], "", False       # `c = :customer`: by the primary key
                other = re.match(r"([A-Za-z_]\w*)\.([\w.]+)", p.group(5))
                if other:                                             # a join; inside a subquery, one side comes from outside
                    if not nested or p.group(4) != "=" or owner and other.group(1).lower() in names:
                        return None
                    if other.group(1).lower() in names:
                        owner, column = other.groups()
                table = names.get(owner.lower()) if owner else only
                while table and owner and column.count(".") > column.lower().endswith(".id"):      # `o.customer.email` is a join too
                    step, _, column = column.partition(".")
                    table += ">" + step
                return table or "", f"{p.group(1).lower()}({column})" if p.group(1) else column, bool(table) and not other

            def group(part: str) -> List[List[Tuple[str, str]]]:
                """The alternatives of `(a or b and c)`, or of a single predicate."""
                part = part.strip()
                if part[:1] == "(" and match_brace(part, 0, "(", ")") == len(part) - 1:
                    return [[f[:2] for f in map(read, split_top(one, r"\band\b")) if f] for one in split_top(part[1:-1], r"\bor\b")]
                f = read(part)
                return [[f[:2]]] if f else []

            joined, lower = [], listed.lower()
            for on in JOIN_ON.finditer(listed):
                join = lower.rfind("join", 0, on.start())
                if join >= 0 and not OPTIONAL.search(listed, max(0, join - 20), join):
                    joined += [group(part) for part in split_top(on.group(1), r"\band\b")]
            where = re.sub(r"\bbetween\s+\S+\s+and\s+", "between ", CLAUSE_END.split(rest[0], maxsplit=1)[0], flags=re.I)
            for text_of in split_top(where, r"\bor\b"):
                branch = Branch({}, list(joined), list(names.values()), write)
                for part in split_top(text_of, r"\band\b"):
                    f = read(part)
                    if f and f[2] and ident(f[0]) not in ctes:
                        branch.filters.setdefault(f[0], []).append(f[1])
                    else:
                        branch.helps.append(group(part))
                yield branch


def literal_statements(code: str) -> Iterator[Tuple[int, str]]:
    """(position, SQL) of each literal, already joined; one glued to a variable is left out: the rest is unknown."""
    for m in LITERALS.finditer(code):
        if re.match(r"\s*\+", code[m.end():]) or re.search(r"\+\s*$", code[:m.start()]):
            continue
        text = "".join(p[3:-3] if p.startswith('"""') else re.sub(r"\\[nrt]", " ", p[1:-1]).replace('\\"', '"')
                       for p in re.findall(LITERAL, m.group(0)))
        if re.match(r"\s*(?:select|update|delete|with|from)\s", text, re.I) and "${" not in text:
            yield m.start(), text


def interfaces(src: Any) -> Iterator[Tuple[str, int, int]]:
    """(name, start, end) of the body of each interface."""
    # a Kotlin interface may have no body: the next declaration is not part of it
    for m in re.finditer(r"\binterface\s+(\w+)(?:(?!\b(?:interface|(?<!:)class|object|fun)\b)[^{])*\{", src.masked):
        yield m.group(1), m.end(), match_brace(src.masked, m.end() - 1)


# What follows the parameters of a method that has a body: `throws X {`; in Kotlin `: Type {` or `: Type =`.
BODY = {False: re.compile(r"\s*(?:throws\b[\w.,\s]{1,200})?\{"),
        True: re.compile(r"\s*(?::(?:(?!\b(?:fun|val|var|class|object|companion|interface|override|suspend)\b)[\w\s.<>,?*]){1,200})?[={]")}


def derived_methods(src: Any, start: int, end: int) -> Iterator[Tuple[str, int, str]]:
    """(criteria, position, what comes before it in the declaration) of each `findBy...` of the interface body.

    A method with a body derives no query, and neither do the calls inside it."""
    declared, at = [], start                          # the text of the interface outside the inner blocks
    brace = src.masked.find("{", start, end)
    while brace >= 0:
        close = min(match_brace(src.masked, brace), end)
        declared += [src.masked[at:brace + 1], " " * (close - brace - 1)]
        at, brace = close, src.masked.find("{", max(close, brace + 1), end)
    text = "".join(declared) + src.masked[at:end]
    if src.kotlin:                                    # its annotations come before its own `fun`
        funs = [(start, start)] + [m.span() for m in re.compile(r"\bfun\b").finditer(src.masked, start, end)]
        at = 0
    for d in DERIVED.finditer(src.masked, start, end):
        opener = d.end() - 1 - start
        if text[opener:opener + 1] != "(" or BODY[src.kotlin].match(text, match_brace(text, opener, "(", ")") + 1):
            continue
        if src.kotlin:
            while at + 1 < len(funs) and funs[at + 1][1] <= d.start():
                at += 1
            if at and "(" not in src.masked[funs[at][1]:d.start()]:      # else it is a call, as in `fun a() = findByB(x)`
                yield d.group(1), d.start(), src.masked[funs[at - 1][1]:funs[at][0]]
        else:
            own = max(start, src.masked.rfind(";", start, d.start()) + 1, src.masked.rfind("}", start, d.start()) + 1)
            yield d.group(1), d.start(), src.masked[own:d.start()]


# --------------------------------------------------------------------------- comparison


def find_missing(sources: List[Any], clean: Dict[str, str], repos: Dict[str, Tuple[str, str]], sql_files: List[Tuple[str, str]],
                 elsewhere: Set[str], annotations_apply: bool, dialect: str) -> Tuple[List[Missing], List[str]]:
    """(filters without an index, queried tables whose schema is not readable).

    `clean`: file → text without comments. `repos`: the relational ones, repo_key → (file, name) of the entity. `elsewhere`: tables changed by a changelog that is not .sql."""
    tables = read_schema(sql_files, dialect)
    entities: Dict[Tuple[str, str], Entity] = {}      # by (file, name): a document may have the name of a JPA entity
    for src in sources:
        for name in re.findall(r"\b(?:class|record)\s+(\w+)", src.masked):
            if (src.rel, name) in repos.values() or is_entity(src, name):
                entity = read_entity(src, name, clean[src.rel])
                if entity:
                    entities[src.rel, name] = entity
    if annotations_apply:
        for entity in entities.values():
            table = tables.setdefault(entity.table, Table())
            table.columns |= entity.schema.columns
            table.indexes += entity.schema.indexes
    for name in elsewhere:
        tables.setdefault(name, Table()).readable = False

    found: Dict[Tuple[str, Tuple[str, ...]], Missing] = {}
    unread: Set[str] = set()

    def check(table_name: str, columns: List[str], src: Any, pos: int, write: bool = False, enters_elsewhere: bool = False) -> None:
        columns = list(dict.fromkeys(columns))
        table = tables.get(table_name)
        if not columns:
            return
        if not table or not table.columns or not table.readable:
            unread.add(table_name)
            return
        bare = [re.sub(r"^\w+\((.*)\)$", r"\1", c) for c in columns]
        if any(c not in table.columns for c in bare) or table.covers(columns) or enters_elsewhere:
            return
        key = (table_name, tuple(sorted(columns)))
        if key in found:
            found[key].others += 1
            found[key].write |= write
            found[key].columns = min(found[key].columns, columns)     # the message does not depend on which query comes first
            return
        declared = any(e.table == table_name and e.schema.covers(columns) for e in entities.values())
        found[key] = Missing(table_name, columns, src.rel, src.line_at(pos), all(FEW_VALUES.search(c) for c in bare), annotated=declared,
                             write=write, by_foreign_key=any(c in table.foreign_key_columns() for c in columns))

    def named(name: str, src: Any) -> Tuple[Optional[Entity], bool]:
        """(entity a JPQL query in `src` calls `name`, whether more than one fits)."""
        files = [file for file, entity in entities if entity == name]
        if len(files) < 2:
            return entities[files[0], name] if files else None, False
        owner = entity_source(src, name, [s for s in sources if s.rel in files])
        return entities[owner.rel, name] if owner else None, owner is None

    def physical(name: str, columns: List[str], src: Any) -> Optional[Tuple[str, List[str]]]:
        """(table, columns) in the database; None when an entity, an association or a property is not known."""
        name, *path = name.split(">")
        entity, ambiguous = named(name, src)
        for step in ".".join(path).split(".") if path else ():
            entity, ambiguous = named(entity.targets.get(step, ""), src) if entity else (None, True)
        if ambiguous or path and not entity or name == UNKNOWN:
            return None
        if not entity:
            return ident(name), [re.sub(r"[\"`]", "", c).lower() for c in columns]
        out = [re.sub(r"[\w.]+(?=\)|$)", lambda c: property_column(entity, c.group(0)), c, count=1) if "(" not in c else
               re.sub(r"\(([\w.]+)\)", lambda c: "(%s)" % property_column(entity, c.group(1)), c) for c in columns]
        return (entity.table, out) if all(c and "()" not in c for c in out) else None

    def serves(owner: str, column: str, among: List[str], src: Any) -> bool:
        places = [physical(name, [column], src) for name in ([owner] if owner else among)] if column else []
        return not column or any(p and p[0] in tables and tables[p[0]].covers(p[1]) for p in places)

    def lacks_index(name: str, columns: List[str]) -> bool:
        table = tables.get(name)
        return bool(table and table.readable and not table.covers(columns) and
                    all(re.sub(r"^\w+\((.*)\)$", r"\1", c) in table.columns for c in columns))

    for src in sources:
        code = clean[src.rel]
        for interface, start, end in interfaces(src):
            entity = entities.get(repos.get(repo_key(src, interface), ("", "")))
            for criteria, pos, before in derived_methods(src, start, end) if entity else ():
                if "@Query" in before:
                    continue
                for columns in derived_filters(entity, criteria):      # deleteBy too: it selects, then deletes by id
                    check(entity.table, columns, src, pos)
        for pos, sql in literal_statements(code):
            for branch in sql_filters(sql):
                filters = [physical(name, columns, src) for name, columns in branch.filters.items()]
                # with more than one table, what is not known about one may be the index that serves the query
                enters = any(h and all(any(serves(*p, branch.tables, src) for p in one) for one in h) for h in branch.helps) or \
                    len({*branch.tables, *branch.filters}) > 1 and not all(f and lacks_index(*f) for f in filters)
                for f in filters:
                    if f:
                        check(f[0], f[1], src, pos, branch.write, enters)
    out = list(found.values())
    reported = {(m.table, c) for m in out for c in m.columns}
    for name, table in tables.items():
        for column, (file, line) in table.foreign_key_columns().items():
            if dialect != "mysql" and table.readable and not table.covers([column]) and (name, column) not in reported:
                out.append(Missing(name, [column], file, line, False, foreign_key=True))
    return out, sorted(unread)
