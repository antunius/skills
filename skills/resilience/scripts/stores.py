"""Which data stores a project uses, and which one each repository belongs to. Used by scan_risks.py.

Evidence of a store, any of them: a JDBC/R2DBC URL or driver class in the configuration, the store's own Spring keys, its
driver or starter in the build files, its types in the code. Test dependencies, commented-out code and versions that are
only managed (dependencyManagement, constraints) are not evidence.
Not seen: a dependency held in a variable, an artifactId or a scope that comes from a property or from a parent POM, and what a
convention plugin adds.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import takewhile
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from error_paths import match_brace

RELATIONAL = ("postgres", "mysql", "oracle")          # mariadb is reported as mysql

URL = re.compile(r"\b(?:jdbc(?:-secretsmanager)?|r2dbcs?):(?:[\w-]+:)?(mysql|mariadb|postgres(?:ql)?|oracle):", re.I)
DRIVER_CLASS = {"mysql": re.compile(r"\bcom\.mysql\.|\borg\.mariadb\."), "oracle": re.compile(r"\boracle\.jdbc\."),
                "postgres": re.compile(r"\borg\.postgresql\.")}
SPRING_KEY = re.compile(r"^spring\.(?:data\.)?(mongodb|redis|elasticsearch)(?:\.|$)")
ARTIFACT = {store: re.compile(rx) for store, rx in {
    "mysql": r"mysql-connector-(?:java|j)|mariadb-java-client|aws-mysql-jdbc|r2dbc-(?:mysql|mariadb)",
    "oracle": r"ojdbc\d+(?:-production)?|oracle-r2dbc",
    "postgres": r"postgresql|r2dbc-postgresql",
    "mongodb": r"spring-boot-starter-(?:data-)?mongodb(?:-reactive)?|spring-data-mongodb|mongodb-driver-[\w-]+|mongo-java-driver",
    "redis": r"spring-boot-starter-data-redis(?:-reactive)?|spring-data-redis|lettuce-core|jedis|redisson(?:-spring-boot-starter)?",
    "elasticsearch": r"spring-boot-starter-(?:data-)?elasticsearch|spring-data-elasticsearch|elasticsearch(?:-java|-rest\d?[\w-]*client)?",
}.items()}
TYPE = {store: re.compile(rx) for store, rx in {
    "mongodb": r"\b(?:Reactive)?Mongo(?:Template|Operations|Repository|Client|DatabaseFactory)\b|"
               r"\borg\.springframework\.data\.mongodb\b|\bcom\.mongodb\.",
    "redis": r"\b(?:String|Reactive\w*)?RedisTemplate\b|\bRedis(?:Operations|ConnectionFactory|CacheManager)\b|@RedisHash\b|"
             r"\bLettuceConnectionFactory\b|\bRedisson\w*Client\b|\bJedis(?:Pool|Pooled|Cluster)?\b|\borg\.springframework\.data\.redis\b",
    "elasticsearch": r"\b(?:Reactive)?Elasticsearch(?:Operations|Template|RestTemplate|Repository|Client|AsyncClient)\b|"
                     r"\borg\.springframework\.data\.elasticsearch\b|\bco\.elastic\.clients\b|\borg\.elasticsearch\.client\b",
}.items()}

XML_NOT_USED = re.compile(r"<!--.*?-->|<plugin>.*?</plugin>|<exclusions>.*?</exclusions>", re.S)
XML_MANAGED = re.compile(r"<dependencyManagement>.*?</dependencyManagement>", re.S)
CODE_COMMENT = re.compile(r"(\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')|//[^\n]*|/\*.*?\*/", re.S)
TOML_COMMENT = re.compile(r"(\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*')|#[^\n]*")
# Blocks of a Gradle file that put nothing in the application.
GRADLE_NOT_USED = re.compile(r"\b(?:constraints|dependencyManagement|buildscript|pluginManagement|testing)\s*\{")
GRADLE_DEPENDENCY = re.compile(r"(?:^|[{;])\s*([\"']?)(\w+)\1[ \t]*(?:(?P<paren>\()\s*)?"
                               r"(?=[\"'\[]|(?:group|name)\s*[:=]|(?:enforcedP|p)latform\b|[A-Za-z]\w*\.\w)", re.M)
GRADLE_BLOCK = re.compile(r"\bdependencies\s*(?=\{)")
GRADLE_TEST = re.compile(r"^test|[a-z]Test[A-Z]")

# How the parent of a repository interface names its store; "" is a store this scan has no rules for.
PARENT = [(re.compile(rx), store) for rx, store in (
    (r"Mongo", "mongodb"), (r"Elasticsearch", "elasticsearch"), (r"Redis", "redis"), (r"Jpa|Jdbc|R2dbc", "relational"),
    (r"Cassandra|Couchbase|Neo4j|Dynamo|Cosmos|Gemfire|KeyValue|Ldap", ""))]
OTHER_MAPPING = re.compile(r"\borg\.springframework\.data\.(?:cassandra|couchbase|neo4j|gemfire|keyvalue|ldap)\b|\bcom\.azure\.spring\.data\.cosmos\b")
BEFORE_CLASS = re.compile(r"(?:@[\w.:]+|(?<![\w-])(?:public|protected|private|internal|final|abstract|open|data|static|sealed|non-sealed|"
                          r"strictfp|inner|value))$")

LOCAL = {"dev", "development", "local", "localhost", "test", "tests", "docker", "compose", "docker-compose"}


@dataclass
class Stores:
    names: List[str]                                  # sorted; also mongodb, redis, elasticsearch
    dialect: str                                      # one of RELATIONAL, "" when none or several


@dataclass
class Hit:
    """A finding of the rules of one store; `fix` is a key of FIX in scan_risks.py."""
    rule: str
    severity: str
    file: str
    line: int
    message: str
    fix: str
    confidence: str = "medium"


def resolved(value: Any) -> Optional[str]:
    """`${X:default}` → `default`; `${X}` → None; text with a placeholder inside → as written."""
    if value is None:
        return None
    text = str(value).lower() if isinstance(value, bool) else str(value).strip()
    if not text.startswith("${") or not text.endswith("}") or match_brace(text, 1) != len(text) - 1:
        return text
    _, has_default, default = text[2:-1].partition(":")
    return resolved(default) if has_default else None


def local_only(entry: Any) -> bool:
    """A configuration only for a developer's machine or a test. `!dev` is not."""
    return bool(entry.profile) and all(LOCAL & set(re.split(r"[\s&]+", one)) for one in entry.profile.split("|"))


