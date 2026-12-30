"""Tests for the rules of each data store (standard library only).

    cd skills/resilience && python3 -m unittest discover -s scripts/tests -p test_stores.py -v
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import missing_indexes  # noqa: E402
import scan_risks  # noqa: E402
import stores  # noqa: E402


def pom(*dependencies: str) -> str:
    return "<project><dependencies>%s</dependencies></project>" % "".join(dependencies)


def dep(artifact: str, extra: str = "", group: str = "g") -> str:
    return f"<dependency><groupId>{group}</groupId><artifactId>{artifact}</artifactId>{extra}</dependency>"


class Fixture(unittest.TestCase):
    """A project written inline by each test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def file(self, path: str, text: str) -> None:
        path = os.path.join(self.tmp, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def java(self, name: str, text: str) -> None:
        self.file("src/main/java/x/" + name, text)

    def conf(self, text: str, name: str = "application.yml") -> None:
        self.file("src/main/resources/" + name, text)

    def url(self, url: str) -> None:
        self.conf("spring.datasource.url=%s\n" % url, "application.properties")

    def clear(self) -> None:
        shutil.rmtree(self.tmp)
        os.makedirs(self.tmp)

    def found(self) -> List[scan_risks.Finding]:
        return scan_risks.scan(self.tmp)[0]

    def warnings(self) -> List[str]:
        return scan_risks.scan(self.tmp)[1]

    def scanner(self) -> scan_risks.Scanner:
        scanner = scan_risks.Scanner(self.tmp)
        scanner.scan()
        return scanner

    def stores(self) -> stores.Stores:
        return self.scanner().stores


class TestRecognize(Fixture):
    def test_from_url(self):
        for url, expected in (("jdbc:mysql://h/x", "mysql"), ("jdbc:mariadb://h/x", "mysql"), ("jdbc:oracle:thin:@h:1521/x", "oracle"),
                              ("jdbc:postgresql://h/x", "postgres"), ("jdbc:tc:mysql:8:///x", "mysql"),
                              ("jdbc-secretsmanager:mysql://h/x", "mysql"), ("r2dbcs:postgresql://h/x", "postgres"),
                              ("${DB_URL:jdbc:oracle:thin:@h/x}", "oracle"), ("r2dbc:pool:postgresql://h/x", "postgres")):
            with self.subTest(url=url):
                self.url(url)
                self.assertEqual(self.stores(), stores.Stores([expected], expected))
        for url in ("${DB_URL}", "jdbc:h2:mem:x;MODE=MySQL"):
            with self.subTest(url=url):
                self.url(url)
                self.assertEqual(self.stores(), stores.Stores([], ""))

    def test_from_configuration(self):
        for text, expected in (("spring.datasource.driver-class-name=com.mysql.cj.jdbc.Driver", ["mysql"]),
                               ("spring.datasource.driver-class-name=oracle.jdbc.OracleDriver", ["oracle"]),
                               ("spring.data.mongodb.uri=${M}", ["mongodb"]), ("spring.mongodb.uri=${M}", ["mongodb"]),
                               ("spring.data.redis.host=h", ["redis"]), ("spring.redis.host=h", ["redis"]),
                               ("spring.elasticsearch.uris=h", ["elasticsearch"]),
                               ("spring.cache.type=redis", ["redis"]), ("spring.cache.type=${C:redis}", ["redis"]),
                               ("spring.cache.type=${C:caffeine}", []), ("spring.cache.type=${C}", [])):
            with self.subTest(text=text):
                self.conf(text + "\n", "application.properties")
                self.assertEqual(self.stores().names, expected)

    def test_from_build_file(self):
        names = {"mysql-connector-j": "mysql", "ojdbc11": "oracle", "spring-boot-starter-data-mongodb": "mongodb"}
        catalog = "[versions]\nx = '1'\n[libraries]\n# none = \"g:jedis:1\"\n%s\n[bundles]\nall = [\n  \"the-lib\",\n]\n"
        for artifact, expected in names.items():
            for label, files in (
                    ("maven", {"pom.xml": pom(dep(artifact, "<scope>runtime</scope>"))}),
                    ("groovy", {"build.gradle": f"dependencies {{\n  runtimeOnly 'g:{artifact}:1' // driver\n}}"}),
                    ("groovy list", {"build.gradle": f"dependencies {{\n  implementation 'g:other:1',\n    'g:{artifact}:1'\n}}"}),
                    ("groovy map", {"build.gradle": f"dependencies {{ runtimeOnly group: 'g', name: '{artifact}', version: '1' }}"}),
                    ("kotlin", {"service/build.gradle.kts": f"dependencies {{\n  implementation(\"g:{artifact}\")\n}}"}),
                    ("kotlin positional", {"build.gradle.kts": f"dependencies {{\n  runtimeOnly(\"g\", \"{artifact}\")\n}}"}),
                    ("kotlin add", {"build.gradle.kts": f"dependencies {{\n  add(\"runtimeOnly\", \"g:{artifact}:1\")\n}}"}),
                    ("catalog nested", {"build.gradle.kts": "dependencies { runtimeOnly(libs.the.lib) }", "gradle/libs.versions.toml":
                                        catalog % f'the-lib = {{ version = {{ strictly = "1" }}, module = "g:{artifact}" }}'}),
                    ("catalog module", {"build.gradle.kts": "dependencies { runtimeOnly(libs.the.lib) }",
                                        "gradle/libs.versions.toml": catalog % f'the-lib = {{ module = "g:{artifact}", version.ref = "x" }}'}),
                    ("catalog name", {"build.gradle": "dependencies {\n  runtimeOnly libs.the.lib\n}",
                                      "gradle/libs.versions.toml": catalog % f'the-lib = {{ group = "g", name = "{artifact}" }}'}),
                    ("catalog text", {"build.gradle": "dependencies {\n  runtimeOnly libs.the.lib\n}",
                                      "gradle/libs.versions.toml": catalog % f'the-lib = "g:{artifact}:1"'}),
                    ("catalog bundle", {"build.gradle.kts": "dependencies { implementation(libs.bundles.all) }",
                                        "gradle/libs.versions.toml": catalog % f'the-lib = "g:{artifact}:1"'})):
                with self.subTest(artifact=artifact, build=label):
                    self.clear()
                    self.url("${DB_URL}")
                    for path, text in files.items():
                        self.file(path, text)
                    self.assertEqual(self.stores(), stores.Stores([expected], expected if expected in stores.RELATIONAL else ""))

    def test_artifacts(self):
        for store, artifacts in {
                "mysql": "mysql-connector-java mysql-connector-j mariadb-java-client aws-mysql-jdbc r2dbc-mysql r2dbc-mariadb",
                "oracle": "ojdbc8 ojdbc11 ojdbc17 ojdbc11-production oracle-r2dbc",
                "postgres": "postgresql r2dbc-postgresql",
                "mongodb": "spring-boot-starter-data-mongodb spring-boot-starter-data-mongodb-reactive spring-boot-starter-mongodb "
                           "spring-data-mongodb mongodb-driver-sync mongodb-driver-reactivestreams mongo-java-driver",
                "redis": "spring-boot-starter-data-redis spring-boot-starter-data-redis-reactive spring-data-redis lettuce-core jedis "
                         "redisson redisson-spring-boot-starter",
                "elasticsearch": "spring-boot-starter-data-elasticsearch spring-boot-starter-elasticsearch spring-data-elasticsearch "
                                 "elasticsearch elasticsearch-java elasticsearch-rest-client elasticsearch-rest5-client "
                                 "elasticsearch-rest-high-level-client",
                "": "h2 mysql flyway-mysql flyway-database-postgresql spring-boot-starter-data-mongodb-test spring-boot-starter-data-jpa "
                    "embedded-redis micrometer-registry-elastic"}.items():
            for artifact in artifacts.split():
                with self.subTest(artifact=artifact):
                    self.file("pom.xml", pom(dep(artifact)))
                    self.assertEqual(self.stores().names, [store] if store else [])

    def test_test_scope_and_comments_do_not_count(self):
        mysql = dep("mysql-connector-j")
        lib = '[libraries]\nmysql = "g:mysql-connector-j:1"\n'
        for label, files in (
                ("scope", {"pom.xml": pom(dep("mysql-connector-j", "\n<scope> test </scope>"))}),
                ("xml comment", {"pom.xml": pom("<!-- %s\n -->" % mysql)}),
                ("only managed", {"pom.xml": "<project><dependencyManagement>%s</dependencyManagement></project>" % pom(mysql)[9:-10]}),
                ("managed as test", {"pom.xml": "<project><dependencyManagement><dependencies>%s</dependencies></dependencyManagement>%s</project>" % (
                    dep("mysql-connector-j", "<scope>test</scope>"), mysql)}),
                ("build plugin", {"pom.xml": "<project><build><plugins><plugin>%s</plugin></plugins></build></project>" % mysql}),
                ("exclusion", {"pom.xml": pom(dep("other", "<exclusions><exclusion><artifactId>jedis</artifactId></exclusion></exclusions>"))}),
                ("testcontainers", {"pom.xml": pom(dep("postgresql", group="org.testcontainers"))}),
                ("groovy", {"build.gradle": "dependencies {\n  testImplementation 'g:mysql-connector-j:1'\n  testRuntimeOnly('g:ojdbc11:1')\n}"}),
                ("other test sets", {"build.gradle": "dependencies {\n  integrationTestImplementation 'g:mysql-connector-j:1'\n}"}),
                ("line comment", {"build.gradle.kts": "dependencies {\n  // runtimeOnly(\"g:mysql-connector-j:1\")\n}"}),
                ("block comment", {"build.gradle": "dependencies {\n  /*\n  runtimeOnly 'g:mysql-connector-j:1'\n  */\n}"}),
                ("constraint", {"build.gradle": "dependencies {\n  constraints {\n    implementation 'g:mysql-connector-j:1'\n  }\n}"}),
                ("managed", {"build.gradle": "dependencyManagement {\n  dependencies {\n    dependency 'g:mysql-connector-j:1'\n  }\n}"}),
                ("buildscript", {"build.gradle": "buildscript {\n  dependencies {\n    classpath 'g:mysql-connector-j:1'\n  }\n}"}),
                ("plugins", {"build.gradle": "pluginManagement {\n  dependencies {\n    x 'g:jedis:1'\n  }\n}"}),
                ("test suite", {"build.gradle.kts": "testing { suites { register(\"it\") {\n  dependencies {\n    implementation(\"g:jedis:1\")\n  }\n} } }"}),
                ("force", {"build.gradle": "configurations.all {\n  resolutionStrategy {\n    force 'g:mysql-connector-j:1'\n  }\n}"}),
                ("add to test", {"build.gradle.kts": "dependencies {\n  add(\"testImplementation\", \"g:mysql-connector-j:1\")\n}"}),
                ("exclude positional", {"build.gradle.kts": "dependencies {\n  implementation(\"g:o:1\") {\n    exclude(\"g\", \"jedis\")\n  }\n}"}),
                ("testcontainers in gradle", {"build.gradle": "dependencies {\n  implementation 'org.testcontainers:postgresql:1'\n"
                                                              "  implementation group: 'org.testcontainers', name: 'postgresql'\n}"}),
                ("testcontainers in catalog", {
                    "build.gradle": "dependencies {\n  implementation libs.a\n  implementation libs.b\n}",
                    "gradle/libs.versions.toml": '[libraries]\na = { module = "org.testcontainers:postgresql", version = "1" }\n'
                                                 'b = { group = "org.testcontainers", name = "postgresql", version = "1" }\n'}),
                ("exclude", {"build.gradle": "dependencies {\n  implementation('g:o:1') {\n    exclude group: 'g', module: 'jedis'\n  }\n}"}),
                ("catalog unused", {"build.gradle": "dependencies { }", "gradle/libs.versions.toml": lib}),
                ("catalog test", {"build.gradle.kts": "dependencies { testRuntimeOnly(libs.mysql) }", "gradle/libs.versions.toml": lib}),
                ("code comment", {"src/main/java/A.java": "class A { // uses StringRedisTemplate\n String s = \"MongoTemplate\"; }"}),
                ("test code", {"src/test/java/A.java": "class A { StringRedisTemplate redis; }"})):
            with self.subTest(label):
                self.clear()
                for path, text in files.items():
                    self.file(path, text)
                self.assertEqual(self.stores().names, [])

    def test_url_wins_over_driver(self):
        self.url("jdbc:oracle:thin:@h/x")
        self.file("pom.xml", pom(dep("postgresql", group="org.postgresql")))
        self.assertEqual(self.stores(), stores.Stores(["oracle", "postgres"], "oracle"))
        self.assertEqual(self.warnings(), [])

    def test_two_urls(self):
        self.conf("a.url: jdbc:mysql://h/x\nb.url: jdbc:oracle:thin:@h/x\n")
        self.assertEqual(self.stores(), stores.Stores(["mysql", "oracle"], ""))
        self.assertEqual(len([w for w in self.warnings() if "more than one relational database" in w]), 1)

    def test_from_types(self):
        for name, code, expected in (
                ("A.java", "class A { private final StringRedisTemplate redis; }", "redis"),
                ("A.java", "interface A extends MongoRepository<B, String> {}", "mongodb"),
                ("A.java", "class A { ElasticsearchOperations operations; }", "elasticsearch"),
                ("A.java", "import co.elastic.clients.elasticsearch.ElasticsearchClient;\nclass A { }", "elasticsearch"),
                ("A.kt", "class A(private val redis: StringRedisTemplate)", "redis"),
                ("A.kt", "interface A : MongoRepository<B, String>", "mongodb"),
                ("A.kt", "class A(private val operations: ElasticsearchOperations)", "elasticsearch")):
            with self.subTest(code=code):
                self.clear()
                self.java(name, code)
                self.assertEqual(self.stores(), stores.Stores([expected], ""))

    def test_resolved(self):
        for value, expected in (("${X:default}", "default"), ("${X}", None), ("jdbc:mysql://${H:h}/x", "jdbc:mysql://${H:h}/x"),
                                ("${H}:${P:1}", "${H}:${P:1}"), ("${X:mongodb://${H}/x}", "mongodb://${H}/x"), ("${X:${Y:z}}", "z"),
                                ("${X:${Y}}", None), ("${X:}", ""), ("plain", "plain"), (True, "true"), (5, "5"), (None, None)):
            with self.subTest(value=value):
                self.assertEqual(stores.resolved(value), expected)


class TestRepositories(Fixture):
    def by_name(self) -> Dict[str, str]:
        return {key.split("#")[1]: store for key, store in self.scanner().repo_stores.items()}

    def test_each_repository_goes_to_its_store(self):
        self.file("db/V1__a.sql", "create table orders (id bigint primary key, email text);")
        self.java("Order.java", '@Entity @Table(name = "orders") class Order { @Id Long id; String email; }')
        self.java("OrderRepository.java", "interface OrderRepository extends JpaRepository<Order, Long> { Order findByEmail(String e); }")
        self.java("Order2.java", "@Document class Order2 { @Id String id; String email; }")
        self.java("Order2Repository.java", "interface Order2Repository extends MongoRepository<Order2, String> { Order2 findByEmail(String e); }")
        self.java("Product.java", '@Document(indexName = "p") class Product { @Id String id; String name; }')
        self.java("ProductRepository.java",
                  "interface ProductRepository extends ElasticsearchRepository<Product, String> { Product findByName(String n); }")
        self.java("Session.java", '@RedisHash("s") class Session { @Id String id; String user; }')
        self.java("SessionRepository.java", "interface SessionRepository extends CrudRepository<Session, String> { Session findByUser(String u); }")
        self.assertEqual(self.warnings(), [])
        self.assertEqual([f.message.split(" and no index")[0] for f in self.found() if f.id == "RES-DB-03"],
                         ["query filters by orders (email)"])
        self.assertEqual(self.by_name(), {"OrderRepository": "relational", "Order2Repository": "mongodb",
                                                      "ProductRepository": "elasticsearch", "SessionRepository": "redis"})

    def test_each_repository_in_kotlin(self):
        self.java("All.kt", """
            @Entity
            data class Order(@Id val id: Long, val email: String)
            @Document(indexName = "p")
            data class Product(@Id val id: String, val name: String)
            @RedisHash("s")
            data class Session(@Id val id: String, val user: String)
            data class Plain(@Id val id: Long, val name: String)
            interface OrderRepository : CoroutineCrudRepository<Order, Long>
            interface ProductRepository : CrudRepository<Product, String>
            interface SessionRepository : CrudRepository<Session, String>
            interface PlainRepository : CrudRepository<Plain, Long>
            """)
        self.assertEqual(self.by_name(), {"OrderRepository": "relational", "ProductRepository": "elasticsearch",
                                                      "SessionRepository": "redis", "PlainRepository": "relational"})

    PRODUCTS = "create table products (id bigint primary key, name text, sku text unique);"
    JPA = 'package %s;\n@Entity @Table(name = "products") class Product { @Id Long id; String name; String sku; }'

    def indexed(self) -> List[Tuple[str, str]]:
        """(file, filter) of each RES-DB-03, with no warning allowed."""
        findings, warnings = scan_risks.scan(self.tmp)
        self.assertEqual(warnings, [])
        return [(f.file.replace("src/main/java/x/", ""), re.search(r"by (.*?) and no index", f.message).group(1))
                for f in findings if f.id == "RES-DB-03"]

    def test_same_entity_name_in_two_stores(self):
        """Whatever the order in which the files are read."""
        for document, parent in (('@Document(indexName = "products")', "ElasticsearchRepository"), ("@Document", "MongoRepository")):
            for jpa, other in (("a", "b"), ("b", "a")):
                for query in ("Product findByName(String n);", '@Query("select p from Product p where p.name = :n") Product q(String n);'):
                    with self.subTest(parent=parent, jpa=jpa, query=query):
                        self.clear()
                        self.file("db/V1__a.sql", self.PRODUCTS)
                        self.java(f"{jpa}/Product.java", self.JPA % f"com.x.{jpa}")
                        self.java(f"{other}/Product.java", f"package com.x.{other};\n{document} class Product {{ @Id String id; String name; }}")
                        self.java(f"{jpa}/ProductJpaRepository.java",
                                  f"package com.x.{jpa};\ninterface ProductJpaRepository extends JpaRepository<Product, Long> {{ {query} }}")
                        self.java(f"{other}/ProductSearchRepository.java", f"package com.x.{other};\ninterface ProductSearchRepository "
                                                                           f"extends {parent}<Product, String> {{ Product findByName(String n); }}")
                        self.assertEqual(self.indexed(), [(f"{jpa}/ProductJpaRepository.java", "products (name)")])

    def test_same_repository_name_in_two_stores(self):
        for jpa, other in (("a", "b"), ("b", "a")):
            with self.subTest(jpa=jpa):
                self.clear()
                self.file("db/V1__a.sql", self.PRODUCTS)
                self.java(f"{jpa}/Product.java", self.JPA % f"com.x.{jpa}")
                self.java(f"{other}/Item.java", f'package com.x.{other};\n@Document(indexName = "products") class Item {{ @Id String id; String name; }}')
                self.java(f"{jpa}/ProductRepository.java", f"package com.x.{jpa};\ninterface ProductRepository extends "
                                                           "JpaRepository<Product, Long> { Product findByName(String n); }")
                self.java(f"{other}/ProductRepository.java", f"package com.x.{other};\ninterface ProductRepository extends "
                                                             "ElasticsearchRepository<Item, String> { Item findByName(String n); }")
                self.assertEqual(self.indexed(), [(f"{jpa}/ProductRepository.java", "products (name)")])
                scanner, base = self.scanner(), "src/main/java/x/"
                self.assertEqual(scanner.repo_stores, {f"{base}{jpa}/ProductRepository.java#ProductRepository": "relational",
                                                       f"{base}{other}/ProductRepository.java#ProductRepository": "elasticsearch"})
                self.assertEqual(scanner.repo_entities, {
                    f"{base}{jpa}/ProductRepository.java#ProductRepository": (f"{base}{jpa}/Product.java", "Product"),
                    f"{base}{other}/ProductRepository.java#ProductRepository": (f"{base}{other}/Item.java", "Item")})

    def test_jpql_with_the_document_imported(self):
        """A service that writes to both: the name in JPQL is always the JPA entity."""
        self.file("db/V1__a.sql", self.PRODUCTS)
        self.java("a/Product.java", self.JPA % "com.x.a")
        self.java("b/Product.java", "package com.x.b;\n@Document class Product { @Id String id; }")
        self.java("Sync.java", """package com.x;
            import com.x.b.Product;
            class Sync { Object q(String n) { return em.createQuery("select p from Product p where p.name = :n"); } }""")
        self.assertEqual(self.indexed(), [("Sync.java", "products (name)")])

    def test_two_stores_in_one_kotlin_file(self):
        """An interface without a body does not own the methods of the next one."""
        self.file("db/V1__a.sql", self.PRODUCTS)
        self.java("All.kt", """
            @Entity @Table(name = "products") class Product(@Id val id: Long, val name: String)
            @Document class Item(@Id val id: String, val name: String)
            interface ProductRepository : JpaRepository<Product, Long>
            interface ItemRepository : MongoRepository<Item, String> { fun findByName(n: String): Item }
            """)
        self.assertEqual(self.indexed(), [])

    def test_entity_source(self):
        self.java("a/Product.java", "package com.x.a;\nclass Product {}\nclass OnlyA {}")
        self.java("b/Product.java", "package com.x.b;\nclass Product {}")
        for code, name, expected in (
                ("package z;", "com.x.b.Product", "b"), ("package z;\nimport com.x.b.Product;", "Product", "b"),
                ("package com.x.b;", "Product", "b"), ("package com.x.b;\nimport com.x.a.*;", "Product", "b"),
                ("package com.x.b;\nimport com.x.a.Product;", "Product", "a"), ("package z;\nimport com.x.b.*;", "Product", "b"),
                ("package z;", "Product", None), ("package z;", "OnlyA", "a"), ("package z;\nimport org.lib.OnlyA;", "OnlyA", None),
                ("package z;", "Missing", None)):
            with self.subTest(code=code, name=name):
                self.java("Use.java", code)
                sources = self.scanner().sources
                found = stores.entity_source(next(s for s in sources if s.rel.endswith("Use.java")), name, sources)
                self.assertEqual(found and found.rel, expected and f"src/main/java/x/{expected}/Product.java")

    def test_same_qualified_name_in_two_services(self):
        for service in ("one", "two"):
            self.file(f"{service}/Product.java", "package com.x;\nclass Product {}")
            self.file(f"{service}/Use.java", "package com.x;")
        sources = self.scanner().sources
        for src in sources:
            if src.rel.endswith("Use.java"):
                self.assertEqual(stores.entity_source(src, "Product", sources).rel, src.rel.replace("Use", "Product"))

    def test_ambiguous_jpql_entity(self):
        """Two JPA entities with the same name and nothing that tells which one: silent."""
        self.file("db/V1__a.sql", self.PRODUCTS)
        self.java("a/Product.java", self.JPA % "com.x.a")
        self.java("b/Product.java", self.JPA % "com.x.b")
        query = 'class Sync { Object q(String n) { return em.createQuery("select p from Product p where p.name = :n"); } }'
        self.java("Sync.java", "package com.x;\n" + query)
        self.assertEqual(self.indexed(), [])
        self.java("Sync.java", "package com.x;\nimport com.x.b.Product;\n" + query)
        self.assertEqual(self.indexed(), [("Sync.java", "products (name)")])

    def test_entity_of_a_generic_repository(self):
        for head, entity in (("", "com.x.b.Product"), ("import com.x.b.*;", "Product"), ("import com.x.b.Product;", "Product")):
            with self.subTest(head=head, entity=entity):
                self.java("a/Product.java", self.JPA % "com.x.a")
                self.java("b/Product.java", 'package com.x.b;\n@Document(indexName = "p") class Product {}')
                self.java("ProductRepository.java",
                          f"package com.x.r;\n{head}\ninterface ProductRepository extends CrudRepository<{entity}, String> {{}}")
                self.assertEqual(self.by_name()["ProductRepository"], "elasticsearch")

    def test_generic_repository(self):
        """By the annotation on the entity, whatever its arguments; a base interface of the project is followed."""
        for entity, parent, expected in (
                ('@Entity @Table(indexes = {@Index(columnList = "a")}) public class E {}', "CrudRepository<E, Long>", "relational"),
                ("@Document @CompoundIndexes({@CompoundIndex(def = \"{'a': 1}\")}) class E {}", "PagingAndSortingRepository<E, Long>", "mongodb"),
                ("import org.springframework.data.elasticsearch.annotations.Document;\n@Document class E {}", "CrudRepository<E, Long>",
                 "elasticsearch"),
                ("record E(@Id Long id) {}", "ListCrudRepository<E, Long>", "relational"),        # Spring Data JDBC
                ("import org.springframework.data.cassandra.core.mapping.Table;\n@Table class E {}", "CrudRepository<E, Long>", ""),
                ("class Other {}", "CrudRepository<E, Long>", ""),
                ("class E {}", "CassandraRepository<E, Long>", ""),
                ("class E {}\ninterface BaseRepository<T, K> extends MongoRepository<T, K> {}", "BaseRepository<E, Long>", "mongodb"),
                ("@Entity class E {}\ninterface Search<T> {}", "JpaRepository<E, Long>, Search<E>", "relational")):
            with self.subTest(entity=entity, parent=parent):
                self.clear()
                self.java("E.java", entity)
                self.java("ERepository.java", f"interface ERepository extends {parent} {{ }}")
                scanner = self.scanner()
                src = next(s for s in scanner.sources if s.rel.endswith("ERepository.java"))
                self.assertEqual(stores.repository_store(src, "ERepository", scanner.sources), expected)


class TestOutput(Fixture):
    def output(self, fmt: str) -> str:
        out = io.StringIO()
        with redirect_stdout(out):
            scan_risks.main([self.tmp, "--format", fmt])
        return out.getvalue()

    def test_output(self):
        self.conf("spring:\n  datasource.url: jdbc:mysql://h/x\n  data.redis.host: h\n")
        self.assertIn("stores: mysql, redis\n", self.output("text"))
        self.assertIn("mysql, redis", self.output("markdown"))
        self.assertEqual(json.loads(self.output("json"))["stores"], ["mysql", "redis"])
        self.clear()
        self.assertIn("stores: none recognized\n", self.output("text"))
        self.assertIn("none recognized", self.output("markdown"))
        self.assertEqual(json.loads(self.output("json"))["stores"], [])


class TestDialects(Fixture):
    BASE = "create table t (id int primary key, email varchar(50));\n"
    URLS = {"postgres": "jdbc:postgresql://h/x", "mysql": "jdbc:mysql://h/x", "oracle": "jdbc:oracle:thin:@h/x", "": "${DB_URL}"}

    def table(self, dialect: str, ddl: str) -> missing_indexes.Table:
        return missing_indexes.read_schema([("V1.sql", self.BASE + ddl)], dialect)["t"]

    def test_quoted_and_dollar_names_in_postgres(self):
        table = "create table t (id int primary key, email varchar(50));"
        for ddl in ('create index "idx-email" on t (email);', "create index t$email on t (email);",
                    "do $body$ begin end $body$; create index i on t (email);", "do $$ begin end $$; create index i on t (email);"):
            with self.subTest(ddl=ddl):
                read = missing_indexes.read_schema([("V1.sql", table + ddl)], "postgres")
                self.assertTrue(read["t"].covers(["email"]))

    def test_index_by_dialect(self):
        for dialect, ddl, covered in (
                ("mysql", "# create index i on t (email);", False),
                ("", "# create index i on t (email);", True),
                ("mysql", "insert into t values (1, 'it\\'s'); create index i on t (email); insert into t values (2, 'b');", True),
                ("mysql", "insert into t values (1, '# x'); create index i on t (email);", True),
                ("mysql", "create fulltext index i on t (email);", False),
                ("mysql", "alter table t add fulltext key i (email);", False),
                ("mysql", "alter table t add spatial index i (email), add index j (email);", True),
                ("mysql", "alter table `t` add key `i` (`email`(10));", True),
                ("mysql", "create index i using btree on t (email) algorithm=inplace lock=none;", True),
                ("mysql", "alter table t modify column email varchar(60) unique;", True),
                ("oracle", "alter table t modify (email unique);", True),
                ("oracle", "alter table t modify (email varchar2(60) not null);", False),
                ("oracle", "alter table t add (x number) add constraint u unique (email);", True),
                ("oracle", "alter table t add (x number, constraint u unique (email));", True),
                ("oracle", "alter table t add x number\n/\ncreate index i on t (email)\n/\n", True),
                ("oracle", 'create bitmap index i on "APP"."T" ("EMAIL") tablespace x online;', True)):
            with self.subTest(dialect=dialect, ddl=ddl):
                table = self.table(dialect, ddl)
                self.assertEqual((table.covers(["email"]), table.readable), (covered, True))
        self.assertLessEqual({"tax_id", "x"}, self.table("oracle", "alter table t add (tax_id varchar2(20), x number);").columns)

    def test_ddl_inside_plsql(self):
        for ddl, readable in (
                ("begin execute immediate 'create index i on t (email)'; end;", False),
                ("begin\n execute immediate q'[alter table app.t add x number]';\nend;", False),
                ("declare s varchar2(99) := 'create unique index i on \"T\" (email)'; begin execute immediate s; end;", False),
                ("create index i on t (id); begin execute immediate 'drop index i'; end;", False),
                ("-- execute immediate 'create index i on t (email)'\n", True),
                ("begin execute immediate 'create index i on other (email)'; end;", True),
                # the usual way to drop a table that may not exist, before creating it
                ("begin execute immediate 'drop table t'; exception when others then null; end;\n/\ncreate table t (id int);", True)):
            with self.subTest(ddl=ddl):
                self.assertEqual(self.table("oracle", ddl).readable, readable)

    def index_findings(self, url: str, ddl: str, code: str = "", name: str = "D.java") -> List[scan_risks.Finding]:
        self.clear()
        self.url(url)
        self.file("db/V1__a.sql", ddl)
        if code:
            self.java(name, code)
        return [f for f in self.found() if f.id == "RES-DB-03"]

    CHILD = "create table child (id int primary key, t_id int, foreign key (t_id) references t (id));"

    def test_foreign_key_by_dialect(self):
        self.assertEqual(self.index_findings(self.URLS["mysql"], self.CHILD), [])
        for dialect, severity, confidence in (("oracle", "medium", "medium"), ("postgres", "low", "medium"), ("", "low", "low")):
            with self.subTest(dialect=dialect):
                found = self.index_findings(self.URLS[dialect], self.CHILD)
                self.assertEqual([(f.severity, f.confidence) for f in found], [(severity, confidence)])
                self.assertEqual(found[0].message.split(" — ")[0], "foreign key without an index: child (t_id)")
                self.assertEqual("locks the child table" in found[0].message, dialect == "oracle")
                self.assertEqual("(MySQL creates this index by itself)" in found[0].message, dialect == "")
        self.conf("b.url: %s\n" % self.URLS["mysql"])
        self.url(self.URLS["oracle"])
        self.assertEqual([(f.severity, f.confidence) for f in self.found() if f.id == "RES-DB-03"], [("low", "low")])

    def test_write_without_index_in_mysql(self):
        java, kotlin = 'class D { void a() { jdbc.%s("%s", e); } }', 'class D { fun a() { jdbc.%s("%s", e) } }'
        ddl, note = "create table t (id int primary key, email varchar(50), status varchar(9));", "locks every row it reads"
        for dialect, sql, noted in (
                ("mysql", "delete from t where email = ?", True), ("mysql", "update t set id = 1 where email = ?", True),
                ("mysql", "update t set id = 1 where status = ?", True), ("mysql", "select * from t where email = ?", False),
                ("mysql", "with a as (select 1) delete from t where email = ?", True),
                ("postgres", "delete from t where email = ?", False), ("oracle", "delete from t where email = ?", False)):
            for name, code in (("D.java", java), ("D.kt", kotlin)):
                with self.subTest(dialect=dialect, sql=sql, file=name):
                    found = self.index_findings(self.URLS[dialect], ddl, code % ("update", sql), name)
                    self.assertEqual([(f.severity, note in f.message, note in f.message.split(" — ")[0]) for f in found],
                                     [("medium", noted, False)])
        both = java % ("query", "select * from t where email = ?") + java % ("update", "delete from t where email = ?")
        self.assertIn(note, self.index_findings(self.URLS["mysql"], ddl, both)[0].message)

    def test_derived_delete_reads_first(self):
        """Spring Data selects the rows, then deletes each one by id."""
        found = self.index_findings(self.URLS["mysql"], self.BASE, """@Entity class T { @Id Long id; String email; }
            interface TRepository extends JpaRepository<T, Long> { void deleteByEmail(String e); }""")
        self.assertEqual([(f.severity, "locks every row" in f.message) for f in found], [("medium", False)])

    def test_advice_by_dialect(self):
        advice = {"postgres": "concurrently", "mysql": "lock=none", "oracle": "online", "": "without blocking writes"}
        for dialect, url in self.URLS.items():
            with self.subTest(dialect=dialect):
                fix = self.index_findings(url, self.BASE, 'class D { void a() { jdbc.query("select * from t where email = ?", e); } }')[0].fix
                self.assertEqual([d for d, text in advice.items() if text in fix], [dialect])

    CHILD_FK = "create table child (id int primary key, p_id int, x int, constraint fk foreign key (p_id) references p (id));\n"

    def foreign_keys(self, dialect: str, ddl: str) -> List[str]:
        child = missing_indexes.read_schema([("V1.sql", ddl)], dialect)["child"]
        return sorted(c for c in child.foreign_key_columns() if not child.covers([c]))

    def test_dropped_foreign_key(self):
        inline = "create table child (id int primary key, p_id int%s references p (id));\n"
        for ddl, left in (
                ("", ["p_id"]), ("alter table child drop constraint fk;", []), ("alter table child drop constraint if exists fk cascade;", []),
                ("alter table child drop foreign key fk;", []), ("alter table child drop constraint other;", ["p_id"]),
                ("alter table child drop column p_id;", []), ("alter table child drop column if exists p_id cascade;", []),
                ("alter table child drop p_id;", []), ("alter table child drop (p_id, x);", []), ("alter table child drop column x;", ["p_id"]),
                ("alter table child drop constraint a drop constraint fk;", []),
                ("alter table child drop constraint fk; alter table child add constraint fk foreign key (x) references p (id);", ["x"]),
                ("alter table child add constraint fk2 foreign key (p_id) references q (id); alter table child drop constraint fk;", ["p_id"])):
            for dialect in ("postgres", "oracle", ""):
                with self.subTest(ddl=ddl, dialect=dialect):
                    self.assertEqual(self.foreign_keys(dialect, self.CHILD_FK + ddl), left)
        self.assertEqual(self.foreign_keys("oracle", inline % " constraint fk" + "alter table child drop constraint fk;"), [])
        self.assertEqual(self.foreign_keys("postgres", inline % "" + "alter table child drop constraint child_p_id_fkey;"), [])
        self.assertEqual(self.index_findings(self.URLS["postgres"], self.CHILD_FK + "alter table child drop constraint fk;"), [])
        # MySQL keeps the index it created for the constraint
        child = missing_indexes.read_schema([("V1.sql", self.CHILD_FK + "alter table child drop foreign key fk;")], "mysql")["child"]
        self.assertTrue(child.covers(["p_id"]))

    def test_dropped_column(self):
        table = self.table("postgres", "create index i on t (email); create index l on t (lower(email)); alter table t drop column email;")
        self.assertEqual((table.columns, table.covers(["email"]), table.covers(["lower(email)"]), table.covers(["id"])),
                         ({"id"}, False, False, True))

    def test_statements_people_write(self):
        index = "create index i on t (email);"
        for dialect, ddl, covered in (
                ("mysql", 'insert into t values (1, "#fff"); ' + index, True), ("mysql", 'insert into t values (1, "don\'t"); ' + index, True),
                ("mysql", 'insert into t values (1, "a\\"--b"); ' + index, True),
                ("mysql", "create index i on t (email); create table o (email int); create index i on o (email); drop index i on o;", True),
                ("mysql", index + " drop index i on t;", False), ("", index + " drop index i;", False),
                ("oracle", "create index t$email on t (email);", True), ("oracle", "create index t_email# on t (email);", True),
                ("oracle", 'create index "idx-e mail" on t (email);', True), ("mysql", "create index `idx-email` on t (email);", True),
                ("mysql", "alter table t add key `idx email` (email);", True), ("oracle", "alter table t add constraint u$1 unique (email);", True),
                ("mysql", "create or replace index i on t (email);", True), ("mysql", "create or replace unique index i on t (email);", True),
                ("mysql", index + " create or replace index i on t (id);", False),
                ("mysql", "DELIMITER $$\nalter table t add index i (email)$$\nDELIMITER ;", True),
                ("oracle", "REM don't run twice\n%s\ncomment on table t is 'x';" % index, True),
                ("oracle", "set define off\nREMARK it's\nprompt Creating customer's index\n%s\ncomment on table t is 'x';" % index, True),
                ("oracle", "alter table t add x int\n/\nprompt it's\n%s\ncomment on table t is 'x';" % index, True),
                ("oracle", "alter table t add x number\r\n/\r\ncreate index i on t (email)\r\n/\r\n", True)):
            with self.subTest(dialect=dialect, ddl=ddl):
                table = self.table(dialect, ddl)
                self.assertEqual((table.covers(["email"]), table.readable), (covered, True))
        for literal in ("q'[it's]'", "Q'{it's}'", "q'(it's)'", "q'<it's>'", "nq'!it's!'", "q'\"it's\"'"):
            with self.subTest(literal=literal):
                self.assertTrue(self.table("oracle", "insert into t values (1, %s);\n%s\ninsert into t values (2, 'x');" % (literal, index)).covers(["email"]))
        columns = lambda dialect, ddl: missing_indexes.read_schema([("V1.sql", ddl)], dialect)["t"].columns  # noqa: E731
        self.assertEqual(columns("mysql", 'create table t (id int, color varchar(9) default "#fff", email int);'), {"id", "color", "email"})
        self.assertEqual(columns("mysql", self.BASE + "alter table t add column (c int, d int);"), {"id", "email", "c", "d"})
        self.assertEqual(columns("oracle", "create table t (id int,\n remark varchar2(9),\n prompt varchar2(9),\n emp# number);"),
                         {"id", "remark", "prompt", "emp#"})
        self.assertEqual(columns("oracle", self.BASE + "alter table t add\nremark varchar2(9);"), {"id", "email", "remark"})
        self.assertEqual(columns("postgres", 'create table "t" ("id" int, "email" text);'), {"id", "email"})

    def test_more_dynamic_ddl(self):
        for dialect, ddl, readable in (
                ("mysql", "set @s = (select if(count(*)=0, 'alter table t add index i (email)', 'select 1') from x); prepare st from @s;", False),
                ("mysql", 'set @s = "create index `i-1` on t (email)"; prepare st from @s; execute st;', False),
                ("mysql", "create table o (id int, key i (id)); alter table t add key i (id); set @s = 'drop index i on o'; prepare st from @s;", True),
                ("mysql", "insert into log values ('alter table t add index i (email)');", True),
                ("oracle", "begin execute immediate 'create index i ' ||\n 'on t (email)'; end;", False),
                ("oracle", "begin execute immediate 'create index '||'i'||' on t (email)'; end;", False),
                ("oracle", "begin execute immediate 'create index '||v_name||' on t ('||v_col||')'; end;", False),
                ("oracle", "begin execute immediate 'create index i$1 on t (email)'; end;", False),
                ("oracle", "begin execute immediate 'alter table '||v||' add x number'; end;", True),
                ("oracle", "begin execute immediate 'drop table t'; end;\n/\ndrop table t;\ncreate table t (id int);", True)):
            with self.subTest(ddl=ddl):
                self.assertEqual(self.table(dialect, ddl).readable, readable)

    def test_plain_drop_after_a_dynamic_one(self):
        """The table created afterwards is not thrown away by a second `create table if not exists`."""
        ddl = ("begin execute immediate 'drop table t'; end;\n/\ndrop table t;\nalter table t add email int;\n"
               "create table if not exists t (id int primary key);")
        self.assertEqual(missing_indexes.read_schema([("V1.sql", ddl)], "oracle")["t"].columns, {"id", "email"})

    def test_index_that_exists_and_does_not_serve(self):
        index = "create index i on t (email);"
        for dialect, ddl, covered in (
                ("mysql", "create index i on t (email) invisible;", False), ("oracle", "create index i on t (email) tablespace x invisible;", False),
                ("oracle", "create index i on t (email)\n/\ncreate index j on t (id) invisible\n/\n", True),
                ("mysql", "alter table t add key i (email) invisible;", False), ("mysql", "alter table t add key (email) invisible;", False),
                ("mysql", "alter table t add key i (email) /*!80000 INVISIBLE */;", False),
                ("mysql", index + "alter table t alter index i invisible;", False),
                ("mysql", index + "alter table t alter index i invisible; alter table t alter index i visible;", True),
                ("oracle", index + "alter index app.i unusable;", False), ("oracle", index + "alter index i invisible;", False),
                ("oracle", index + "alter index i unusable; alter index i rebuild online;", True),
                ("oracle", index + "alter index i invisible; alter index i visible;", True),
                ("oracle", index + "alter index i invisible; alter index i rebuild;", False),
                ("oracle", index + "alter index i unusable; drop index i;" + index, True),
                ("oracle", "alter table t add constraint u unique (email) disable;", False),
                ("oracle", "alter table t add constraint u unique (email) disable; alter table t enable constraint u;", True),
                ("oracle", "alter table t add constraint u unique (email); alter table t disable constraint u;", False),
                ("oracle", "alter table t add constraint u unique (email); alter table t modify constraint u disable;", False),
                ("oracle", "alter table t modify (email unique disable);", False)):
            with self.subTest(dialect=dialect, ddl=ddl):
                self.assertEqual(self.table(dialect, ddl).covers(["email"]), covered)

    def test_unclosed_quote_is_linear(self):
        for quote in "'\"":
            start = time.perf_counter()
            missing_indexes.read_schema([("V1.sql", quote + ("\\" + quote) * 20000)], "mysql")
            self.assertLess(time.perf_counter() - start, 2)

    def test_foreign_key_filter_with_mysql_and_another(self):
        code = 'class D { void a() { jdbc.query("select * from child where %s = ?", e); } }'
        for other, url, column, expected in (
                (self.URLS["mysql"], self.URLS["oracle"], "p_id", ("low", "low")), (self.URLS["mysql"], self.URLS["oracle"], "x", ("medium", "medium")),
                (self.URLS["postgres"], self.URLS["oracle"], "p_id", ("medium", "medium")), ("${X}", "${DB_URL}", "p_id", ("medium", "medium"))):
            with self.subTest(other=other, column=column):
                self.clear()
                self.conf("b.url: %s\n" % other)
                self.url(url)
                self.file("db/V1__a.sql", self.CHILD_FK)
                self.java("D.java", code % column)
                found = [f for f in self.found() if f.id == "RES-DB-03" and f.message.startswith("query")]
                self.assertEqual([(f.severity, f.confidence) for f in found], [expected])

    def test_statement_timeout_by_dialect(self):
        ds, read = "spring.datasource.", "hikari.data-source-properties.oracle.jdbc.ReadTimeout="
        mysql, oracle, postgres = (ds + "url=" + self.URLS[d] for d in ("mysql", "oracle", "postgres"))
        for text, silent in (
                (mysql, False), (mysql + "?socketTimeout=5000", True), (mysql + "?a=b&socketTimeout=0", False),
                (mysql + "?socketTimeout=${T:5000}", True), (mysql + "?socketTimeout=${T:0}", False),
                (ds + "url=${DB_URL:jdbc:mariadb://h/x?socketTimeout=5000}", True),
                (ds + "url=${DB_URL:jdbc:mysql://h/x?socketTimeout=0}", False),
                (mysql + "\n" + ds + "hikari.data-source-properties.socketTimeout=5000", True),
                (mysql + "\n" + ds + "hikari.data-source-properties.socketTimeout=0", False),
                (mysql + "?socketTimeout=${T}", True), ("%surl=jdbc:aws-wrapper:mysql://h/x?socketTimeout=5000" % ds, True),
                (postgres + "?socketTimeout=5", False), (postgres + "\n" + ds + "hikari.data-source-properties.socketTimeout=5", False),
                (oracle, False), (oracle + "\n" + ds + read + "5000", True), (oracle + "\n" + ds + read + "0", False),
                (oracle + "\n" + ds + "hikari.data-source-properties[oracle.jdbc.ReadTimeout]=5000", True),
                (ds + "url=${DB_URL}", False)):
            with self.subTest(text=text):
                self.conf(text + "\n", "application.properties")
                found = [f for f in self.found() if f.id == "RES-DB-02"]
                self.assertEqual([f.severity for f in found], [] if silent else ["low"])
        self.conf(ds + 'hikari:\n  data-source-properties:\n    "[oracle.jdbc.ReadTimeout]": 5000\n')
        self.conf(oracle + "\n", "application.properties")
        self.assertNotIn("RES-DB-02", [f.id for f in self.found()])

    def test_statement_timeout_advice(self):
        heads = set()
        for dialect, text in (("mysql", "socketTimeout"), ("oracle", "oracle.jdbc.ReadTimeout"), ("postgres", "statement_timeout"),
                              ("", "statement_timeout")):
            with self.subTest(dialect=dialect):
                self.url(self.URLS[dialect])
                finding = [f for f in self.found() if f.id == "RES-DB-02"][0]
                self.assertIn(text, finding.fix)
                heads.add(finding.message.split(" — ")[0])
        self.assertEqual(len(heads), 1)


if __name__ == "__main__":
    unittest.main()
