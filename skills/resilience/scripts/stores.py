"""Which data stores a project uses, and which one each repository belongs to. Used by scan_risks.py.

Evidence of a store, any of them: a JDBC/R2DBC URL or driver class in the configuration, the store's own Spring keys, its
driver or starter in the build files, its types in the code. Test dependencies, commented-out code and versions that are
only managed (dependencyManagement, constraints) are not evidence. A dependency inherited from a parent POM or added by a
convention plugin outside the folder is not seen.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from error_paths import match_brace

RELATIONAL = ("postgres", "mysql", "oracle")          # mariadb is reported as mysql

URL = re.compile(r"\b(?:jdbc|r2dbc):(?:[\w-]+:)?(mysql|mariadb|postgres(?:ql)?|oracle):", re.I)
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
GRADLE_TEST = re.compile(r"^test|[a-z]Test[A-Z]")

# How the parent of a repository interface names its store; "" is a store this scan has no rules for.
PARENT = [(re.compile(rx), store) for rx, store in (
    (r"Mongo", "mongodb"), (r"Elasticsearch", "elasticsearch"), (r"Redis", "redis"), (r"Jpa|Jdbc|R2dbc", "relational"),
    (r"Cassandra|Couchbase|Neo4j|Dynamo|Cosmos|Gemfire|KeyValue|Ldap", ""))]
OTHER_MAPPING = re.compile(r"\borg\.springframework\.data\.(?:cassandra|couchbase|neo4j|gemfire|keyvalue|ldap)\b|\bcom\.azure\.spring\.data\.cosmos\b")
BEFORE_CLASS = re.compile(r"(?:@[\w.:]+|(?<![\w-])(?:public|protected|private|internal|final|abstract|open|data|static|sealed|non-sealed|"
                          r"strictfp|inner|value))$")


@dataclass
class Stores:
    names: List[str]                                  # sorted; also mongodb, redis, elasticsearch
    dialect: str                                      # one of RELATIONAL, "" when none or several


def resolved(value: Any) -> Optional[str]:
    """`${X:default}` → `default`; `${X}` → None; text with a placeholder inside → as written."""
    if value is None:
        return None
    text = str(value).lower() if isinstance(value, bool) else str(value).strip()
    if not text.startswith("${") or not text.endswith("}") or match_brace(text, 1) != len(text) - 1:
        return text
    _, has_default, default = text[2:-1].partition(":")
    return resolved(default) if has_default else None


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
            if key == "spring.cache.type" and text.strip().lower() == "redis":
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
                 re.findall(r"^[ \t]*[\"']?([\w.\-]+)[\"']?\s*=\s*(\{[^}]*\}|\"[^\"]*\"|'[^']*')", sections.get("libraries", ""), re.M)}
    yield from libraries.items()
    for alias, items in re.findall(r"^[ \t]*[\"']?([\w.\-]+)[\"']?\s*=\s*\[([^\]]*)\]", sections.get("bundles", ""), re.M):
        yield "bundles." + accessor(alias), [a for item in re.findall(r"[\"']([^\"']+)[\"']", items) for a in libraries.get(accessor(item), [])]


def _gradle(text: str, catalogs: Dict[str, Dict[str, List[str]]]) -> Iterator[str]:
    text = CODE_COMMENT.sub(lambda m: m.group(1) or " ", text)
    block = GRADLE_NOT_USED.search(text)
    while block:
        text = text[:block.start()] + "\n" + text[match_brace(text, block.end() - 1) + 1:]
        block = GRADLE_NOT_USED.search(text)
    for m in GRADLE_DEPENDENCY.finditer(text):
        if GRADLE_TEST.search(m.group(2)):
            continue
        if m.group("paren"):
            args = text[m.end():match_brace(text, m.start("paren"), "(", ")")]
        else:                                         # Groovy without parentheses: goes on after a comma
            args = re.match(r"(?:[^\n;]*,[ \t]*\n)*[^\n;]*", text[m.end():]).group(0)
        yield from _coordinates(args)
        for name, accessor in re.findall(r"\b(\w+)\.([\w.]+)", re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", " ", args)):
            yield from catalogs.get(name, {}).get(re.sub(r"\.(?:get|asProvider)\b.*", "", accessor), [])


# --------------------------------------------------------------------------- store of a repository


def repository_store(src: Any, interface: str, sources: List[Any]) -> str:
    """"relational", "mongodb", "redis", "elasticsearch" or "" (another store, or not known).

    By the interface it extends, base interfaces of the project included; a generic one, by the annotation on the entity."""
    parents = _parents(src, interface)
    store = _store_of_parents(parents, sources, {interface})
    if store is None:
        entities = [re.match(r"\s*([\w.]*)", args).group(1).split(".")[-1] for _, args in parents if args]
        store = next((s for s in (_entity_store(src, e, sources) for e in entities if e) if s is not None), "")
    return store


def _parents(src: Any, interface: str) -> List[Tuple[str, str]]:
    """(simple name, type arguments) of what the interface extends. Kotlin may have no body to mark the end."""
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
        out.append((step.group(1).split(".")[-1], args))
        step = re.compile(r"\s*,\s*([\w.]+)\s*").match(text, at)
    return out


def _store_of_parents(parents: List[Tuple[str, str]], sources: List[Any], seen: Set[str]) -> Optional[str]:
    """None when no parent says it."""
    for name, _ in parents:
        own = next((s for s in sources if name in s.masked and
                    re.search(r"\binterface\s+%s\b" % re.escape(name), s.masked)), None)
        if own is None:
            store = next((kind for rx, kind in PARENT if rx.search(name)), None)
        else:
            store = None if name in seen else _store_of_parents(_parents(own, name), sources, seen | {name})
        if store is not None:
            return store
    return None


def _entity_store(src: Any, entity: str, sources: List[Any]) -> Optional[str]:
    """None when the class is not in the project."""
    declared = re.compile(r"\b(?:class|record)\s+%s\b" % re.escape(entity))
    found = [(s, m) for s in sources if entity in s.masked for m in [declared.search(s.masked)] if m]
    if not found:
        return None
    package = lambda s: (re.search(r"\bpackage\s+([\w.]+)", s.masked) or ["", ""])[1]  # noqa: E731
    imported = re.search(r"\bimport\s+([\w.]+)\.%s\b" % re.escape(entity), src.masked)
    home = imported.group(1) if imported else package(src)
    owner, m = next((f for f in found if package(f[0]) == home), found[0])
    notes = _annotations(owner.masked, m.start())
    if re.search(r"@[\w.]*\bEntity\b", notes):
        return "relational"
    if re.search(r"@[\w.]*\bRedisHash\b", notes):
        return "redis"
    if OTHER_MAPPING.search(owner.masked):
        return ""
    if re.search(r"@[\w.]*\bDocument\b", notes):      # Spring Data has one for each of the two stores
        elastic = "indexName" in notes or "data.elasticsearch" in owner.masked and "data.mongodb" not in owner.masked
        return "elasticsearch" if elastic else "mongodb"
    return "relational"                               # Spring Data JDBC needs no annotation on the class


def _annotations(masked: str, pos: int) -> str:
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