# --------------------------------------------------------------------------- stores in use


def recognize(config: Any, build_files: List[Tuple[str, str]], sources: List[Any]) -> Stores:
    configured: Set[str] = set()                      # databases the configuration names: they win over the drivers
    names: Set[str] = set()
    for key, entries in config.entries.items():
        own = SPRING_KEY.match(key)
        if own:
            names.add(own.group(1))
        for text in (str(e.value) for e in entries):
            for m in URL.finditer(text):
                kind = m.group(1).lower()
                configured.add("mysql" if kind == "mariadb" else "postgres" if kind.startswith("postgres") else kind)
            configured.update(store for store, rx in DRIVER_CLASS.items() if rx.search(text))
            if key == "spring.cache.type" and (resolved(text) or "").lower() == "redis":
                names.add("redis")
    names.update(store for artifact in _dependencies(build_files) for store, rx in ARTIFACT.items() if rx.fullmatch(artifact))
    names.update(store for src in sources for store, rx in TYPE.items() if rx.search(src.masked))
    names |= configured
    candidates = configured or names & set(RELATIONAL)
    return Stores(sorted(names), next(iter(candidates)) if len(candidates) == 1 else "")


def _dependencies(build_files: List[Tuple[str, str]]) -> Iterator[str]:
    """Artifact names the application itself depends on."""
    catalogs: Dict[str, Dict[str, List[str]]] = {}
    for file, text in build_files:
        name = os.path.basename(file)
        if name.endswith(".versions.toml"):
            catalog = catalogs.setdefault(name[:-len(".versions.toml")], {})
            for alias, artifacts in _catalog(text):
                catalog.setdefault(alias, []).extend(artifacts)
    for file, text in build_files:
        if file.endswith("pom.xml"):
            yield from _maven(text)
        elif not file.endswith(".toml"):
            yield from _gradle(text, catalogs)


