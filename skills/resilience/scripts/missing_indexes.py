"""Queries that filter by a column no index starts with (RES-DB-03). Used by scan_risks.py.

Schema: the project's .sql files, in version order. The JPA annotations (@Index, unique = true) count only when
Hibernate creates the schema (ddl-auto create/create-drop/update): with Flyway or Liquibase they create nothing.
Queries: derived methods of Spring Data repositories, and SQL/JPQL in string literals (@Query, JdbcTemplate).

It stays silent about what it cannot read: a column it does not find in the table, a query built with variables,
criteria/QueryDSL. A queried table whose DDL is not in the repository, or runs inside PL/SQL, is listed as not verified.
The syntax of every dialect is read in any project, except for what means something else in another one (`#` in MySQL).
An index counts when its first column is in the filter, or when it is partial and its columns and predicate hold the
whole filter. Whether the query implies the predicate of a partial index is not checked.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from error_paths import match_brace
from stores import entity_source, is_entity, repo_key

NAME = r"[\w.\"`\[\]]+"
COMMENTS = re.compile(r"('(?:''|[^'])*')|--[^\n]*|/\*.*?\*/", re.S)
MYSQL_COMMENTS = re.compile(r"('(?:''|\\.|[^'\\])*')|--[^\n]*|#[^\n]*|/\*.*?\*/", re.S)
DDL = re.compile(
    r"\bcreate\s+(?:\w+\s+){0,2}?table\s+(?:if\s+not\s+exists\s+)?(?P<table>%(n)s)\s*(?=\()|"
    r"\bcreate\s+(?:(?P<kind>\w+)\s+)?index\s+(?:concurrently\s+)?(?:if\s+not\s+exists\s+)?(?:(?!on\s)(?P<index>%(n)s)\s+)?"
    r"(?:using\s+\w+\s+)?on\s+(?:only\s+)?(?P<on>%(n)s)\s*(?:using\s+\w+\s*)?(?=\()|"
    r"\balter\s+table\s+(?:if\s+exists\s+)?(?:only\s+)?(?P<alter>%(n)s)\s+(?P<actions>(?:(?!\n[ \t]*/[ \t]*(?:\n|$))[^;])*)|"
    r"\bdrop\s+index\s+(?:concurrently\s+)?(?:if\s+exists\s+)?(?P<dropindex>%(n)s)|"
    r"\bdrop\s+table\s+(?:if\s+exists\s+)?(?P<droptable>%(n)s)" % {"n": NAME}, re.I)
# What a string that PL/SQL executes does to a table or an index.
DYNAMIC_DDL = re.compile(
    r"^\W*(?:(?:(?P<drop>drop)|create|alter)\s+(?:\w+\s+){0,3}?table\s+(?:if\s+(?:not\s+)?exists\s+)?(?P<table>%(n)s)|"
    r"create\s+(?:\w+\s+)?index\s+(?:if\s+not\s+exists\s+)?%(n)s\s+on\s+(?P<on>%(n)s)|"
    r"(?:drop|alter)\s+index\s+(?:if\s+exists\s+)?(?P<index>%(n)s))" % {"n": NAME}, re.I)
# Oracle takes several clauses without a comma: `add (...) modify (...) add constraint ...`.
ACTION = r",|(?=\b(?:(?:add|modify)\s*\(|add\s+constraint\b))"
NOT_FOR_FILTERS = ("fulltext", "spatial")
TABLE_KEY = re.compile(
    r"^(?:constraint\s+(?P<name>%s)\s+)?(?:primary\s+key|unique(?:\s+(?:key|index))?|(?:(?P<kind>fulltext|spatial)\s+)?(?:key|index))"
    r"\s*(?P<key>(?!\()%s)?\s*(?:using\s+\w+\s*)?(?=\()" % (NAME, NAME), re.I)
FOREIGN_KEY = re.compile(r"^(?:constraint\s+%s\s+)?foreign\s+key\s*(?:%s\s*)?\(\s*(%s)" % (NAME, NAME, NAME), re.I)
NOT_A_COLUMN = re.compile(r"^(?:constraint|check|exclude|like|period|partition)\b", re.I)
# A filter an ordinary index can serve, at the start of the predicate: `col = ?`, `lower(col) = ?`, `col in (...)`.
PREDICATE = re.compile(
    r"^(?:(lower|upper)\s*\(\s*)?([A-Za-z_\"`][\w.\"`]*)\s*(\))?\s*(=|<=|>=|<(?!>)|>|in\b|between\b|like\b|is\s+null\b)\s*(.*)$",
    re.I | re.S)
CLAUSE_END = re.compile(r"\b(?:group\s+by|order\s+by|having|limit|offset|fetch|for\s+(?:no\s+key\s+)?(?:update|share)|returning|window)\b", re.I)
SOURCE = re.compile(r"(?:\bfrom|\bjoin|^\s*update|,)\s+(?:only\s+)?([A-Za-z_\"`][\w.\"`]*)(?:\s+(?:as\s+)?(\w+))?", re.I)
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
KOTLIN_FIELD = re.compile(ANNOTATIONS + r"(?:(?:private|protected|override|lateinit|open)\s+)*va[lr]\s+(\w+)\s*:\s*(\w+)")


@dataclass
class Table:
    columns: Set[str] = field(default_factory=set)
    indexes: List[Tuple[str, str]] = field(default_factory=list)            # (name, first column or expression)
    partial: List[Tuple[str, Set[str]]] = field(default_factory=list)       # (name, first column + words of the predicate)
    foreign_keys: Dict[str, Tuple[str, int]] = field(default_factory=dict)  # column → where it is declared
    readable: bool = True                                                   # False: renamed, or altered outside .sql

    def covers(self, columns: List[str]) -> bool:
        return any(first in columns for _, first in self.indexes) or any(set(columns) <= words for _, words in self.partial)

    def drop(self, name: str) -> None:
        self.indexes = [i for i in self.indexes if i[0] != name]
        self.partial = [i for i in self.partial if i[0] != name]


@dataclass
class Entity:
    table: str
    fields: Dict[str, str]                 # property → column
    associations: Set[str]
    schema: Table                          # what the annotations declare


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


def ident(raw: str) -> str:
    return raw.split(".")[-1].strip("\"`[]").lower()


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


def _clean(sql: str, dialect: str, strings: bool = False) -> str:
    """Without comments and, unless `strings`, without the content of strings; positions kept."""
    def blank(m: Any) -> str:
        if m.group(1):
            return m.group(0) if strings else re.sub(r"[^\n']", " ", m.group(0))
        return re.sub(r"[^\n]", " ", m.group(0))
    return (MYSQL_COMMENTS if dialect == "mysql" else COMMENTS).sub(blank, sql)


def _dynamic_ddl(sql: str, dialect: str) -> List[Any]:
    """DDL in strings of a file that has `execute immediate`. Whether and when it runs is not known."""
    text = _clean(sql, dialect, strings=True)
    if not re.search(r"\bexecute\s+immediate\b", _clean(sql, dialect), re.I):
        return []
    literals = (m for m in (MYSQL_COMMENTS if dialect == "mysql" else COMMENTS).finditer(text) if m.group(1))
    return [(m.start(), ddl) for m in literals for ddl in [DYNAMIC_DDL.match(m.group(1))] if ddl]


def _item(table: Table, item: str, file: str, line: int) -> None:
    """One entry of `create table (...)`, or what comes after `add` in `alter table`."""
    item = item.strip()
    key = TABLE_KEY.match(item)
    if key:
        if (key.group("kind") or "").lower() in NOT_FOR_FILTERS:
            return
        inside = item[key.end() + 1:match_brace(item, key.end(), "(", ")")]
        table.indexes.append((ident(key.group("name") or key.group("key") or ""), first_key(inside)))
        return
    fk = FOREIGN_KEY.match(item)
    if fk:
        table.foreign_keys[ident(fk.group(1))] = (file, line)
        return
    col = re.match(r"^(?:column\s+)?(?:if\s+not\s+exists\s+)?(%s)\s+\w" % NAME, item, re.I)
    if not col or NOT_A_COLUMN.match(item):
        return
    name = ident(col.group(1))
    table.columns.add(name)
    if re.search(r"\bprimary\s+key\b|\bunique\b", item, re.I):
        table.indexes.append(("", name))
    if re.search(r"\breferences\b", item, re.I):
        table.foreign_keys[name] = (file, line)


def _not_verified(tables: Dict[str, Table], gone: Set[str], ddl: Any) -> None:
    """The tables a DDL inside PL/SQL names are no longer readable."""
    if ddl.group("index"):
        for table in tables.values():
            table.readable &= ident(ddl.group("index")) not in {name for name, _ in table.indexes}
        return
    name = ident(ddl.group("table") or ddl.group("on"))
    tables.setdefault(name, Table()).readable = False
    if ddl.group("drop"):
        gone.add(name)


def read_schema(files: List[Tuple[str, str]], dialect: str = "") -> Dict[str, Table]:
    """Tables after applying every .sql file, V2 before V10."""
    tables: Dict[str, Table] = {}
    gone: Set[str] = set()                 # inside PL/SQL: a plain `create table` afterwards starts from zero
    natural = lambda f: [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.findall(r"\d+|\D+", f[0])]  # noqa: E731
    for file, raw in sorted(files, key=natural):
        sql = _clean(raw, dialect)
        dynamic = _dynamic_ddl(raw, dialect)
        for m in DDL.finditer(sql):
            while dynamic and dynamic[0][0] < m.start():
                _not_verified(tables, gone, dynamic.pop(0)[1])
            line = sql.count("\n", 0, m.start()) + 1
            if m.group("table"):
                if ident(m.group("table")) in gone:
                    gone.remove(ident(m.group("table")))
                    tables.pop(ident(m.group("table")), None)
                table = tables.setdefault(ident(m.group("table")), Table())
                at = m.end() + 1
                for item in split_top(sql[at:match_brace(sql, m.end(), "(", ")")]):
                    _item(table, item, file, sql.count("\n", 0, at + len(item) - len(item.lstrip())) + 1)
                    at += len(item) + 1
            elif m.group("on"):
                if (m.group("kind") or "").lower() in NOT_FOR_FILTERS:
                    continue
                close = match_brace(sql, m.end(), "(", ")")
                table, name, first = tables.setdefault(ident(m.group("on")), Table()), ident(m.group("index") or ""), first_key(sql[m.end() + 1:close])
                table.indexes.append((name, first))
                predicate = re.match(r"[^;]*?\bwhere\b([^;]*)", sql[close + 1:], re.I)
                if predicate:
                    table.partial.append((name, {first} | set(re.findall(r"\w+", predicate.group(1).lower()))))
            elif m.group("alter"):
                table = tables.setdefault(ident(m.group("alter")), Table())
                for action in split_top(m.group("actions"), ACTION):
                    several = re.match(r"^\s*(?:add|modify)\s*(?=\()", action, re.I)
                    modified = re.match(r"^\s*modify\s+(.*)$", action, re.I | re.S)
                    added = re.match(r"^\s*add\s+(.*)$", action, re.I | re.S)
                    dropped = re.match(r"^\s*drop\s+(?:constraint|index|key)\s+(?:if\s+exists\s+)?(%s)" % NAME, action, re.I)
                    if several:
                        for item in split_top(action[several.end() + 1:match_brace(action, several.end(), "(", ")")]):
                            _item(table, item, file, line)
                    elif added or modified:
                        _item(table, (added or modified).group(1), file, line)
                    elif dropped:
                        table.drop(ident(dropped.group(1)))
                    elif re.match(r"^\s*rename\b", action, re.I):
                        table.readable = False
            elif m.group("dropindex"):
                for table in tables.values():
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
    return "" if "." in prop else snake(prop)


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


def sql_filters(sql: str) -> Iterator[Tuple[str, List[str], bool]]:
    """(table or entity, columns, whether it is an update or a delete) of each Or branch of each select/update/delete, subqueries included."""
    sql = re.sub(r"'(%?)(?:''|[^'])*'", r"'\1'", re.sub(r"--[^\n]*", " ", sql))
    ctes = {ident(n) for n in re.findall(r"(\w+)\s+as\s+(?:not\s+)?(?:materialized\s+)?\(", sql, re.I)} \
        if re.match(r"\s*with\b", sql, re.I) else set()
    pending = [sql]
    while pending:
        text = pending.pop()
        while True:   # each subquery is a statement of its own
            sub = re.search(r"\(\s*(?=(?:select|update|delete)\b)", text, re.I)
            if not sub:
                break
            end = match_brace(text, sub.start(), "(", ")")
            pending.append(text[sub.end():end])
            text = text[:sub.start()] + " \0 " + text[end + 1:]
        for statement in re.split(r"\bunion(?:\s+all)?\b|\bintersect\b|\bexcept\b", text, flags=re.I):
            head, *rest = re.split(r"\bwhere\b", statement, maxsplit=1, flags=re.I)
            if not rest:
                continue
            origin = re.search(r"\bfrom\b", head, re.I)
            write = bool(re.search(r"(?:^|\0)\s*(?:update|delete)\b", head, re.I))      # \0: after the CTEs
            # the commas of a select list or of a set are not tables
            listed = head[origin.start():] if origin else (re.match(r"\s*update\s+[^,]*?(?=\bset\b)", head, re.I) or [""])[0]
            names: Dict[str, str] = {}
            for m in SOURCE.finditer(re.sub(r"\bon\b.*?(?=\bjoin\b|\bleft\b|\binner\b|$)", " ", listed, flags=re.I | re.S)):
                alias = (m.group(2) or "").lower()
                names[alias if alias and alias not in NOT_AN_ALIAS else ident(m.group(1))] = m.group(1)
            only = next(iter(names.values())) if len(names) == 1 and "\0" not in listed else None
            where = re.sub(r"\bbetween\s+\S+\s+and\s+", "between ", CLAUSE_END.split(rest[0], maxsplit=1)[0], flags=re.I)
            for branch in split_top(where, r"\bor\b"):
                found: Dict[str, List[str]] = {}
                for part in split_top(branch, r"\band\b"):
                    p = PREDICATE.match(part.strip())
                    if not p or bool(p.group(1)) != bool(p.group(3)):
                        continue
                    if re.match(r"[A-Za-z_]\w*\.\w+", p.group(5)) or re.match(r"like", p.group(4), re.I) and "%" in p.group(5)[:3]:
                        continue   # join condition, or a pattern that starts with %
                    owner, _, column = p.group(2).partition(".")
                    if not column or owner.lower() not in names:
                        owner, column = "", p.group(2)
                    table = names.get(owner.lower()) if owner else only
                    if table and ident(table) not in ctes:
                        found.setdefault(table, []).append(f"{p.group(1).lower()}({column})" if p.group(1) else column)
                yield from ((table, columns, write) for table, columns in found.items())


def literal_statements(code: str) -> Iterator[Tuple[int, str]]:
    """(position, SQL) of each literal, already joined; one glued to a variable is left out: the rest is unknown."""
    for m in LITERALS.finditer(code):
        if re.match(r"\s*\+", code[m.end():]) or re.search(r"\+\s*$", code[:m.start()]):
            continue
        text = "".join(p[3:-3] if p.startswith('"""') else re.sub(r"\\[nrt]", " ", p[1:-1]).replace('\\"', '"')
                       for p in re.findall(LITERAL, m.group(0)))
        if re.match(r"\s*(?:select|update|delete|with|from)\s", text, re.I) and "${" not in text:
            yield m.start(), text