def _maven(text: str) -> Iterator[str]:
    text = XML_NOT_USED.sub(" ", text)

    def declared(xml: str) -> Iterator[Tuple[str, str]]:
        for body in re.findall(r"<dependency>(.*?)</dependency>", xml, re.S):
            tag = {k: v for k, v in re.findall(r"<(groupId|artifactId|scope)>\s*([^<\s]*)\s*</", body)}
            if tag.get("groupId") != "org.testcontainers":
                yield tag.get("artifactId", ""), tag.get("scope", "")
    managed = dict(d for block in XML_MANAGED.findall(text) for d in declared(block))
    for artifact, scope in declared(XML_MANAGED.sub(" ", text)):
        if (scope or managed.get(artifact)) != "test":
            yield artifact


def _coordinates(text: str) -> List[str]:
    """Artifacts in `"group:artifact:version"` or `group: "g", name: "artifact"`; Testcontainers modules have the databases' names."""
    if re.search(r"[\"']org\.testcontainers\b", text):
        text = re.sub(r"[\"']org\.testcontainers:[^\"']*[\"']", " ", text)
        if re.search(r"[\"']org\.testcontainers[\"']", text):
            return []
    return re.findall(r"[\"'][\w.\-]+:([\w.\-]+)", text) + re.findall(r"\bname\s*[:=]\s*[\"']([\w.\-]+)[\"']", text)


def _catalog(text: str) -> Iterator[Tuple[str, List[str]]]:
    """(accessor, artifacts) of each library and bundle: `mysql-driver` is used as `libs.mysql.driver`."""
    text = TOML_COMMENT.sub(lambda m: m.group(1) or "", text)
    parts = re.split(r"^[ \t]*\[(\w+)\][ \t]*$", text, flags=re.M)
    sections = dict(zip(parts[1::2], parts[2::2]))
    accessor = lambda alias: re.sub(r"[-_]", ".", alias)  # noqa: E731
    libraries = {accessor(alias): _coordinates(value) for alias, value in
                 re.findall(r"^[ \t]*[\"']?([\w.\-]+)[\"']?\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|'[^']*')", sections.get("libraries", ""), re.M)}
    yield from libraries.items()
    for alias, items in re.findall(r"^[ \t]*[\"']?([\w.\-]+)[\"']?\s*=\s*\[([^\]]*)\]", sections.get("bundles", ""), re.M):
        yield "bundles." + accessor(alias), [a for item in re.findall(r"[\"']([^\"']+)[\"']", items) for a in libraries.get(accessor(item), [])]


def _gradle(text: str, catalogs: Dict[str, Dict[str, List[str]]]) -> Iterator[str]:
    text = CODE_COMMENT.sub(lambda m: m.group(1) or " ", text)
    block = GRADLE_NOT_USED.search(text)
    while block:
        text = text[:block.start()] + "\n" + text[match_brace(text, block.end() - 1) + 1:]
        block = GRADLE_NOT_USED.search(text)
    for block in GRADLE_BLOCK.finditer(text):         # outside it there are forced versions, plugins and publications
        yield from _gradle_block(text[block.end():match_brace(text, block.end())], catalogs)


def _gradle_block(text: str, catalogs: Dict[str, Dict[str, List[str]]]) -> Iterator[str]:
    for m in GRADLE_DEPENDENCY.finditer(text):
        configuration = m.group(2)
        if m.group("paren"):
            args = text[m.end():match_brace(text, m.start("paren"), "(", ")")]
        else:                                         # Groovy without parentheses: goes on after a comma
            args = re.match(r"(?:[^\n;]*,[ \t]*\n)*[^\n;]*", text[m.end():]).group(0)
        added = re.match(r"[\"'](\w+)[\"']\s*,\s*", args) if configuration == "add" else None
        if added:                                     # add("runtimeOnly", "group:artifact:version")
            configuration, args = added.group(1), args[added.end():]
        if configuration == "exclude" or GRADLE_TEST.search(configuration):
            continue
        positional = re.match(r"[\"']([\w.\-]+)[\"']\s*,\s*[\"']([\w.\-]+)[\"']", args)
        yield from _coordinates("'%s:%s'" % positional.groups() if positional else args)
        for name, accessor in re.findall(r"\b(\w+)\.([\w.]+)", re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", " ", args)):
            yield from catalogs.get(name, {}).get(re.sub(r"\.(?:get|asProvider)\b.*", "", accessor), [])


# --------------------------------------------------------------------------- store of a repository


def repo_key(src: Any, interface: str) -> str:
    """Two packages may have a repository with the same name."""
    return f"{src.rel}#{interface}"


def repository_store(src: Any, interface: str, sources: List[Any]) -> str:
    """"relational", "mongodb", "redis", "elasticsearch" or "" (another store, or not known).

    By the interface it extends, base interfaces of the project included; a generic one, by the annotation on the entity."""
    store = _store_of_parents(src, interface, sources, set())
    if store is None:
        owner, entity = _entity(src, interface, sources)
        store = _entity_store(owner, entity) if owner else ""
    return store


def repository_entity(src: Any, interface: str, sources: List[Any]) -> Tuple[str, str]:
    """(file of the entity class or "" when it is not found, its simple name)."""
    owner, entity = _entity(src, interface, sources)
    return owner.rel if owner else "", entity


def entity_source(src: Any, name: str, sources: List[Any], kind: str = "class|record") -> Optional[Any]:
    """The file that declares the class `src` calls `name`; None when it is outside the project or more than one fits."""
    return _declaring(src, name, sources, kind)


def annotations(src: Any, name: str) -> str:
    """Annotations and modifiers of the class `name` declared in `src`."""
    m = re.search(r"\b(?:class|record)\s+%s\b" % re.escape(name), src.masked)
    return _before(src.masked, m.start()) if m else ""


def is_entity(src: Any, name: str) -> bool:
    return bool(re.search(r"@[\w.]*\bEntity\b", annotations(src, name)))


def document_store(src: Any, name: str) -> str:
    """"mongodb" or "elasticsearch" for a class with @Document: Spring Data has one for each; "" for any other."""
    notes = annotations(src, name)
    if not re.search(r"@[\w.]*\bDocument\b", notes) or OTHER_MAPPING.search(src.masked):
        return ""
    elastic = "indexName" in notes or "data.elasticsearch" in src.masked and "data.mongodb" not in src.masked
    return "elasticsearch" if elastic else "mongodb"


def _entity(src: Any, interface: str, sources: List[Any]) -> Tuple[Optional[Any], str]:
    names = [n for _, args in _parents(src, interface) for n in [re.match(r"\s*([\w.]*)", args).group(1)] if n]
    owner, name = next(((o, n) for n in names for o in [entity_source(src, n, sources)] if o), (None, names[0] if names else ""))
    return owner, name.split(".")[-1]


def _package(src: Any) -> str:
    return _package_of(src.masked)


@lru_cache(maxsize=8192)
def _package_of(masked: str) -> str:
    m = re.search(r"\bpackage\s+([\w.]+)", masked)
    return m.group(1) if m else ""


_DECLARED: Tuple[List[Any], int, Dict[str, List[Any]]] = ([], 0, {})      # of the last list of files looked at


def _files_declaring(name: str, sources: List[Any]) -> List[Any]:
    """The files that declare something with this name; a table, because a project asks for thousands of names."""
    global _DECLARED
    if len(sources) < 50:
        return [s for s in sources if name in s.masked]
    if _DECLARED[0] is not sources or _DECLARED[1] != len(sources):
        table: Dict[str, List[Any]] = {}
        for src in sources:
            for declared in set(re.findall(r"\b(?:class|record|interface|object|enum)(?=\s+(\w+))", src.masked)):
                table.setdefault(declared, []).append(src)
        _DECLARED = (sources, len(sources), table)
    return _DECLARED[2].get(name, [])


def _declaring(src: Any, name: str, sources: List[Any], kind: str) -> Optional[Any]:
    """As the compiler does: qualified name or explicit import, same package, wildcard import; then the only one there is."""
    qualifier, _, simple = name.rpartition(".")
    declared = re.compile(r"\b(?:%s)\s+%s\b" % (kind, re.escape(simple)))
    found = [s for s in _files_declaring(simple, sources) if declared.search(s.masked)]
    if not found:
        return None
    if not qualifier:
        explicit = re.search(r"\bimport\s+([\w.]+)\.%s\b(?!\s+as\b)" % re.escape(simple), src.masked)
        qualifier = explicit.group(1) if explicit else ""
    # in a folder with several services the same qualified name may repeat: the nearest file
    shared = lambda s: len(list(takewhile(lambda p: p[0] == p[1], zip(s.rel.split("/"), src.rel.split("/")))))  # noqa: E731
    nearest = lambda files: max(files, key=shared, default=None)  # noqa: E731
    if qualifier:                                     # a nested class has the name of the outer one after the package
        return nearest([s for s in found if f"{qualifier}.".startswith(f"{_package(s)}.")])
    wildcards = re.findall(r"\bimport\s+([\w.]+)\.\*", src.masked)
    return (nearest([s for s in found if _package(s) == _package(src)]) or nearest([s for s in found if _package(s) in wildcards])
            or (found[0] if len(found) == 1 else None))


def _parents(src: Any, interface: str) -> List[Tuple[str, str]]:
    """(name, type arguments) of what the interface extends. Kotlin may have no body to mark the end."""
    m = re.search(r"\binterface\s+%s\b\s*" % re.escape(interface), src.masked)
    out: List[Tuple[str, str]] = []
    if not m:
        return out
    text, at = src.masked, m.end()
    if text[at:at + 1] == "<":
        at = match_brace(text, at, "<", ">") + 1
    step = re.compile(r"\s*(?:extends\b|:)\s*([\w.]+)\s*").match(text, at)
    while step:
        at, args = step.end(), ""
        if text[at:at + 1] == "<":
            close = match_brace(text, at, "<", ">")
            args, at = text[at + 1:close], close + 1
        out.append((step.group(1), args))
        step = re.compile(r"\s*,\s*([\w.]+)\s*").match(text, at)
    return out


def _store_of_parents(src: Any, interface: str, sources: List[Any], seen: Set[str]) -> Optional[str]:
    """None when no parent says it."""
    seen.add(repo_key(src, interface))
    for name, _ in _parents(src, interface):
        own, simple = _declaring(src, name, sources, "interface"), name.split(".")[-1]
        if own is None:
            store = next((kind for rx, kind in PARENT if rx.search(simple)), None)
        else:
            store = None if repo_key(own, simple) in seen else _store_of_parents(own, simple, sources, seen)
        if store is not None:
            return store
    return None


def _entity_store(owner: Any, entity: str) -> str:
    notes = annotations(owner, entity)
    if is_entity(owner, entity):
        return "relational"
    if re.search(r"@[\w.]*\bRedisHash\b", notes):
        return "redis"
    if OTHER_MAPPING.search(owner.masked):
        return ""
    return document_store(owner, entity) or "relational"      # Spring Data JDBC needs no annotation on the class


def _before(masked: str, pos: int) -> str:
    """Annotations and modifiers right before the class at `pos`, and nothing of the class before it."""
    start = pos
    while True:
        end = len(masked[:start].rstrip())
        if masked[end - 1:end] == ")":
            depth, end = 1, end - 1
            while end > 0 and depth:
                end -= 1
                depth += {")": 1, "(": -1}.get(masked[end], 0)
            end = len(masked[:end].rstrip())
            word = re.search(r"@[\w.:]+$", masked[max(0, end - 200):end])
        else:
            word = BEFORE_CLASS.search(masked[max(0, end - 200):end])
        if not word:
            return masked[start:pos]
        start = end - len(word.group(0))