# --------------------------------------------------------------------------- comparison


def find_missing(sources: List[Any], clean: Dict[str, str], repos: Dict[str, Tuple[str, str]], sql_files: List[Tuple[str, str]],
                 elsewhere: Set[str], annotations_apply: bool, dialect: str) -> Tuple[List[Missing], List[str]]:
    """(filters without an index, queried tables whose schema is not readable).

    `clean`: file → text without comments. `repos`: the relational ones, repo_key → (file, name) of the entity. `elsewhere`: tables changed by a changelog that is not .sql."""
    tables = read_schema(sql_files, dialect)
    indexes_foreign_keys = dialect == "mysql"         # InnoDB creates the index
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

    def check(table_name: str, columns: List[str], src: Any, pos: int, write: bool = False) -> None:
        columns = list(dict.fromkeys(columns))
        table = tables.get(table_name)
        if not columns:
            return
        if not table or not table.columns or not table.readable:
            unread.add(table_name)
            return
        bare = [re.sub(r"^\w+\((.*)\)$", r"\1", c) for c in columns]
        if any(c not in table.columns for c in bare) or table.covers(columns) or \
                indexes_foreign_keys and any(c in table.foreign_keys for c in columns):
            return
        key = (table_name, tuple(sorted(columns)))
        if key in found:
            found[key].others += 1
            found[key].write |= write
            return
        declared = any(e.table == table_name and e.schema.covers(columns) for e in entities.values())
        found[key] = Missing(table_name, columns, src.rel, src.line_at(pos), all(FEW_VALUES.search(c) for c in bare), annotated=declared,
                             write=write)

    def named(name: str, src: Any) -> Tuple[Optional[Entity], bool]:
        """(entity a JPQL query in `src` calls `name`, whether more than one fits)."""
        files = [file for file, entity in entities if entity == name]
        if len(files) < 2:
            return entities[files[0], name] if files else None, False
        owner = entity_source(src, name, [s for s in sources if s.rel in files])
        return entities[owner.rel, name] if owner else None, owner is None

    for src in sources:
        code = clean[src.rel]
        # a Kotlin interface may have no body: the next declaration is not part of it
        for m in re.finditer(r"\binterface\s+(\w+)(?:(?!\b(?:interface|(?<!:)class|object|fun)\b)[^{])*\{", src.masked):
            entity = entities.get(repos.get(repo_key(src, m.group(1)), ("", "")))
            if not entity:
                continue
            end = match_brace(src.masked, m.end() - 1)
            for d in DERIVED.finditer(src.masked, m.end(), end):
                before = src.masked[m.end():d.start()]
                own = re.split(r"\bfun\b", before)[-2:-1] if src.kotlin else re.split(r"[;}]", before)[-1:]
                if own and "@Query" in own[0]:
                    continue
                for columns in derived_filters(entity, d.group(1)):      # deleteBy too: it selects, then deletes by id
                    check(entity.table, columns, src, d.start())
        for pos, sql in literal_statements(code):
            for name, columns, write in sql_filters(sql):
                entity, ambiguous = named(name, src)
                if ambiguous:
                    continue
                if entity:
                    columns = [re.sub(r"[\w.]+(?=\)|$)", lambda c: property_column(entity, c.group(0)), c, count=1) if "(" not in c else
                               re.sub(r"\(([\w.]+)\)", lambda c: "(%s)" % property_column(entity, c.group(1)), c) for c in columns]
                    check(entity.table, [c for c in columns if c and "()" not in c], src, pos, write)
                else:
                    check(ident(name), [re.sub(r"[\"`]", "", c).lower() for c in columns], src, pos, write)
    out = list(found.values())
    if not indexes_foreign_keys:
        reported = {(m.table, c) for m in out for c in m.columns}
        for name, table in tables.items():
            for column, (file, line) in table.foreign_keys.items():
                if table.readable and not table.covers([column]) and (name, column) not in reported:
                    out.append(Missing(name, [column], file, line, False, foreign_key=True))
    return out, sorted(unread)
