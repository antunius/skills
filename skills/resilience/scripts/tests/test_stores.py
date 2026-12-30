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
from typing import Callable, Dict, List, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import missing_indexes  # noqa: E402
import rules_elastic  # noqa: E402
import rules_mongo  # noqa: E402
import rules_redis  # noqa: E402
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

    def assertLinear(self, run: Callable[[int], Callable[[], object]], n: int) -> None:
        """Four times the input takes about four times the CPU, however busy the machine is; quadratic would be sixteen.
        `run(size)` prepares the input and returns what is measured."""
        def seconds(size: int) -> float:
            measured = run(size)
            start = time.process_time()
            measured()
            return time.process_time() - start
        small, big = seconds(n), seconds(4 * n)
        self.assertLess(big, 10 * small + 0.3, f"{n}: {small:.2f} s, {4 * n}: {big:.2f} s")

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

    def mongodb(self, index: str) -> None:
        """MongoDB with a timeout and one index: nothing left to warn about."""
        self.conf("spring.data.mongodb.uri=mongodb://h/db?timeoutMS=2000\n", "application.properties")
        self.file("migrations/001.js", index)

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
        self.mongodb("db.order2.createIndex({ email: 1 })")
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
                        if parent == "MongoRepository":
                            self.mongodb("db.product.createIndex({ name: 1 })")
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
        self.mongodb("db.item.createIndex({ name: 1 })")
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

    def test_method_with_a_body_derives_no_query(self):
        """Neither its name nor the calls inside it, in SQL and in MongoDB."""
        for name, body in (("R.java", "default List<Order> findByEmail(String e) throws X { return findByEmail(e, all()); }"),
                           ("R.kt", "fun findByEmail(e: String): List<Order> { return findByEmail(e, all()) }"),
                           ("R.kt", "fun findByEmail(e: String): List<Order> = findByEmail(e, all())")):
            declared = "fun findByEmail(e: String): List<Order>\n companion object { }" if name == "R.kt" else "List<Order> findByEmail(String e);"
            for parent, rule in (("JpaRepository", "RES-DB-03"), ("MongoRepository", "RES-MONGO-01")):
                for text, expected in ((declared, 1), (body, 0)):
                    with self.subTest(text + parent):
                        self.clear()
                        self.file("db/migration/V1__a.sql", "create table orders (id int primary key, email varchar(50));")
                        self.file("db/1.js", "db.orders.createIndex({ other: 1 })")
                        self.java("Order.java", ("@Entity @Table(name = \"orders\")" if parent[0] == "J" else
                                                 "import org.springframework.data.mongodb.core.mapping.*;\n@Document(\"orders\")") +
                                  " class Order { @Id Long id; String email; }")
                        shape = "interface R : %s<Order, Long> { %s }" if name == "R.kt" else "interface R extends %s<Order, Long> { %s }"
                        self.java(name, shape % (parent, text))
                        self.assertEqual(len([f for f in self.found() if f.id == rule]), expected)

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
            self.assertLinear(lambda n: lambda: missing_indexes.read_schema([("V1.sql", quote + ("\\" + quote) * n)], "mysql"), 5000)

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


class TestMongo(Fixture):
    URI = "spring.data.mongodb.uri=mongodb://h/db?timeoutMS=2000\n"
    AUTO = "spring.data.mongodb.auto-index-creation=true\n"
    IMPORTS = ("import org.springframework.data.mongodb.core.*; import org.springframework.data.mongodb.core.index.*; "
               "import org.springframework.data.mongodb.core.mapping.*; import org.springframework.data.mongodb.core.query.*;\n")
    ORDER = ("@Document(\"orders\") class Order { @Id String id; private String email; String name; String status; "
             "Address address; List<Item> items; Map<String, String> tags; }\n"
             "class Address { String city; }\nclass Item { @Field(\"code\") String sku; }\n")
    OTHER = "db.orders.createIndex({ other: 1 })\n"         # one index takes effect in the project

    def project(self, order: str = "", repo: str = "", code: str = "", js: str = OTHER, conf: str = URI) -> None:
        self.clear()
        self.conf(conf, "application.properties")
        if js:
            self.file("migrations/001.js", js)
        self.java("Order.java", self.IMPORTS + (order or self.ORDER))
        if repo:
            self.java("OrderRepository.java", "interface OrderRepository extends MongoRepository<Order, String> { %s }" % repo)
        if code:
            self.java("Dao.java", self.IMPORTS + "class Dao { MongoTemplate template; %s }" % code)

    def mongo(self, rule: str = "RES-MONGO-01") -> List[Tuple[str, str]]:
        """(severity, target) of each finding of the rule."""
        return [(f.severity, re.search(r"orders? \(([^)]*)\)", f.message).group(1)) for f in self.found() if f.id == rule]

    def test_message_does_not_depend_on_the_order_of_the_methods(self):
        targets = []
        for repo in ("Order findByEmailAndName(String e, String n); Order findByNameAndEmail(String n, String e);",
                     "Order findByNameAndEmail(String n, String e); Order findByEmailAndName(String e, String n);"):
            self.project(repo=repo)
            targets.append(self.mongo())
        self.assertEqual(targets[0], targets[1])
        self.assertEqual(len(targets[0]), 1)

    def assertReported(self, expected: str) -> None:
        self.assertEqual(self.mongo(), [("medium", expected)] if expected else [])

    def test_filter_without_index(self):
        find = "List<Order> a(String x) { return template.find(%s, Order.class); }"
        for label, args in (
                ("derived", dict(repo="List<Order> findByEmail(String e);")),
                ("derived with a sort", dict(repo="@Query(sort = \"{ name: 1 }\") List<Order> findByEmail(String e);")),
                ("json", dict(repo="@Query(\"{ 'email': ?0 }\") List<Order> a(String e);")),
                ("json with projection", dict(repo="@Query(fields = \"{ 'name': 1 }\", value = \"{ email : ?0 }\") List<Order> a(String e);")),
                ("json in a text block", dict(repo="@Query(\"\"\"\n  {\n   'email': { $in: ?0 }\n  }\n  \"\"\")\n List<Order> a(List<String> e);")),
                ("json joined", dict(repo="@Query(\"{ 'email': ?0, \"\n + \"'name': { $ne: ?1 } }\") List<Order> a(String e, String n);")),
                ("json with SpEL", dict(repo="@Query(\"{ 'email': ?#{ [0] ? {$exists :true} : [1] } }\") List<Order> a(String e);")),
                ("json $and", dict(repo="@Query(\"{ $and: [ { email: ?0 }, { name: { $not: { $eq: 'x' } } } ] }\") List<Order> a(String e);")),
                ("criteria", dict(code=find % "new Query(Criteria.where(\"email\").is(x))")),
                ("static where", dict(code=find % "query(where(\"email\").is(x))")),
                ("Query.query", dict(code=find % "Query.query(Criteria.where(\"email\").gte(x).lt(y)).limit(10)")),
                ("addCriteria", dict(code=find % "new Query().addCriteria(new Criteria(\"email\").is(x)).with(page)")),
                ("multi-line", dict(code=find % "Query.query(\n  Criteria\n   .where(\"email\")\n   .is(x)\n   .and(\"name\").ne(y))")),
                ("andOperator", dict(code=find % "new Query(new Criteria().andOperator(where(\"email\").is(x), where(\"name\").ne(\"(\")))")),
                ("variable", dict(code="Order a() { Query q = new Query(); q.addCriteria(where(\"email\").is(x)); q.limit(1); "
                                       "return template.findOne(q, Order.class); }")),
                ("criteria variable", dict(code="Order a() { Criteria c = where(\"email\").is(x); Query q = query(c); "
                                                "return this.template.findOne(q, Order.class); }")),
                ("updateFirst", dict(code="void a() { template.updateFirst(query(where(\"email\").is(x)), new Update().set(\"name\", y), Order.class); }")),
                ("remove", dict(code="void a() { template.remove(query(where(\"email\").is(x)), Order.class); }")),
                ("collection name", dict(code="static final String C = \"orders\"; void a() { template.remove(query(where(\"email\").is(x)), C); }")),
                ("field constant", dict(code="static final String F = \"email\"; void a() { template.exists(query(where(F).is(x)), Order.class); }")),
                ("fluent", dict(code="void a() { template.query(Order.class).matching(query(where(\"email\").is(x))).all(); }")),
                ("fluent criteria", dict(code="void a() { template.update(Order.class).matching(where(\"email\").is(x)).apply(u).first(); }")),
                ("findDistinct", dict(code="void a() { template.findDistinct(query(where(\"email\").is(x)), \"name\", Order.class, String.class); }")),
                ("bulk", dict(code="void a() { template.bulkOps(BulkMode.UNORDERED, Order.class).updateOne(query(where(\"email\").is(x)), u).execute(); }")),
                ("BasicQuery", dict(code=find % "new BasicQuery(\"{ email: 'a' }\")"))):
            with self.subTest(label):
                self.project(**args)
                self.assertReported("email")
        self.project(repo="List<Order> findByEmail(String e);")
        finding = [f for f in self.found() if f.id == "RES-MONGO-01"][0]
        self.assertEqual((finding.file, finding.line), ("src/main/java/x/OrderRepository.java", 1))
        self.assertIn("references/faults/mongodb.md", finding.fix)

    def test_kotlin(self):
        self.clear()
        self.conf(self.URI, "application.properties")
        self.file("db/001.js", self.OTHER)
        self.java("Order.kt", self.IMPORTS.replace(";", "\n") +
                  '@Document(collection = "orders")\n@CompoundIndexes(CompoundIndex(def = "{\'name\': 1, \'status\': 1}"))\n'
                  'data class Order(\n  @Id val id: String? = null,\n  val email: String,\n  @Indexed(unique = true) val code: String,\n'
                  '  @field:Indexed val phone: String?,\n  val name: String = "a, b",\n  val address: Address\n) : Base()\n\n'
                  'data class Address(@Indexed val city: String, val zip: String)\nopen class Base { var tenant: String = "" }\n')
        self.java("OrderRepository.kt", "interface OrderRepository : CoroutineCrudRepository<Order, String> {\n"
                  "  suspend fun findByEmail(email: String): Order?\n  @Query(\"{ '\\$or': [ { 'address.zip': ?0 } ] }\")\n  fun a(z: String): Flow<Order>\n"
                  "  fun findByTenant(t: String): Flow<Order>\n  fun findByCode(c: String): Order?\n  fun findByAddressCity(c: String): Order?\n}\n")
        self.java("Dao.kt", self.IMPORTS.replace(";", "\n") +
                  "class Dao(private val template: ReactiveMongoTemplate) {\n"
                  "  fun a(x: String) = template.find<Order>(Query(Criteria.where(\"address.zip\").`is`(x).and(\"tenant\").isEqualTo(x)))\n"
                  "  fun b(x: String) {\n    val query = Query()\n      .addCriteria(Order::address / Address::zip isEqualTo x)\n"
                  "    template.findOne(query, Order::class.java)\n  }\n"
                  "  fun c(x: String) = template.find(Query().apply {\n    addCriteria(Criteria.where(\"name\").ne(x))\n    addCriteria(Order::id isEqualTo x)\n"
                  "  }, Order::class.java)\n  fun d(x: String) = template.find(Query().apply { addCriteria(where(\"address.city\").`is`(x))\n"
                  "    addCriteria(where(\"email\").`is`(x)) }, Order::class.java)\n"
                  "  fun e(x: String) = template.find(Query().apply { addCriteria(where(\"tenant\").`is`(x).and(\"email\").`is`(x)) }, Order::class.java)\n}\n")
        self.assertEqual(sorted(t for _, t in self.mongo()), ["address.zip", "address.zip, tenant", "email", "tenant", "tenant, email"])
        self.assertEqual(sorted(t for _, t in self.mongo("RES-MONGO-02")), ["address.city", "code", "name, status", "phone"])
        self.conf(self.URI + self.AUTO, "application.properties")
        self.assertEqual(self.mongo("RES-MONGO-02"), [])

    def test_record_and_reactive(self):
        self.project("@Document record Order(@Id String id, @Indexed(unique = true) String code, String email, Map<String, Integer> m, "
                     "Address address) { }\nrecord Address(@Indexed String city, String zip) { }")
        self.file("migrations/001.js", "db.order.createIndex({ other: 1 })")
        self.java("R.java", "interface R extends ReactiveMongoRepository<Order, String> { Flux<Order> findByEmail(String e); "
                            "Flux<Order> findByAddressZip(String z); Mono<Order> findByCode(String c); }")
        self.assertEqual(sorted(t for _, t in self.mongo()), ["address.zip", "email"])
        self.assertEqual(sorted(t for _, t in self.mongo("RES-MONGO-02")), ["address.city", "code"])

    def test_field_names(self):
        order = "@Document(\"orders\") class Order { String id; @Field(\"mail\") String email; Address address; List<Item> items; %s } "
        nested = "class Address { String id, city; } class Item { @Field(name = \"code\") String sku; }"
        for repo, js, expected in (
                ("List<Order> findByEmail(String e);", "db.orders.createIndex({ mail: 1 })", ""),
                ("List<Order> findByEmail(String e);", "db.orders.createIndex({ email: 1 })", "mail"),
                ("@Query(\"{ 'email': ?0 }\") List<Order> a(String e);", "db.orders.createIndex({ mail: 1 })", ""),
                ("List<Order> findByAddressCity(String e);", "db.orders.createIndex({ 'address.city': 1 })", ""),
                ("List<Order> findByAddress_City(String e);", "db.orders.createIndex({ 'address.city': 1 })", ""),
                ("@Query(\"{ 'address.city': ?0 }\") List<Order> a(String e);", "db.orders.createIndex({ 'address.city': 1 })", ""),
                ("@Query(\"{ 'address.city': ?0 }\") List<Order> a(String e);", "db.orders.createIndex({ city: 1 })", "address.city"),
                ("List<Order> findByItemsSku(String e);", "db.orders.createIndex({ 'items.code': 1 })", ""),
                ("@Query(\"{ items: { $elemMatch: { sku: ?0 } } }\") List<Order> a(String e);", "db.orders.createIndex({ 'items.code': 1 })", ""),
                ("@Query(\"{ 'items.0.sku': ?0 }\") List<Order> a(String e);", self.OTHER, "items.code"),
                ("List<Order> findByAddressId(String e);", "db.orders.createIndex({ 'address._id': 1 })", ""),
                # not a field of the class: the scan does not guess
                ("List<Order> findByWhatever(String e);", self.OTHER, ""), ("@Query(\"{ '?0': ?1 }\") List<Order> a(String k, String e);", self.OTHER, "")):
            with self.subTest(repo=repo, js=js):
                self.project(order % "" + nested, repo, js=js)
                self.assertReported(expected)
        self.project(order % "" + nested, code="void a() { template.indexOps(Order.class).ensureIndex(new Index().on(\"email\", ASC)); }",
                     repo="List<Order> findByEmail(String e);", js="")
        self.assertReported("")
        self.project(order % "@DBRef Customer customer; Map<String, String> tags;" + nested + " class Customer { String id; String tax; }",
                     "List<Order> findByCustomerTax(String t); @Query(\"{ 'tags.a': ?0 }\") List<Order> a(String e);")
        self.assertReported("tags.a")

    def test_properties_in_a_compound_index(self):
        """Spring translates them to the stored names: address.id is stored as address._id."""
        self.project("@CompoundIndex(def = \"{ 'address.id': 1, 'mail': 1 }\") " + self.ORDER.replace("String city", "String id"),
                     "List<Order> findByAddressId(String i);", conf=self.URI + self.AUTO)
        self.assertReported("")
        self.project("@CompoundIndex(def = \"{ 'address.id': 1 }\") " + self.ORDER.replace("String city", "String id"),
                     code="void a() { template.indexOps(Order.class).ensureIndex(new Index().on(\"address.id\", ASC)); }")
        self.assertEqual(self.mongo("RES-MONGO-02"), [])
        self.project("@CompoundIndex(def = \"{ 'name': 1 }\") " + self.ORDER,      # it may be the one created in the loop
                     code="void a() { for (String f : names) template.indexOps(Order.class).ensureIndex(new Index().on(f, ASC)); }")
        self.assertEqual(self.mongo("RES-MONGO-02"), [])
        self.assertTrue(any("orders (name)" in w for w in self.warnings()))

    def test_inherited_fields_and_collection(self):
        self.project("@Document(\"orders\") abstract class Base { @Indexed String tenant; String email; } class Order extends Base { String name; }",
                     "List<Order> findByTenant(String t); List<Order> findByEmail(String e);")
        self.assertReported("email")
        self.assertEqual(self.mongo("RES-MONGO-02"), [("medium", "tenant")])

    def test_index_that_takes_effect(self):
        repo = "List<Order> findByEmail(String e);"
        java = "void a() { %s }"
        for label, args in (
                ("ensureIndex", dict(code=java % "template.indexOps(Order.class).ensureIndex(new Index().on(\"email\", Direction.ASC).unique());")),
                ("createIndex of Spring", dict(code=java % "template.indexOps(\"orders\").createIndex(new Index(\"email\", Direction.ASC));")),
                ("variable", dict(code=java % "IndexOperations ops = template.indexOps(Order.class);\n var i = new Index().on(\"email\", ASC);\n ops.ensureIndex(i);")),
                ("compound", dict(code=java % "template.indexOps(Order.class).ensureIndex(new CompoundIndexDefinition(new Document(\"email\", 1).append(\"status\", 1)));")),
                ("hashed", dict(code=java % "template.indexOps(Order.class).ensureIndex(HashedIndex.hashed(\"email\"));")),
                ("driver", dict(code=java % "template.getCollection(\"orders\").createIndex(Indexes.ascending(\"email\"), new IndexOptions().unique(true));")),
                ("driver, by class", dict(code=java % "template.getCollection(template.getCollectionName(Order.class)).createIndex(ascending(\"email\", \"name\"));")),
                ("driver, several", dict(code=java % "MongoCollection<Document> c = db.getCollection(\"orders\"); c.createIndexes(List.of("
                                                     "new IndexModel(Indexes.ascending(\"name\")), new IndexModel(Indexes.compoundIndex(Indexes.descending(\"email\"), Indexes.ascending(\"name\")))));")),
                ("driver, document", dict(code=java % "db.getCollection(\"orders\").createIndex(Document.parse(\"{ email: 1 }\"));")),
                ("constants", dict(code="static final String C = \"orders\"; static final String F = \"email\"; "
                                        "void a() { template.indexOps(C).ensureIndex(new Index().on(F, ASC)); }")),
                ("mongock", dict(code="@Execution public void run(MongoTemplate t) { t.indexOps(Order.class).ensureIndex(new Index().on(\"email\", ASC).named(\"mail\")); } "
                                      "@RollbackExecution public void undo(MongoTemplate t) { t.indexOps(Order.class).dropIndex(\"mail\"); }")),
                ("resolver", dict(order=self.ORDER.replace("private String email", "@Indexed private String email"),
                                  code=java % "new MongoPersistentEntityIndexResolver(ctx).resolveIndexFor(Order.class).forEach(ops::ensureIndex);")),
                ("shell", dict(js="db.orders.createIndex({email: 1});")),
                ("shell, more spellings", dict(js="db.getCollection('orders').createIndex(\n  { 'email': -1, status: 1 },\n  { unique: true }\n)")),
                ("node", dict(js="module.exports = { async up(db) { await db.collection(\"orders\").createIndex({ email: 1 }) } }")),
                ("shell, several", dict(js="db.orders.createIndexes([{ name: 1 }, { email: 1 }])")),
                ("another variable for the database", dict(js="const app = db.getSiblingDB('app');\napp.orders.createIndex({ email: 1 })")),
                ("getDB", dict(js="conn = new Mongo('h');\nvar app = conn.getDB('app')\napp.getCollection('orders').createIndex({ email: 1 });\n")),
                ("getSiblingDB in the chain", dict(js="db.getSiblingDB('app').orders.createIndex({ email: 1 })")),
                ("awaited collection", dict(js="await (await db.collection('orders')).createIndex({ email: 1 })")),
                ("transactional", dict(code="@Transactional(rollbackFor = Exception.class) public void run() { "
                                            "template.indexOps(Order.class).ensureIndex(new Index().on(\"email\", ASC)); }")),
                ("transactional, several", dict(code="@Transactional(rollbackFor = {Exception.class}) public void run() throws Exception { if (rollback(x)) { "
                                                     "template.indexOps(Order.class).ensureIndex(new Index().on(\"email\", ASC)); } }")),
                ("class named after the rollback", dict(code="static class RollbackSafeIndexes { void run() { "
                                                             "template.indexOps(Order.class).ensureIndex(new Index().on(\"email\", ASC)); } }")),
                ("wildcard", dict(js="db.orders.createIndex({ '$**': 1 })")),
                ("ttl", dict(js="db.orders.createIndex({ email: 1 }, { expireAfterSeconds: 60 })")),
                ("dropped and created again", dict(js="db.orders.createIndex({email: 1});\ndb.orders.dropIndex('email_1');\ndb.orders.createIndex({email: -1});")),
                ("compound annotation", dict(order="@CompoundIndex(def = \"{'email': 1, 'status': 1}\") " + self.ORDER, conf=self.URI + self.AUTO)),
                ("compound annotations", dict(order="@CompoundIndexes({ @CompoundIndex(name = \"a\", def = \"{'name': 1}\"), @CompoundIndex(name = \"b\", "
                                                    "def = \"{'email': 1}\") }) " + self.ORDER, conf=self.URI + self.AUTO)),
                ("annotation", dict(order=self.ORDER.replace("private String email", "@Indexed(unique = true) private String email"),
                                    conf=self.URI + self.AUTO.replace("true", "${AUTO:true}"))),
                ("autoIndexCreation()", dict(order=self.ORDER.replace("private String email", "@Indexed private String email"),
                                             code="@Override protected boolean autoIndexCreation() { return true; }"))):
            with self.subTest(label):
                args.setdefault("js", self.OTHER)
                self.project(repo=repo, **args)
                self.assertReported("")
                self.assertEqual(self.mongo("RES-MONGO-02"), [])
                self.assertEqual(self.warnings(), [])

    def test_index_that_does_not_serve(self):
        repo = "List<Order> findByEmail(String e);"
        for label, args in (
                ("second field", dict(js="db.orders.createIndex({ status: 1, email: 1 })")),
                ("another collection", dict(js="db.customers.createIndex({ email: 1 })")),
                ("comment", dict(js=self.OTHER + "// db.orders.createIndex({ email: 1 })\n/* db.orders.createIndex({ email: 1 }) */")),
                ("text", dict(js="db.orders.createIndex({ email: 'text' })")),
                ("geo", dict(js="db.orders.createIndex({ email: '2dsphere' })")),
                ("dropped", dict(js=self.OTHER + "db.orders.createIndex({ email: 1 })\ndb.orders.dropIndex('email_1')")),
                ("created by the rollback", dict(code="@RollbackExecution public void b() { "
                                                      "template.indexOps(Order.class).ensureIndex(new Index().on(\"email\", ASC)); }")),
                ("created by down", dict(js=self.OTHER + "exports.down = async function (db) { await db.collection('orders').createIndex({ email: 1 }) }")),
                ("created by down, arrow", dict(js=self.OTHER + "module.exports = { down: async db => { await db.collection('orders').createIndex({ email: 1 }) } }")),
                ("not a script of MongoDB", dict(js=self.OTHER + "store.createIndex('email', 'email', { unique: true })")),
                ("driver text", dict(code="void a() { db.getCollection(\"orders\").createIndex(Indexes.text(\"email\")); }")),
                ("TextIndexed", dict(order=self.ORDER.replace("private String email", "@TextIndexed private String email"), conf=self.URI + self.AUTO))):
            with self.subTest(label):
                self.project(repo=repo, **args)
                self.assertReported("email")

    def test_id_and_unusable_filters(self):
        for repo in ("Optional<Order> findById(String id);", "Order findByIdAndEmail(String id, String e);", "List<Order> findByNameContaining(String n);",
                     "List<Order> findByStatusNot(String s);", "List<Order> findByNameLike(String n);", "List<Order> findByNameRegex(String n);",
                     "List<Order> findByEmailExists(boolean b);", "List<Order> findByEmailIgnoreCase(String e);",
                     "List<Order> findAllByOrderByEmailDesc();", "@Query(\"{ '_id': ?0, email: ?1 }\") Order a(String i, String e);",
                     "@Query(\"{ email: { $regex: ?0 } }\") Order a(String i);", "@Query(\"{ email: { $regex: '^?0', $options: 'i' } }\") Order a(String i);",
                     "@Query(\"{ email: /abc/ }\") Order a();", "@Query(\"{ $text: { $search: ?0 } }\") Order a(String i);", "@Query(\"{}\") Order a();",
                     "@Query(\"{ email: \") Order a();", "@Aggregation(\"{ $match: { email: ?0 } }\") Order findByEmail(String e);"):
            with self.subTest(repo=repo):
                self.project(repo=repo)
                self.assertReported("")
        for query in ("where(\"id\").is(x)", "where(\"email\").regex(x)", "where(\"email\").ne(x)", "where(\"email\").not().in(x)", "where(key).is(x)",
                      "where(\"email\").is(x).and(key).is(y)", "new Criteria().andOperator(list)", "build(x)", "where(\"email\").regex(\"^a\", \"i\")"):
            with self.subTest(query=query):
                self.project(code="List<Order> a(String x) { return template.find(new Query(%s), Order.class); }" % query)
                self.assertReported("")

    def test_or_needs_an_index_for_each_side(self):
        js = "db.orders.createIndex({ email: 1 })"
        for repo in ("List<Order> findByEmailOrName(String e, String n);", "@Query(\"{ $or: [ { email: ?0 }, { name: ?1 } ] }\") List<Order> a(String e, String n);"):
            self.project(repo=repo, js=js)
            self.assertReported("name")
        self.project(code="void a() { template.find(query(new Criteria().orOperator(where(\"email\").is(x), where(\"name\").is(y))), Order.class); }", js=js)
        self.assertReported("name")
        self.project(repo="@Query(\"{ email: ?0, $or: [ { status: 1 }, { name: ?1 } ] }\") List<Order> a(String e, String n);", js=js)
        self.assertReported("")

    def test_cannot_be_determined(self):
        """No finding when the collection, or a criterion, is not known."""
        for code in ("void a(Class<?> type) { template.find(query(where(\"email\").is(x)), type); }",
                     "void a(String c) { template.find(query(where(\"email\").is(x)), Order.class, c); }",
                     "void a(Query q) { template.find(q, Order.class); }",
                     "void a() { Query q = query(where(\"email\").is(x)); restrict(q); template.find(q, Order.class); }",
                     "void a() { jpa.find(query(where(\"email\").is(x)), Order.class); } R2dbcEntityTemplate jpa;"):
            with self.subTest(code=code):
                self.project(code=code)
                self.assertReported("")
        for code, js in (("void a() { for (String f : List.of(\"email\")) template.indexOps(Order.class).ensureIndex(new Index().on(f, ASC)); }", self.OTHER),
                         ("void a(Class<?> type) { template.indexOps(type).ensureIndex(new Index().on(\"email\", ASC)); }", self.OTHER),
                         ("void a() { ops().ensureIndex(d); } Stream<IndexDefinition> all;", self.OTHER),
                         ("void a(IndexOperations ops) { all.forEach(ops::ensureIndex); }", self.OTHER),
                         ("", "db.runCommand({ createIndexes: 'orders', indexes: [{ key: { email: 1 }, name: 'e' }] })"),
                         ("", self.OTHER + "getCollectionFrom(app).createIndex({ email: 1 })"), ("", self.OTHER + "orders.createIndex(keys)"),
                         ("", "for (const c of names) { db.getCollection(c).createIndex({ email: 1 }) }")):
            with self.subTest(code=code, js=js):
                self.project(repo="List<Order> findByEmail(String e);", code=code, js=js)
                self.assertReported("")
                self.assertEqual([w for w in self.warnings() if "orders (email)" in w and "not verified" in w], self.warnings())
                self.assertEqual(len(self.warnings()), 1)

    def test_few_values_is_low(self):
        self.project(repo="List<Order> findByStatus(String s);")
        self.assertEqual(self.mongo(), [("low", "status")])

    def test_only_annotated(self):
        order = self.ORDER.replace("private String email", "@Indexed private String email")
        repo = "List<Order> findByEmail(String e);"
        for conf in ("", self.AUTO.replace("true", "false")):
            self.project(order, repo, conf=self.URI + conf)
            self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo()), ([("medium", "email")], []))
        self.assertEqual([f.line for f in self.found() if f.id == "RES-MONGO-02"], [2])
        self.project(order, repo, conf=self.URI + self.AUTO)
        self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo()), ([], []))
        self.project(order, repo, js="db.orders.createIndex({ email: 1 })")
        self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo()), ([], []))
        self.project(order, repo, conf=self.URI + self.AUTO.replace("true", "${AUTO}"))
        self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo()), ([], []))
        self.assertTrue(any("auto-index-creation" in w and "orders (email)" in w for w in self.warnings()))
        self.project(order, repo)                     # true only in one profile
        self.conf(self.AUTO, "application-dev.properties")
        self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo()), ([], []))
        self.assertTrue(any("auto-index-creation" in w for w in self.warnings()))
        self.project(order, repo, conf="")
        for profile, sure in (("dev", False), ("", True)):
            self.conf("spring:\n  data:\n    mongodb:\n      uri: mongodb://h/db?timeoutMS=5\n---\nspring:\n  %sdata:\n    mongodb:\n      "
                      "auto-index-creation: true\n" % (profile and "config.activate.on-profile: %s\n  " % profile))
            self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo()), ([], []))
            self.assertEqual([w for w in self.warnings() if "not the same in every profile" in w] == [], sure)

    def test_class_without_document(self):
        """Spring creates the indexes of the classes with @Document only."""
        order = self.ORDER.replace("@Document(\"orders\") ", "").replace("private String email", "@Indexed private String email")
        for conf in (self.AUTO, self.AUTO.replace("true", "${AUTO}")):
            self.project(order, "List<Order> findByEmail(String e);", js="db.order.createIndex({ other: 1 })", conf=self.URI + conf)
            self.assertEqual((self.mongo("RES-MONGO-02"), self.mongo(), self.warnings()), ([("medium", "email")], [], []))

    def test_what_the_annotation_promised(self):
        for args, note in (("(unique = true)", True), ("(unique = false)", False), ("", False)):
            self.project(self.ORDER.replace("private String email", "@Indexed%s private String email" % args))
            found = [f for f in self.found() if f.id == "RES-MONGO-02"]
            self.assertEqual(["repeated values are accepted" in f.message for f in found], [note])

    def test_not_a_stored_field(self):
        for field in ("static String email;", "transient String email;", "@Transient String email;"):
            self.project(self.ORDER.replace("private String email;", field), "List<Order> findByEmail(String e);")
            self.assertReported("")

    def test_migrations_run_in_the_order_of_the_numbers(self):
        create, drop = "db.orders.createIndex({ email: 1 })", "db.orders.dropIndex('email_1')"
        for second, tenth, expected in ((create, drop, "email"), (drop, create, "")):
            self.project(repo="List<Order> findByEmail(String e);")
            self.file("migrations/2.js", second)
            self.file("migrations/10.js", tenth)
            self.assertReported(expected)

    def test_template_of_unknown_type(self):
        code = "List<Order> a(String x) { var t = make(); return t.find(query(where(\"email\").is(x)), Order.class); }"
        self.project(code=code)
        self.assertReported("email")
        self.java("Dao.java", "import org.springframework.data.r2dbc.core.*;\n" + self.IMPORTS + "class Dao { %s }" % code)
        self.assertReported("")

    def test_naming_strategy_in_code(self):
        order, repo = "@Document(\"orders\") class Order { String id; String taxId; }", "Order findByTaxId(String t);"
        shapes = ("void c(MongoMappingContext c) { c.setFieldNamingStrategy(new %s()); }", "protected FieldNamingStrategy fieldNamingStrategy() { return new %s(); }")
        for shape in shapes:
            self.project(order, repo, code=shape % "SnakeCaseFieldNamingStrategy", js="db.orders.createIndex({ tax_id: 1 })")
            self.assertReported("")
            self.assertEqual(self.warnings(), [])
            self.project(order, repo, code=shape % "SnakeCaseFieldNamingStrategy")
            self.assertReported("tax_id")
            self.project(order, repo, code=shape % "Mine")
            self.assertReported("")
            self.assertTrue(any("naming strategy" in w for w in self.warnings()))
            self.project(order, repo, code=shape % "PropertyNameFieldNamingStrategy")
            self.assertReported("taxId")

    def test_large_project(self):
        """Close to linear: before, 2000 methods took a minute and 1200 classes 8 seconds."""
        hits: List[List[stores.Hit]] = []

        def project(n: int) -> Callable[[], object]:
            order = "@Document(\"orders\") class Order { String id; String email; }"
            methods = "".join("\n List<Order> a%d(String x) { Query q = query(where(\"email\").is(x)); return template.find(q, Order.class); }" % i for i in range(5 * n))
            derived = "interface R extends MongoRepository<Order, String> { %s }" % " ".join("List<Order> findBy%sEmail(String e);" % "" for _ in range(5 * n))
            texts = {"Order.java": order, "Dao.java": "class Dao { MongoTemplate template; IndexOperations ops; " + methods + " }", "R.java": derived}
            texts.update({"E%d.java" % i: "@Document class E%d { String id; @Indexed String email; Order o; void a() { "
                                          "t.indexOps(E%d.class).ensureIndex(new Index().on(\"email\", ASC)); } }" % (i, i) for i in range(3 * n)})
            scanner = scan_risks.Scanner(self.tmp)
            scanner.stores = stores.Stores(["mongodb"], "")
            for name, text in texts.items():
                text = "package x;\n" + self.IMPORTS + text
                scanner.sources.append(scan_risks.SourceFile(name, name, text, False, scan_risks.mask_source(text)))
            scanner.clean = {s.rel: scan_risks.without_comments(s.text) for s in scanner.sources}
            scanner.repo_stores, scanner.repo_entities = {"R.java#R": "mongodb"}, {"R.java#R": ("Order.java", "Order")}
            return lambda: hits.append(rules_mongo.find(scanner)[0])
        self.assertLinear(project, 100)
        self.assertEqual([h.rule for h in hits[-1]], ["RES-MONGO-01"])
        self.assertIn("3999 more", hits[-1][0].message)

    def test_no_index_anywhere(self):
        self.project(repo="List<Order> findByEmail(String e); List<Order> findByNameAndStatus(String n, String s);", js="")
        self.assertEqual(self.mongo(), [])
        self.assertEqual(len(self.warnings()), 1)
        self.assertRegex(self.warnings()[0], r"not verified.*orders \(email\), orders \(name, status\)")
        self.project(self.ORDER.replace("String name", "@Indexed String name"), "List<Order> findByEmail(String e); List<Order> findByName(String n);", js="")
        self.assertEqual((self.mongo(), self.mongo("RES-MONGO-02")), ([], [("medium", "name")]))
        self.assertEqual(len(self.warnings()), 1)
        self.assertNotIn("name", self.warnings()[0].split("orders", 1)[1])

    def test_timeout(self):
        key = "spring.data.mongodb.uri="
        for text, expected in (
                (key + "mongodb://h/db", "medium"), ("spring.mongodb.uri=mongodb+srv://h/db?retryWrites=true", "medium"),
                (key + "mongodb://h/db?timeoutMS=2000", ""), (key + "mongodb://h/db?w=1&socketTimeoutMS=2000", ""), (key + "mongodb://h/db?sockettimeoutms=2000", ""),
                (key + "mongodb://h/db?socketTimeoutMS=0", "medium"), (key + "mongodb://h/db?timeoutMS=0&socketTimeoutMS=5", "medium"),
                (key + "mongodb://h/db?connectTimeoutMS=2000", "medium"), (key + "mongodb://h/db?timeoutMS=${T}", ""),
                (key + "mongodb://h/db?timeoutMS=${T:0}", "medium"),
                (key + "${MONGO_URI}", "warning"), (key + "mongodb://h/db?${OPTIONS}", "warning"), (key + "${MONGO_URI:mongodb://h/db}", "medium"),
                (key + "mongodb://${HOST}/db", "medium"), ("spring.data.mongodb.host=h", "medium"), ("app.orders.uri=mongodb://h/db", "medium"),
                ("spring.data.mongodb.database=x", "warning")):
            with self.subTest(text=text):
                self.project(conf=text + "\n")
                found = [f for f in self.found() if f.id == "RES-MONGO-03"]
                self.assertEqual([f.severity for f in found], ["medium"] if expected == "medium" else [])
                self.assertEqual(any("timeout" in w and "not verified" in w for w in self.warnings()), expected == "warning")
        self.project(conf=key + "mongodb://h/db${MONGO_OPTIONS}\n")
        self.assertTrue(any("timeout not verified" in w for w in self.warnings()))
        for code, silent in (("b.applyToSocketSettings(s -> s.connectTimeout(1, SECONDS).readTimeout(2, SECONDS))", True),
                             ("b.applyToSocketSettings(s -> s.connectTimeout(1, SECONDS))", False),
                             ("b.applyToSocketSettings(s -> s.readTimeout(0, SECONDS))", False), ("b.timeout(2, SECONDS)", True)):
            with self.subTest(code=code):
                self.project(conf=key + "mongodb://h/db\n", code="MongoClientSettingsBuilderCustomizer c() { MongoClientSettings.Builder x; return b -> %s; }" % code)
                self.assertEqual([f.id for f in self.found() if f.id == "RES-MONGO-03"], [] if silent else ["RES-MONGO-03"])

    def test_timeout_by_profile(self):
        """The machine of a developer is not the service; the others have to agree."""
        yml = "spring:\n  data:\n    mongodb:\n      uri: %s\n"
        document = "---\nspring:\n  config:\n    activate:\n      on-profile: %s\n  data:\n    mongodb:\n      uri: %s\n"
        bad, good, hidden = "mongodb://h/db", "mongodb://h/db?timeoutMS=5", "${MONGO_URI}"
        base, prod, dev = "application.yml", "application-prod.yml", "application-dev.yml"
        for files, expected in (
                ({base: bad, prod: good}, [base]), ({base: good, prod: bad}, [prod]), ({base: good, prod: hidden}, [prod]), ({base: bad, prod: hidden}, [base, prod]),
                ({base: good, prod: good}, []), ({base: bad, prod: bad}, "finding"), ({base: good, dev: bad}, []), ({base: bad, dev: good}, "finding"),
                ({base: good, "application-docker-compose.yml": bad}, []), ({dev: bad}, [""]), ({base: hidden, prod: hidden}, [base, prod])):
            with self.subTest(files=files):
                self.project(conf="")
                for name, uri in files.items():
                    self.conf(yml % uri, name)
                self.assertTimeout(expected)
        for text, expected in (
                (yml % good + document % ("dev", bad), []), (yml % good + document % ("local | test", bad), []), (yml % good + document % ("dev | prod", bad), [base]),
                (yml % good + document % ("'!dev'", bad), [base]), (yml % good + document % ("prod", bad), [base]), (yml % bad + document % ("prod", good), [base]),
                (yml % good + "---\nspring:\n  profiles: dev\n  data:\n    mongodb:\n      uri: %s\n" % bad, []),
                (yml % good + document % ("[dev, local]", bad), []), (yml % bad + document % ("prod", bad), "finding")):
            with self.subTest(text=text):
                self.project(conf="")
                self.conf(text)
                self.assertTimeout(expected)
        key = "spring.data.mongodb.uri="
        for text, expected in ((key + good + "\n#---\n" + key + bad + "\nspring.config.activate.on-profile=dev\n", []),
                               (key + good + "\n#---\nspring.config.activate.on-profile=prod\n" + key + bad + "\n", ["application.properties"])):
            with self.subTest(text=text):
                self.project(conf=text)
                self.assertTimeout(expected)

    def assertTimeout(self, expected) -> None:
        """"finding", or the files the warning names; none: silent."""
        self.assertEqual(len([f for f in self.found() if f.id == "RES-MONGO-03"]), int(expected == "finding"))
        warned = [w for w in self.warnings() if "timeout not verified" in w]
        self.assertEqual(len(warned), int(isinstance(expected, list) and bool(expected)))
        if warned and expected != [""]:
            self.assertEqual(sorted(set(re.findall(r"application[\w-]*\.\w+", warned[0]))), sorted(expected))

    def test_stores_do_not_mix(self):
        """The same class and repository names in JPA and in MongoDB."""
        self.clear()
        self.conf(self.URI + self.AUTO, "application.properties")
        self.file("a.js", "db.orders.createIndex({ other: 1 })")
        self.file("db/V1.sql", "create table orders (id int primary key, email varchar(9), phone varchar(9));")
        self.file("src/main/java/a/Order.java", "package a; @Entity @Table(name = \"orders\") class Order { @Id Long id; String email; String phone; }")
        self.file("src/main/java/a/OrderRepository.java", "package a; interface OrderRepository extends JpaRepository<Order, Long> { Order findByEmail(String e); }")
        self.file("src/main/java/b/Order.java", "package b; " + self.IMPORTS + "@Document(\"orders\") class Order { String id; String email; String phone; }")
        self.file("src/main/java/b/OrderRepository.java", "package b; interface OrderRepository extends MongoRepository<Order, String> { Order findByPhone(String e); }")
        found = {(f.id, f.file) for f in self.found() if f.id in ("RES-DB-03", "RES-MONGO-01")}
        self.assertEqual(found, {("RES-DB-03", "src/main/java/a/OrderRepository.java"), ("RES-MONGO-01", "src/main/java/b/OrderRepository.java")})

    def test_store_absent(self):
        self.url("jdbc:postgresql://h/x")
        self.file("a.js", "db.orders.createIndex({ email: 1 })")
        self.java("Order.java", "import org.springframework.data.elasticsearch.annotations.*; @Document(indexName = \"o\") class Order { String email; }")
        self.java("R.java", "interface R extends ElasticsearchRepository<Order, String> { Order findByEmail(String e); }")
        self.assertEqual([f for f in self.found() if "MONGO" in f.id] + self.warnings(), [])

    def test_naming_strategy(self):
        order = "@Document(\"orders\") class Order { String id; String taxId; }"
        repo = "Order findByTaxId(String t);"
        strategy = "spring.data.mongodb.field-naming-strategy=%s\n"
        self.project(order, repo, js="db.orders.createIndex({ tax_id: 1 })", conf=self.URI + strategy % "org.springframework.data.mapping.model.SnakeCaseFieldNamingStrategy")
        self.assertReported("")
        self.project(order, repo, conf=self.URI + strategy % "x.Mine")
        self.assertReported("")
        self.assertTrue(any("not verified" in w for w in self.warnings()))

    def test_message_identifies_the_risk(self):
        """No counts or advice before the dash: state.py uses it as the identity."""
        self.project(self.ORDER.replace("String name", "@Indexed String name"), "Order findByEmail(String e);", conf="spring.data.mongodb.uri=mongodb://h/db\n")
        heads = {f.id: f.message.split(" — ")[0] for f in self.found() if "MONGO" in f.id}
        self.java("Other.java", "interface Other extends MongoRepository<Order, String> { long countByEmail(String e); }")
        self.assertEqual({f.id: f.message.split(" — ")[0] for f in self.found() if "MONGO" in f.id}, heads)
        self.assertEqual(sorted(heads), ["RES-MONGO-01", "RES-MONGO-02", "RES-MONGO-03"])
        self.assertTrue(any("1 more" in f.message for f in self.found() if f.id == "RES-MONGO-01"))

    def test_malformed_input_is_linear(self):
        cases = lambda n: (("json", "db.orders.createIndex(" + "{a:" * n, ""), ("calls", "db.orders.createIndex(" * n, ""),
                           ("nested", "db.orders.createIndex(" + "{a:" * n + "1" + "}" * n + ")", ""),
                           ("brackets", "db.orders.createIndex({ a: " + "[" * n + " })", ""), ("quote", "db.orders.createIndex({ '" + "a" * n * 4, ""),
                           ("blocks", "{" * n + "db.orders.createIndex({ a: 1 });" * 100, ""), ("lines", "x = db.orders" + "\n" * n * 4 + "x.createIndex({ a: 1 })", ""),
                           ("criteria", "", "void a() { template.find(" + "where(\"a\").and(" * n), ("spaces", "db" + " " * n * 4 + "x", ""),
                           ("nested criteria", "", "void a() { template.find(" + "query(" * n + ")" * n + ", Dao.class); }"),
                           ("dots", "", "void a() { " + "a." * n * 2), ("generic", "", "void a() { template.find" + "<" * n * 2),
                           ("fields", "", "@Indexed(" * n), ("words", "", "a " * n * 3 + ";"))  # noqa: E731

        def run(case: int, n: int) -> Callable[[], object]:        # only this module: the scan as a whole is not what is measured
            _, js, code = cases(n)[case]
            scanner = scan_risks.Scanner(self.tmp)
            scanner.stores = stores.Stores(["mongodb"], "")
            text = self.IMPORTS + "@Document class Dao { MongoTemplate template; " + code + " }"
            scanner.sources = [scan_risks.SourceFile("Dao.java", "Dao.java", text, False, scan_risks.mask_source(text))]
            scanner.js_files = [scan_risks.SourceFile("a.js", "a.js", js, False, scan_risks.mask_source(js))]
            scanner.clean = {s.rel: scan_risks.without_comments(s.text) for s in scanner.sources + scanner.js_files}
            return lambda: rules_mongo.find(scanner)
        for case, (label, _, _) in enumerate(cases(1)):
            with self.subTest(label):
                self.assertLinear(lambda n: run(case, n), 2000)


class TestRedis(Fixture):
    TTL = "spring.cache.redis.time-to-live=10m\n"
    TYPE = "spring.cache.type=redis\n"
    CACHED = "@Cacheable(\"products\") Product get(long id) { return null; }"

    def redis(self, body: str, fields: str = "private final StringRedisTemplate redis;", conf: str = "", name: str = "Dao.java") -> List[Tuple[str, str]]:
        """(rule, severity) of what the scan finds in one class."""
        self.clear()
        self.conf(conf, "application.properties")
        if name.endswith(".kt"):
            self.java(name, "class Dao(%s) {\n%s\n}" % (fields, body))
        else:
            self.java(name, "class Dao {\n%s\n%s\n}" % (fields, body))
        return self.hits()

    def hits(self) -> List[Tuple[str, str]]:
        return sorted((f.id[-8:], f.severity) for f in self.found() if f.id.startswith("RES-REDIS"))

    def kotlin(self, body: str, fields: str = "private val redis: StringRedisTemplate", conf: str = "") -> List[Tuple[str, str]]:
        return self.redis(body, fields, conf, "Dao.kt")

    def test_keys_and_flush(self):
        for label, body in (
                ("template", "void a() { redis.keys(\"a*\"); }"),
                ("this", "void a() { for (String k : this.redis.keys(\"a*\")) { } }"),
                ("argument", "void a() { redis.delete(redis\n  .keys(\"a*\")); }"),
                ("jedis", "void a(JedisPool pool) { try (Jedis jedis = pool.getResource()) { jedis.keys(\"a*\"); } }"),
                ("jedis in var", "void a(JedisPool pool) { try (var jedis = pool.getResource()) { jedis.keys(\"a*\"); } }"),
                ("connection", "void a(RedisConnection connection) { connection.flushAll(); }"),
                ("chain", "void a() { redis.getConnectionFactory().getConnection().serverCommands().flushDb(); }"),
                ("server commands", "void a() { x.serverCommands().flushDb(); }"),
                ("callback", "void a() { redis.execute((RedisCallback<Object>) c -> { c.flushAll(); return null; }); }"),
                ("callback without a cast", "void a() { redis.execute(c -> c.keyCommands().keys(p)); }"),
                ("lettuce", "void a(StatefulRedisConnection<String, String> c) { c.sync().flushall(); }"),
                ("generic template", "void a(RedisTemplate<String, Object> t) { t.keys(\"a*\"); }")):
            with self.subTest(label):
                self.assertEqual(self.redis(body), [("REDIS-01", "high")])
        for label, body in (("template", "fun a() = redis.keys(\"a*\")"), ("connection", "fun a() { redis.connectionFactory!!.connection.serverCommands().flushDb() }"),
                            ("callback", "fun a() { redis.execute { c -> c.flushAll() } }")):
            with self.subTest("kotlin " + label):
                self.assertEqual(self.kotlin(body), [("REDIS-01", "high")])

    def test_keys_that_are_not_the_command(self):
        for label, body in (
                ("hash", "void a() { redis.opsForHash().keys(\"h\"); }"),
                ("hash operations", "void a(HashOperations<String, String, String> h) { h.keys(\"h\"); }"),
                ("map", "void a(Map<String, String> map) { map.keys(); }"),
                ("concurrent map", "ConcurrentHashMap<String, String> m; void a() { m.keys(); m.keys(\"a\"); }"),
                ("scan", "void a() { redis.scan(options); }"),
                ("comment", "void a() { // redis.keys(\"a*\")\n /* redis.keys(\"a*\") */ String s = \"redis.keys(x)\"; }"),
                ("the name says it, the type does not", "void a(KeyStore redisTemplate) { redisTemplate.keys(\"a\"); }"),
                ("another variable with the name", "void a(Registry redis) { redis.keys(\"a\"); }"),
                ("lambda parameter with the name", "void a() { all.forEach(redis -> redis.keys(\"a\")); }"),
                ("asynchronous", "void a(RedisConnection c) { c.serverCommands().flushDb(FlushOption.ASYNC); }"),
                ("other flush", "void a(Memcached c) { c.flushAll(); }")):
            with self.subTest(label):
                self.assertEqual(self.redis(body), [])
        self.assertEqual(self.kotlin("fun a() { redis.opsForHash<String, String>().keys(\"h\") }"), [])
        self.assertEqual(self.kotlin("fun a(m: Map<String, String>) { m.keys(\"h\") }"), [])

    def test_test_code_never_fires(self):
        for path in ("src/test/java/x/A.java", "src/integrationTest/java/x/A.java", "src/main/java/x/DaoIT.java"):
            with self.subTest(path):
                self.clear()
                self.java("App.java", "class App { StringRedisTemplate redis; }")
                self.file(path, "class A { StringRedisTemplate redis; void a() { redis.keys(\"*\"); redis.opsForValue().set(k, v); } }")
                self.assertEqual(self.hits(), [])

    def test_cache_without_expiration(self):
        manager = "@Bean %s cacheManager(RedisConnectionFactory f) { return RedisCacheManager.builder(f)%s.build(); }"
        config = "RedisCacheConfiguration.defaultCacheConfig()"
        fires, silent = [("REDIS-02", "medium")], []
        for label, body, conf, expected in (
                ("type", self.CACHED + self.CACHED, self.TYPE, fires),
                ("type with a default", self.CACHED, "spring.cache.type=${CACHE:redis}\n", fires),
                ("manager", self.CACHED + manager % ("RedisCacheManager", ""), "", fires),
                ("manager with a configuration", self.CACHED + manager % ("CacheManager", ".cacheDefaults(%s.disableCachingNullValues())" % config), "", fires),
                ("zero is no expiration", self.CACHED, self.TYPE + "spring.cache.redis.time-to-live=0\n", fires),
                ("property", self.CACHED, self.TYPE + self.TTL, silent),
                ("camel case", self.CACHED, self.TYPE + "spring.cache.redis.timeToLive=600000\n", silent),
                ("hidden value", self.CACHED, self.TYPE + "spring.cache.redis.time-to-live=${CACHE_TTL}\n", silent),
                ("entryTtl", self.CACHED + manager % ("CacheManager", ".cacheDefaults(%s.entryTtl(Duration.ofMinutes(5)))" % config), "", silent),
                ("configuration bean", self.CACHED + "@Bean RedisCacheConfiguration c() { return %s.entryTtl(ttl); }" % config, self.TYPE, silent),
                ("customizer", self.CACHED + "@Bean RedisCacheManagerBuilderCustomizer c() { return b -> b.withCacheConfiguration(\"products\", %s.entryTtl(ttl)); }" % config,
                 self.TYPE, silent),
                ("caffeine", self.CACHED + "@Bean CacheManager m() { return new CaffeineCacheManager(); }", "", silent),
                ("caffeine by type", self.CACHED, "spring.cache.type=caffeine\n", silent),
                ("caffeine and redis", self.CACHED + manager % ("CacheManager", "") + "@Bean CacheManager m() { return new CaffeineCacheManager(); }", "", silent),
                ("nothing cached", "", self.TYPE, silent),
                ("commented", "// " + self.CACHED, self.TYPE, silent)):
            with self.subTest(label):
                self.assertEqual(self.redis(body, conf=conf), expected)
                self.assertFalse([w for w in self.warnings() if "Redis" in w])
        self.assertEqual(self.kotlin("@Cacheable(\"products\") fun get(id: Long): Product? = null", conf=self.TYPE), fires)
        self.assertEqual(self.kotlin("@Cacheable(\"products\") fun get(id: Long): Product? = null", conf=self.TYPE + self.TTL), silent)

    def test_cache_profiles(self):
        self.redis(self.CACHED, conf=self.TYPE)
        self.conf(self.TTL, "application-dev.properties")
        self.assertEqual(self.hits(), [("REDIS-02", "medium")])
        self.conf(self.TTL, "application-prod.properties")
        self.assertEqual(self.hits(), [])
        self.redis(self.CACHED, conf="spring.cache.type=caffeine\n")
        self.conf(self.TYPE, "application-dev.properties")
        self.assertEqual(self.hits(), [])

    def test_cache_provider_not_visible(self):
        self.assertEqual(self.redis(self.CACHED), [])
        self.assertTrue(any("not verified" in w and "Redis" in w for w in self.warnings()))
        self.redis(self.CACHED, conf=self.TTL)
        self.assertFalse(any("Redis" in w for w in self.warnings()))

    def test_value_without_expiration(self):
        fires, silent = [("REDIS-02", "low")], []
        ops = "private final ValueOperations<String, String> ops;"
        for label, body, expected in (
                ("set", "void a() { redis.opsForValue().set(k, v); }", fires),
                ("call as a value", "void a() { redis.opsForValue().set(key(id), json(of(id, x))); }", fires),
                ("variable", "void a() { ValueOperations<String, String> ops = redis.opsForValue(); ops.set(k, v); }", fires),
                ("var", "void a() { var ops = redis.opsForValue(); ops.set(k, v); }", fires),
                ("field", ops + "void a() { ops.set(k, v); }", fires),
                ("bound", "void a() { redis.boundValueOps(k).set(v); }", fires),
                ("offset", "void a() { redis.opsForValue().set(k, v, 60L); }", fires),
                ("expire of another key", "void a() { redis.opsForValue().set(\"config:\" + id, v); redis.expire(\"cart:\" + id, ttl); }", fires),
                ("Duration", "void a() { redis.opsForValue().set(k, v, Duration.ofMinutes(5)); }", silent),
                ("TimeUnit", "void a() { redis.opsForValue().set(k, v, 5, MINUTES); }", silent),
                ("variable duration", "void a() { redis.opsForValue().set(k, v, ttl); }", silent),
                ("bound with a duration", "void a() { redis.boundValueOps(k).set(v, ttl); }", silent),
                ("expire", "void a() { redis.opsForValue().set(k, v); redis.expire(k, ttl); }", silent),
                ("expireAt in another method", "void a() { redis.opsForValue().set(k, v); } void b() { redis.expireAt(k, at); }", silent),
                ("expire with the same prefix", "void a() { redis.opsForValue().set(\"cart:\" + id, v); redis.expire(\"cart:\" + cart.id(), ttl); }", silent),
                ("bound expire", "void a() { var b = redis.boundValueOps(k); b.set(v); b.expire(ttl); }", silent),
                ("session callback", "void a() { redis.execute(new SessionCallback<Object>() { public Object execute(RedisOperations o) { "
                                     "o.multi(); o.opsForValue().set(k, v); o.expire(k, ttl); return o.exec(); } }); }", silent),
                ("script", "RedisScript<Long> touch; void a() { redis.opsForValue().set(k, v); redis.execute(touch, List.of(k)); }", silent),
                ("helper in the class", "void a() { redis.opsForValue().set(k, v); limit(k); } void limit(String key) { redis.expire(key, ttl); }", silent),
                ("map", "void a(Cache<String, String> c) { c.set(k, v); }", silent),
                ("hash", "void a() { redis.opsForHash().put(k, f, v); }", silent),
                ("setIfPresent", "void a() { redis.opsForValue().setIfPresent(k, v); }", silent),
                ("other set of the name", ops + "void a(Settings ops) { ops.set(k, v); }", silent)):
            with self.subTest(label):
                self.assertEqual(self.redis(body), expected)
        self.assertEqual(self.kotlin("fun a() { redis.opsForValue().set(k, v) }"), fires)
        self.assertEqual(self.kotlin("fun a() { val ops = redis.opsForValue()\n ops.set(k, v) }"), fires)
        self.assertEqual(self.kotlin("fun a() { redis.opsForValue().set(k, v, ttl) }"), silent)
        self.assertEqual(self.kotlin("fun a() { redis.opsForValue().set(k, v) { it.expire(ttl) } }"), silent)

    def test_helper_of_another_class_sets_the_expiration(self):
        self.redis("Ttl ttl; void a() { redis.opsForValue().set(k, v); ttl.limit(k); }")
        self.assertEqual(self.hits(), [("REDIS-02", "low")])
        self.java("Ttl.java", "class Ttl { StringRedisTemplate redis; void limit(String key) { redis.expire(key, day); } }")
        self.assertEqual(self.hits(), [])

    def test_lock_without_expiration(self):
        fires, silent = [("REDIS-03", "medium")], []
        for label, body, expected in (
                ("no duration", "void a() { if (redis.opsForValue().setIfAbsent(k, v)) { } }", fires),
                ("Boolean.TRUE", "void a() { if (Boolean.TRUE.equals(redis.opsForValue().setIfAbsent(k, v))) { } }", fires),
                ("expire afterwards", "void a() { if (redis.opsForValue().setIfAbsent(k, v)) { redis.expire(k, ttl); } }", fires),
                ("bound", "void a() { redis.boundValueOps(k).setIfAbsent(v); }", fires),
                ("Duration", "void a() { redis.opsForValue().setIfAbsent(k, v, Duration.ofSeconds(5)); }", silent),
                ("TimeUnit", "void a() { redis.opsForValue().setIfAbsent(k, v, 5, TimeUnit.SECONDS); }", silent),
                ("bound with a duration", "void a() { redis.boundValueOps(k).setIfAbsent(v, ttl); }", silent),
                ("transaction", "void a(RedisOperations<String, String> o) { o.multi(); o.opsForValue().setIfAbsent(k, v); o.expire(k, ttl); o.exec(); }", silent),
                ("another type", "void a(Registry r) { r.setIfAbsent(k, v); }", silent)):
            with self.subTest(label):
                self.assertEqual(self.redis(body), expected)
        self.assertEqual(self.kotlin("fun a() { if (redis.opsForValue().setIfAbsent(k, v) == true) { work() } }"), fires)
        self.assertEqual(self.kotlin("fun a() { redis.opsForValue().setIfAbsent(k, v, ttl) }"), silent)

    def test_without_redis(self):
        self.assertEqual(self.redis("void a(Cache ops) { ops.keys(\"a\"); ops.setIfAbsent(k, v); }" + self.CACHED, fields=""), [])
        self.assertEqual(self.warnings(), [])

    def test_redis_messages_identify_the_risk(self):
        body = "void a() { redis.keys(p); redis.opsForValue().set(k, v%s); redis.opsForValue().setIfAbsent(k, v); }" + self.CACHED
        heads = []
        for extra in ("", ", 60"):
            self.redis(body % extra, conf=self.TYPE)
            heads.append(sorted(f.message.split(" — ")[0] for f in self.found() if "REDIS" in f.id))
        self.assertEqual(heads[0], heads[1])
        self.assertEqual(len(set(heads[0])), 4)
        self.assertFalse([h for h in heads[0] if re.search(r"\d", h)])

    def test_jpa_cacheable_is_not_the_cache_of_spring(self):
        for label, body in (("import", "import jakarta.persistence.Cacheable; %s"), ("old import", "import javax.persistence.Cacheable; %s"),
                            ("wildcard", "import jakarta.persistence.*; %s"), ("entity", "%s"), ("qualified", "@jakarta.persistence.Cacheable class B { }")):
            with self.subTest(label):
                self.redis("", conf=self.TYPE)
                self.java("A.java", body.replace("%s", "@Entity @Cacheable class A { @Id Long id; }"))
                self.assertEqual(self.hits(), [])
                self.conf("", "application.properties")
                self.assertFalse([w for w in self.warnings() if "Redis" in w])
        for label, body in (("import", "import org.springframework.cache.annotation.Cacheable; import jakarta.persistence.*; class A { %s }"),
                            ("wildcard", "import org.springframework.cache.annotation.*; @Entity class E { } class A { %s }"),
                            ("CachePut", "class A { @CachePut(\"products\") Product put(Product p) { return p; } }")):
            with self.subTest("spring " + label):
                self.redis("", conf=self.TYPE)
                self.java("A.java", body.replace("%s", self.CACHED))
                self.assertEqual(self.hits(), [("REDIS-02", "medium")])

    def test_cache_expiration_in_code(self):
        fires, silent = [("REDIS-02", "medium")], []
        manager = "@Bean RedisCacheManager m(RedisTemplate t) { RedisCacheManager m = new RedisCacheManager(t); %s return m; }"
        for label, body, expected in (
                ("redisson", "@Bean CacheManager m(RedissonClient c) { return new RedissonSpringCacheManager(c, \"classpath:/cache.yaml\"); }", silent),
                ("default expiration", manager % "m.setDefaultExpiration(600);", silent),
                ("expirations by cache", manager % "m.setExpires(times);", silent),
                ("no default expiration", manager % "m.setDefaultExpiration(0);", fires),
                ("header of an answer", "void a(HttpHeaders h) { h.setExpires(0L); }", fires),
                ("zero", "@Bean RedisCacheConfiguration c() { return RedisCacheConfiguration.defaultCacheConfig().entryTtl(Duration.ZERO); }", fires)):
            with self.subTest(label):
                self.assertEqual(self.redis(self.CACHED + body, conf=self.TYPE), expected)

    def test_import_of_the_manager_is_not_use(self):
        self.redis(self.CACHED)
        self.java("A.java", "import org.springframework.data.redis.cache.RedisCacheManager; class A { }")
        self.assertEqual(self.hits(), [])
        self.assertTrue(any("Redis cache expiration not verified" in w for w in self.warnings()))

    def test_other_ways_to_give_the_expiration(self):
        low = [("REDIS-02", "low")]
        write = "redis.opsForValue().set(%s, v); "
        for label, body, expected in (
                ("getOperations", "ValueOperations<String, String> ops; void a() { ops.set(k, v); ops.getOperations().expire(k, ttl); }", []),
                ("getAndExpire", "void a() { redis.opsForValue().set(k, v); redis.opsForValue().getAndExpire(k, ttl); }", []),
                ("redisson", "RedissonClient redisson; void a() { " + write % "k" + "redisson.getBucket(k).expire(ttl); }", []),
                ("redisson with another key", "RedissonClient redisson; void a() { " + write % '"a:" + k' + 'redisson.getBucket("b:" + k).expire(ttl); }', low),
                ("write of redisson", "RedissonClient redisson; void a() { redisson.getBucket(k).set(v); }", []),
                ("wrapped key", "void a(RedisConnection c) { " + write % "key(id)" + "c.expire(raw(key(id)), 60); }", []),
                ("wrapped key with another argument", "void a(RedisConnection c) { " + write % "key(id)" + "c.expire(raw(key(o.id())), 60); }", []),
                ("key of another method", "void a() { " + write % "cart(id)" + "redis.expire(session(id), ttl); }", low),
                ("same method", "void a() { " + write % "cart(id)" + "redis.expire(cart(o.id()), ttl); }", [])):
            with self.subTest(label):
                self.assertEqual(self.redis(body), expected)
        for label, body, expected in (
                ("operations", "fun a(ops: ValueOperations<String, String>) { ops.set(k, v); ops.operations.expire(k, t) }", []),
                ("expireAndAwait", "suspend fun a() { redis.opsForValue().setAndAwait(k, v); redis.expireAndAwait(k, t) }", []),
                ("setAndAwait", "suspend fun a() { redis.opsForValue().setAndAwait(k, v) }", low),
                ("setAndAwait with a duration", "suspend fun a() { redis.opsForValue().setAndAwait(k, v, ttl) }", []),
                ("setIfAbsentAndAwait", "suspend fun a() { redis.opsForValue().setIfAbsentAndAwait(k, v) }", [("REDIS-03", "medium")]),
                ("keysAsFlow", "fun a() = redis.keysAsFlow(p)", [("REDIS-01", "high")]),
                ("scanAsFlow", "fun a() = redis.scanAsFlow(o)", [])):
            with self.subTest("kotlin " + label):
                self.assertEqual(self.kotlin(body, "private val redis: ReactiveStringRedisTemplate"), expected)

    def test_transaction_of_the_method(self):
        lock = [("REDIS-03", "medium")]
        write = "o.opsForValue().setIfAbsent(k, v); "
        for label, body, expected in (
                ("multi in another method", "void a() { redis.multi(); redis.exec(); }\n void b() { redis.opsForValue().setIfAbsent(k, v); redis.expire(k, ttl); }", lock),
                ("multi in the method after", "void b() { redis.opsForValue().setIfAbsent(k, v); redis.expire(k, ttl); } void a() { redis.multi(); }", lock),
                ("multi without an expire", "void a(RedisOperations<String, String> o) { o.multi(); " + write + "o.exec(); }", lock),
                ("session", "void a() { redis.execute(new SessionCallback<Object>() { public Object execute(RedisOperations o) { "
                            "o.multi(); " + write + "o.expire(k, ttl); return o.exec(); } }); }", [])):
            with self.subTest(label):
                self.assertEqual(self.redis(body), expected)

    def test_comma_inside_generics(self):
        for body, expected in (("setIfAbsent(k, new HashMap<String, Long>())", [("REDIS-03", "medium")]), ("setIfAbsent(k, Map.<String, List<Long>>of())", [("REDIS-03", "medium")]),
                               ("setIfAbsent(k, new HashMap<String, Long>(), ttl)", []), ("set(k, new HashMap<String, Long>())", [("REDIS-02", "low")]),
                               ("set(k, a < B, c)", [])):
            with self.subTest(body):
                self.assertEqual(self.redis("void a() { redis.opsForValue().%s; }" % body), expected)

    def test_keys_of_one_node(self):
        self.assertEqual(self.redis("void a(RedisClusterConnection c) { c.keys(node, p); }"), [])

    def test_redis_time_is_linear(self):
        cases = lambda n: (("calls", "redis.keys(" * n), ("nested", "redis.keys(" * n + ")" * n), ("dots", "redis." * n), ("spaces", "redis" + " " * n * 4 + "x"),
                           ("generic", "Map<" * n), ("generic with names", "Map<A, " * n), ("words", "A a " * n), ("chain", "redis" + ".keys(a)" * n),
                           ("braces", "{" * n), ("mixed", "({[" * n), ("lambda", "(a) -> " * n), ("quote", "redis.keys(\"" + "a" * n * 4),
                           ("sets", "void a() { redis.opsForValue().set(\"a\" + b, c); redis.expire(\"d\" + b, e); }\n" * (n // 8)),
                           ("keys", "".join("void a() { redis.opsForValue().set(\"a%d:\" + b, c); redis.expire(\"b%d:\" + b, e); }\n" % (i, i) for i in range(n // 2))))  # noqa: E731

        def run(case: int, n: int) -> Callable[[], object]:
            scanner = scan_risks.Scanner(self.tmp)
            scanner.stores = stores.Stores(["redis"], "")
            text = "class Dao { StringRedisTemplate redis; " + cases(n)[case][1] + " }"
            scanner.sources = [scan_risks.SourceFile("Dao.java", "Dao.java", text, False, scan_risks.mask_source(text))]
            scanner.clean = {"Dao.java": scan_risks.without_comments(text)}
            return lambda: rules_redis.find(scanner)
        for case, (label, _) in enumerate(cases(1)):
            with self.subTest(label):
                self.assertLinear(lambda n: run(case, n), 2000)


class TestElastic(Fixture):
    IMPORTS = "import co.elastic.clients.elasticsearch.*; import org.springframework.data.elasticsearch.annotations.*;\n"
    TEXT = "@Field(type = FieldType.Text) private String status;"

    def setUp(self):
        super().setUp()
        self.document(self.TEXT)

    def document(self, fields: str, name: str = "Product", folder: str = "", notes: str = "") -> None:
        self.java(folder + name + ".java", self.IMPORTS + '%s @Document(indexName = "p") class %s { %s }' % (notes, name, fields))

    def repository(self, body: str = "", parent: str = "ElasticsearchRepository") -> None:
        self.java("ProductRepository.java", "interface ProductRepository extends %s<Product, String> { %s }" % (parent, body))

    def elastic(self, body: str, fields: str = "ElasticsearchClient client;", name: str = "Search.java") -> List[Tuple[str, str]]:
        """(rule, severity) of what the scan finds with this class added."""
        shape = "class Search(%s) {\n%s\n}" if name.endswith(".kt") else "class Search {\n%s\n%s\n}"
        self.java(name, self.IMPORTS + shape % (fields, body))
        return self.hits()

    def kotlin(self, body: str, fields: str = "private val client: ElasticsearchClient") -> List[Tuple[str, str]]:
        return self.elastic(body, fields, "Search.kt")

    def hits(self) -> List[Tuple[str, str]]:
        return sorted((f.id[-5:], f.severity) for f in self.found() if f.id.startswith("RES-ES"))

    def test_leading_wildcard(self):
        fires, silent = [("ES-01", "medium")], []
        for label, query, expected in (
                ("concatenation", 'q.wildcard(w -> w.field("name").value("*" + x))', fires),
                ("wildcard()", 'q.wildcard(w -> w.field("name").wildcard("*abc*"))', fires),
                ("question mark", 'q.wildcard(w -> w.field("name").value("?bc"))', fires),
                ("format", 'q.wildcard(w -> w.field("name").value(String.format("*%s*", x)))', fires),
                ("query string", 'q.queryString(s -> s.query("*abc"))', fires),
                ("criteria", 'Criteria.where("name").contains(x)', fires),
                ("new criteria", 'new Criteria("status").is(y).and("name").endsWith(x)', fires),
                ("at the end", 'q.wildcard(w -> w.field("name").value("abc*"))', silent),
                ("variable", 'q.wildcard(w -> w.field("name").value(x))', silent),
                ("variable first", 'q.wildcard(w -> w.field("name").value(x + "*"))', silent),
                ("everything", 'q.queryString(s -> s.query("*"))', silent),
                ("everything and a filter", 'q.queryString(s -> s.query("*:* AND NOT status:deleted"))', silent),
                ("everything and an operator", 'q.queryString(s -> s.query("* AND NOT status:deleted"))', silent),
                ("everything and a variable", 'q.queryString(s -> s.query("*:*" + filters))', silent),
                ("everything in all fields", 'q.queryString(s -> s.query("*:*"))', silent),
                ("any value", 'q.wildcard(w -> w.field("name").value("*"))', silent),
                ("criteria at the start", 'Criteria.where("name").startsWith(x)', silent),
                ("other contains", 'names.contains(x)', silent),
                ("comment", 'x /* q.wildcard(w -> w.value("*a")) */', silent)):
            with self.subTest(label):
                self.assertEqual(self.elastic("void a() { b(%s); }" % query), expected)
        self.java("Search.java", "class Search { }")
        self.assertEqual(self.kotlin('fun a() { q.wildcard { it.field("name").value("*$x") } }'), fires)
        self.assertEqual(self.kotlin('fun a() { q.wildcard { it.field("name").value("$x*") } }'), silent)

    def test_leading_wildcard_in_a_derived_method(self):
        fires, silent = [("ES-01", "medium")], []
        for method, expected in (("findByNameContaining", fires), ("findByNameEndingWith", fires), ("countByStatusAndNameContainsIgnoreCase", fires),
                                 ("findByNameIsContainingOrderByIdAsc", fires), ("findByNameStartingWith", silent), ("findByNameLike", silent),
                                 ("findByNameNotContaining", silent), ("findByName", silent), ("findByCodeContaining", silent)):
            with self.subTest(method):
                self.document("String name; @Field(type = FieldType.Wildcard) String code;")
                self.repository("List<Product> %s(String x);" % method)
                self.assertEqual(self.hits(), expected)
        self.repository('@Query("{}") List<Product> findByNameContaining(String x);')
        self.assertEqual(self.hits(), silent)
        self.repository("List<Product> findByNameContaining(String x);", "JpaRepository")
        self.assertEqual(self.hits(), silent)
        self.repository()
        self.java("K.kt", "interface K : ElasticsearchRepository<Product, String> { fun findByNameContaining(x: String): List<Product> }")
        self.assertEqual(self.hits(), fires)

    def test_field_made_for_wildcards(self):
        multi = "@MultiField(mainField = @Field(type = FieldType.Text), otherFields = { @InnerField(suffix = \"wc\", type = FieldType.Wildcard) }) String name;"
        for label, fields, query in (
                ("field", "@Field(type = FieldType.Wildcard) String name;", 'q.wildcard(w -> w.field("name").value("*" + x))'),
                ("subfield", multi, 'q.wildcard(w -> w.field("name.wc").value("*" + x))'),
                ("subfield in criteria", multi, 'Criteria.where("name.wc").contains(x)'),
                ("property in criteria", '@Field(name = "st", type = FieldType.Wildcard) String name;', 'Criteria.where("name").contains(x)'),
                ("default field", "@Field(type = FieldType.Wildcard) String name;", 'q.queryString(s -> s.defaultField("name").query("*" + x))'),
                ("list of fields", "@Field(type = FieldType.Wildcard) String name;", 'q.queryString(s -> s.fields(List.of("name")).query("*" + x))')):
            with self.subTest(label):
                self.document(fields)
                self.assertEqual(self.elastic("void a() { b(%s); }" % query), [])
                self.document(fields.replace("Wildcard", "Keyword"))
                self.assertEqual(self.elastic("void a() { b(%s); }" % query), [("ES-01", "medium")])

    def test_criteria_of_another_store(self):
        self.java("Search.java", "import org.elasticsearch.client.X; class Search { void a() { b(Criteria.where(\"name\").contains(x)); } }")
        self.assertEqual(self.hits(), [])

    def test_document_in_a_record(self):
        term = 'void a() { client.search(s -> s.query(q -> q.term(t -> t.field("status").value(x))), Product.class); }'
        for params in ("@Id String id, @Field(type = FieldType.%s) String status", "@Field(type = FieldType.%s) String status, String z"):
            for kind, expected in (("Text", [("ES-02", "medium")]), ("Keyword", [])):
                with self.subTest(params % kind):
                    self.java("Product.java", self.IMPORTS + '@Document(indexName = "p") record Product(%s) { }' % (params % kind))
                    self.assertEqual(self.elastic(term), expected)
        self.java("Search.java", "class Search { }")
        self.java("Product.java", self.IMPORTS + '@Document(indexName = "p") record Product(@Id String id, @Field(type = FieldType.Wildcard) String code) { }')
        self.repository("List<Product> findByCodeContaining(String x);")
        self.assertEqual(self.hits(), [])

    def test_method_with_a_body_derives_no_query(self):
        self.repository("default List<Product> findByNameContaining(String x) { return findByNameEndingWith(x); }")
        self.assertEqual(self.hits(), [])
        self.repository()
        for body in ("= search(x)", "{ return search(x) }"):
            self.java("K.kt", "interface K : ElasticsearchRepository<Product, String> { fun findByNameContaining(x: String): List<Product> %s }" % body)
            self.assertEqual(self.hits(), [])

    def test_exact_filter_on_text(self):
        fires, silent = [("ES-02", "medium")], []
        search = "void a() { client.search(s -> s.%s, Product.class); }"
        term, sort = search % 'query(q -> q.term(t -> t.field("status").value(x)))', search % 'sort(o -> o.field(f -> f.field("status")))'
        text, multi = "@Field(type = FieldType.Text%s) String status;", "@MultiField(mainField = @Field(type = FieldType.Text), otherFields = " \
            '{ @InnerField(suffix = "keyword", type = FieldType.Keyword) }) String status;'
        for label, fields, body, expected in (
                ("term", self.TEXT, term, fires),
                ("terms", self.TEXT, search % 'query(q -> q.terms(t -> t.field("status").terms(v)))', fires),
                ("sort", self.TEXT, sort, fires),
                ("Sort.by", self.TEXT, 'void a() { NativeQuery.builder().withSort(Sort.by("status")); operations.search(q, Product.class); }', fires),
                ("sort of a native query", self.TEXT, 'void a() { NativeQuery.builder().withSort(s -> s.field(f -> f.field("status"))); operations.search(q, Product.class); }', fires),
                ("Sort.by has the property", '@Field(name = "st", type = FieldType.Text) String status;',
                 'void a() { NativeQuery.builder().withSort(Sort.by("status")); operations.search(q, Product.class); }', fires),
                ("text subfield", multi.replace("FieldType.Keyword", "FieldType.Text"), term.replace("status", "status.keyword"), fires),
                ("stored name", '@Field(name = "st", type = FieldType.Text) String status;', term.replace("status", "st"), fires),
                ("main field", multi, term, fires),
                ("static import", "@Field(type = Text) @Nullable private Map<String, String> status = null;", term, fires),
                ("property that has another name", '@Field(name = "st", type = FieldType.Text) String status;', term, silent),
                ("subfield", multi, term.replace("status", "status.keyword"), silent),
                ("keyword", "@Field(type = FieldType.Keyword) String status;", term, silent),
                ("no annotation", "String status;", term, silent),
                ("no type", "@Field String status;", term, silent),
                ("auto", "@Field(type = FieldType.Auto) String status;", term, silent),
                ("fielddata", text % ", fielddata = true", sort, silent),
                ("keyword analyzer", text % ', analyzer = "keyword"', term, silent),
                ("inner class", "class Item { %s } Item item;" % self.TEXT, term, silent),
                ("match", self.TEXT, term.replace(".term(", ".match("), silent),
                ("another class in the call", self.TEXT, term.replace("Product.class", "Map.class") + " Product p;", silent)):
            with self.subTest(label):
                self.document(fields)
                self.assertEqual(self.elastic(body), expected)
        self.document(self.TEXT, notes='@Mapping(mappingPath = "p.json")')
        self.assertEqual(self.elastic(term), silent)
        self.java("Search.java", "class Search { }")
        self.java("Product.java", "")
        kotlin = 'fun a() { client.search({ s -> s.query { q -> q.term { it.field("status").value(x) } } }, Product::class.java) }'
        for kind, expected in (("Text", fires), ("Keyword", silent)):
            self.java("Product.kt", self.IMPORTS + '@Document(indexName = "p")\ndata class Product(@field:Field(type = FieldType.%s) val status: String)' % kind)
            self.assertEqual(self.kotlin(kotlin), expected)

    def test_query_built_in_a_helper(self):
        """It names no class: the document of the file, when there can be no other."""
        helper = 'Query q() { return NativeQuery.builder().withQuery(q -> q.term(t -> t.field("status").value(x))).build(); } '
        find = "void a() { operations.search(q(), %s.class); } "
        log = "Logger log = LoggerFactory.getLogger(Search.class); "
        self.assertEqual(self.elastic(log + helper + find % "Product"), [("ES-02", "medium")])
        self.assertEqual(self.elastic(helper + find % "Product" + find % "OrderView"), [])
        self.document("@Id String id;", "Order")
        self.assertEqual(self.elastic(helper + find % "Product" + "Order last;"), [])
        self.assertEqual(self.elastic(helper), [])
        both = 'void a() { client.search(s -> s.query(q -> q.term(t -> t.field("status").value(x))), Product.class); b(Order.class); }'
        self.assertEqual(self.elastic(both), [])
        self.java("Search.java", "class Search { }")
        self.assertEqual(self.kotlin('fun a() { operations.search<View>(q.term { it.field("status") }) }\n fun b(p: Product) { }'), [])

    def test_sort_by_a_text_field_in_a_repository(self):
        fires, silent = [("ES-02", "medium")], []
        self.document(self.TEXT + "@Field(type = FieldType.Keyword) String description;")
        for method, expected in (("findAllByOrderByStatusAsc", fires), ("findByIdOrderByDescriptionDescStatusAsc", fires),
                                 ("findByIdOrderByDescriptionDesc", silent), ("findByStatus", silent)):
            with self.subTest(method):
                self.repository("List<Product> %s(String x);" % method)
                self.assertEqual(self.hits(), expected)
        self.repository()
        self.assertEqual(self.elastic('void a() { repo.findAll(Sort.by("status")); }', "ProductRepository repo;"), fires)
        self.assertEqual(self.elastic('void a() { repo.findAll(PageRequest.of(0, 9, Sort.by(Sort.Order.desc("description")))); }', "ProductRepository repo;"), silent)
        self.assertEqual(self.elastic('void a() { repo.findAll(Sort.by("status")); }', "CustomerRepository repo; Product p;"), silent)

    def test_same_names_in_two_packages(self):
        """The document and the repository of the file, not another one with the name."""
        self.clear()
        self.java("a/Product.java", "package a; " + self.IMPORTS + '@Document(indexName = "p") class Product { %s }' % self.TEXT)
        self.java("b/Product.java", "package b; " + self.IMPORTS + '@Document(indexName = "q") class Product { @Field(type = FieldType.Keyword) String status; }')
        self.java("a/Items.java", "package a; interface Items extends ElasticsearchRepository<Product, String> { }")
        self.java("b/Items.java", "package b; interface Items extends JpaRepository<Product, String> { }")
        search = "package %s; " + self.IMPORTS + "class S { Items items; ElasticsearchClient c; void a() { items.save(p); " \
            'c.search(s -> s.query(q -> q.term(t -> t.field("status").value(x))), Product.class); } }'
        self.java("b/S.java", search % "b")
        self.assertEqual(self.hits(), [])
        self.java("a/S.java", search % "a")
        self.assertEqual(self.hits(), [("ES-02", "medium"), ("ES-03", "low")])

    def test_forced_refresh(self):
        fires, silent = [("ES-03", "medium")], []
        for label, body, expected in (
                ("policy", "RefreshPolicy refreshPolicy() { return RefreshPolicy.IMMEDIATE; }", fires),
                ("request", "void a() { client.index(i -> i.index(n).refresh(Refresh.True)); }", fires),
                ("wait", "RefreshPolicy refreshPolicy() { return RefreshPolicy.WAIT_UNTIL; }", silent),
                ("none", "RefreshPolicy refreshPolicy() { return RefreshPolicy.NONE; }", silent),
                ("wait in a request", "void a() { client.index(i -> i.index(n).refresh(Refresh.WaitFor)); }", silent),
                ("equals", "boolean a() { return policy.equals(RefreshPolicy.IMMEDIATE); }", silent),
                ("compared first", "boolean a() { return RefreshPolicy.IMMEDIATE == policy; }", silent),
                ("case", "void a() { switch (p) { case RefreshPolicy.IMMEDIATE: b(); } }", silent),
                ("comparison", "boolean a() { return policy == RefreshPolicy.IMMEDIATE; }", silent),
                ("comment", "// RefreshPolicy.IMMEDIATE", silent)):
            with self.subTest(label):
                self.assertEqual(self.elastic(body), expected)
        self.java("Search.java", "class Search { }")
        self.assertEqual(self.kotlin("fun a() = when (p) { RefreshPolicy.IMMEDIATE -> 1 else -> 2 }"), silent)
        self.assertEqual(self.kotlin("override fun refreshPolicy() = RefreshPolicy.IMMEDIATE"), fires)
        self.java("Search.kt", "import org.springframework.data.elasticsearch.core.RefreshPolicy.IMMEDIATE\nclass Search")
        self.java("Search.java", "import static org.springframework.data.elasticsearch.core.RefreshPolicy.IMMEDIATE;\nclass Search { }")
        self.assertEqual(self.hits(), silent)
        self.assertEqual(self.kotlin("override fun refreshPolicy() = RefreshPolicy.NONE"), silent)

    def test_implicit_refresh(self):
        fires, repo = [("ES-03", "low")], "ProductRepository repo;"
        self.repository()
        saves = "void a() { repo.save(p); } void b() { this.repo.saveAll(all); all.forEach(repo::save); }"
        self.assertEqual(self.elastic(saves, repo), fires)
        message = next(f.message for f in self.found() if f.id == "RES-ES-03")
        self.assertIn("2 more", message.split(" — ", 1)[1])
        self.assertNotIn("more", message.split(" — ")[0])
        self.elastic("void a() { repo.save(p); }", repo)
        self.assertNotIn("more", next(f.message for f in self.found() if f.id == "RES-ES-03"))
        for label, body, fields in (
                ("policy", saves + "void c(ElasticsearchTemplate t) { t.setRefreshPolicy(RefreshPolicy.NONE); }", repo),
                ("configuration", saves + "RefreshPolicy refreshPolicy() { return RefreshPolicy.WAIT_UNTIL; }", repo),
                ("in the call", "void a() { repo.save(p, policy); }", repo),
                ("another type", "void a() { repo.save(p); }", "OrderRepository repo;"),
                ("read", "void a() { repo.findAll(); }", repo)):
            with self.subTest(label):
                self.assertEqual(self.elastic(body, fields), [])
        self.java("Search.java", "class Search { }")
        self.assertEqual(self.kotlin("fun a() { repo.save(p) }", "private val repo: ProductRepository"), fires)
        self.assertEqual(self.kotlin("fun a() { repo.save(p, RefreshPolicy.NONE) }", "private val repo: ProductRepository"), [])

    def test_reactive_repository_does_not_refresh(self):
        """The template Spring Boot creates for it has RefreshPolicy.NONE."""
        self.repository(parent="ReactiveElasticsearchRepository")
        save = "Mono<Product> a() { return repo.save(p); }", "ProductRepository repo;"
        self.assertEqual(self.elastic(*save), [])
        self.repository(parent="BaseRepository")
        for kind, expected in (("Reactive", []), ("", [("ES-03", "low")])):
            self.java("BaseRepository.java", "interface BaseRepository<T, ID> extends %sElasticsearchRepository<T, ID> { }" % kind)
            self.assertEqual(self.elastic(*save), expected)

    def test_bulk_errors(self):
        fires, silent = [("ES-04", "high")], []
        for label, body, expected in (
                ("discarded", "void a() { client.bulk(r); }", fires),
                ("builder", "void a() { if (some) client.bulk(b -> b.operations(all)); }", fires),
                ("lambda with a block", "void a() { pool.submit(() -> { this.client.bulk(r); }); }", fires),
                ("variable", "void a() throws IOException { var x = client.bulk(r); }", fires),
                ("only the time", "void a() { BulkResponse x = client.bulk(r); log.info(\"{}\", x.took()); }", fires),
                ("only its text", "void a() { BulkResponse x = client.bulk(r); log.info(x.toString()); }", fires),
                ("for each", "void a() { parts.forEach(p -> client.bulk(p)); }", fires),
                ("method reference", "void a() { BulkResponse x = client.bulk(r); check(x::errors); }", silent),
                ("yield", "void a() { var z = switch (k) { default: { var x = client.bulk(r); yield x; } }; }", silent),
                ("read in another method", "void a() { var x = client.bulk(r); } void b(BulkResponse x) { x.errors(); }", fires),
                ("errors", "void a() { var x = client.bulk(r); if (x.errors()) { fail(); } }", silent),
                ("errors at once", "void a() { if (client.bulk(r).errors()) { fail(); } }", silent),
                ("items", "void a() { BulkResponse x = client.bulk(r); x.items().forEach(this::check); }", silent),
                ("declared before", "void a() { BulkResponse x; x = client.bulk(r); check(x); }", silent),
                ("assigned inside the condition", "void a() { BulkResponse x; if ((x = client.bulk(r)).errors()) { fail(); } }", silent),
                ("field", "BulkResponse last; void a() { last = client.bulk(r); }", silent),
                ("returned", "BulkResponse a() { return client.bulk(r); }", silent),
                ("returned later", "BulkResponse a() { var x = client.bulk(r); return x; }", silent),
                ("argument", "void a() { check(client.bulk(r)); }", silent),
                ("lambda", "void a() { retry(() -> client.bulk(r)); }", silent),
                ("cast", "void a() { x = (BulkResponse) client.bulk(r); }", silent),
                ("comment", "void a() { /* client.bulk(r); */ }", silent)):
            with self.subTest(label):
                self.assertEqual(self.elastic(body), expected)
        for label, fields, body, expected in (
                ("async", "ElasticsearchAsyncClient client;", "void a() { client.bulk(r); }", fires),
                ("opensearch and elasticsearch", "OpenSearchClient client;", "void a() { client.bulk(r); }", fires),
                ("async waited for", "ElasticsearchAsyncClient client;", "void a() { client.bulk(r).join(); }", fires),
                ("async waited for and read", "ElasticsearchAsyncClient client;", "void a() { var x = client.bulk(r).get(); check(x); }", silent),
                ("async handled", "ElasticsearchAsyncClient client;", "void a() { client.bulk(r).whenComplete((x, e) -> check(x)); }", silent),
                ("async handled later", "ElasticsearchAsyncClient client;", "void a() { var f = client.bulk(r); f.thenAccept(this::check); }", silent),
                ("operations", "ElasticsearchOperations client;", "void a() { client.bulkIndex(q, Product.class); }", silent),
                ("ingester", "BulkIngester<Void> client;", "void a() { client.add(o); client.bulk(r); }", silent),
                ("service of the project", "CatalogService client;", "void a() { client.bulk(r); }", silent),
                ("two types", "ElasticsearchClient client;", "void a(CatalogService client) { client.bulk(r); }", silent)):
            with self.subTest(label):
                self.assertEqual(self.elastic(body, fields), expected)

    def test_bulk_errors_in_kotlin(self):
        fires, silent = [("ES-04", "high")], []
        self.java("Search.java", "class Search { }")
        for label, body, expected in (
                ("discarded", "fun a() {\n client.bulk(r)\n log.info(\"done\")\n}", fires),
                ("last of the function", "fun a(r: BulkRequest) { client.bulk(r) }", fires),
                ("inside an if", "fun a() {\n if (some) {\n client.bulk(r)\n }\n}", fires),
                ("inside a for", "fun sendAll(all: List<BulkRequest>, log: Logger) {\n for (r in all) {\n client.bulk(r)\n }\n}", fires),
                ("variable", "fun a() {\n val x = client.bulk(r)\n log.info(\"done\")\n}", fires),
                ("builder", "fun a() {\n client.bulk { b -> b.operations(all) }\n log.info(\"done\")\n}", fires),
                ("try", "fun a() {\n try {\n client.bulk(r)\n } catch (e: IOException) { log.warn(e) }\n}", fires),
                ("for each", "fun a() { all.forEach { r -> client.bulk(r) } }", fires),
                ("value of a try", "fun a(): Any? = try { client.bulk(r) } catch (e: IOException) { null }", silent),
                ("variable from a try", "fun a() {\n val x = try {\n client.bulk(r)\n } catch (e: IOException) { null }\n check(x)\n}", silent),
                ("short function with a lambda", "suspend fun flush() = withContext(Dispatchers.IO) { client.bulk(build()) }", silent),
                ("short function with a text", "fun send() = timed(\"bulk\") { client.bulk(build()) }", silent),
                ("short function with an if", "fun a() = if (b) { client.bulk(r) } else null", silent),
                ("returned lambda", "fun a() { return retry(3) { client.bulk(r) } }", silent),
                ("value of a when", "fun a() = when (b) {\n 1 -> client.bulk(r)\n else -> null\n}", silent),
                ("read in a text", "fun a() {\n val x = client.bulk(r)\n log.info(\"errors: ${x.errors()}\")\n}", silent),
                ("written in a text", "fun a() {\n val x = client.bulk(r)\n log.info(\"bulk $x\")\n}", silent),
                ("errors", "fun a() {\n val x = client.bulk(r)\n if (x.errors()) fail()\n}", silent),
                ("chain in the next line", "fun a() {\n client.bulk(r)\n  .items().forEach { check(it) }\n}", silent),
                ("expression", "fun a() = client.bulk(r)", silent),
                ("expression in the next line", "fun a() =\n client.bulk(r)\n\n fun b() { }", silent),
                ("value of a lambda", "fun a() { val x = runCatching { client.bulk(r) } }", silent),
                ("value of an if", "fun a() { val x = if (some) { client.bulk(r) } else null }", silent)):
            with self.subTest(label):
                self.assertEqual(self.kotlin(body), expected)

    def test_client_of_the_project_with_the_same_name(self):
        self.java("ElasticsearchClient.java", "class ElasticsearchClient { void bulk(List<String> all) { } }")
        self.assertEqual(self.elastic("void a() { client.bulk(r); }"), [])

    def test_elastic_in_test_code(self):
        for path in ("src/test/java/x/A.java", "src/integrationTest/java/x/A.java", "src/main/java/x/SearchIT.java"):
            with self.subTest(path):
                self.file(path, self.IMPORTS + "class A { ElasticsearchClient client; void a() { client.bulk(r); b(Refresh.True); } }")
                self.assertEqual(self.hits(), [])

    def test_without_elasticsearch(self):
        self.clear()
        self.java("A.java", 'class A { Client client; void a() { client.bulk(r); q.wildcard(w -> w.value("*a")); b(RefreshPolicy.IMMEDIATE); repo.save(p); } }')
        self.assertEqual(self.hits(), [])

    def test_elastic_time_is_linear(self):
        def seconds(code: str) -> float:
            scanner = scan_risks.Scanner(self.tmp)
            scanner.stores = stores.Stores(["elasticsearch"], "")
            text = self.IMPORTS + '@Document(indexName = "p") class Dao { ElasticsearchClient client; ' + code + " }"
            scanner.sources = [scan_risks.SourceFile("Dao.java", "Dao.java", text, False, scan_risks.mask_source(text))]
            scanner.clean = {"Dao.java": scan_risks.without_comments(text)}
            start = time.process_time()          # the tests may run in parallel
            rules_elastic.find(scanner)
            return time.process_time() - start
        n = 4000
        for label, code in (("calls", "client.bulk(" * n), ("nested", "q.term(" * n + ")" * n), ("sorts", "q.sort(a -> " * n), ("spaces", "client" + " " * n * 4 + "x"),
                            ("annotations", "@Field(" * n), ("multi", "@MultiField(mainField = @Field(" * n), ("fields", "@Field(type = FieldType.Text) String a;\n" * n),
                            ("classes", "class A " * n), ("nested classes", "class A { " * n), ("words", "@Field a " * n), ("braces", "{" * n), ("mixed", "({[" * n),
                            ("generic", "@Field Map<" * n), ("one variable", "void a() { " + "var x = client.bulk(r);\n" * n + "}"),
                            ("methods", "void a() { var x = client.bulk(r); q.term(t -> t.field(\"a\")); q.wildcard(w -> w.value(\"*a\")); }\n" * (n // 4))):
            with self.subTest(label):
                self.assertLess(seconds(code), 1.5)


class TestNoSqlEvalAndGaps(Fixture):
    """The eval of the NoSQL stores, and the cases the other classes leave out: Kotlin, and the store absent."""
    EVAL = os.path.join(os.path.dirname(os.path.abspath(scan_risks.__file__)), os.pardir, "evals", "java-audit-mongo-redis-elastic", "files")

    def ids(self) -> List[str]:
        return [f.id for f in self.found()]

    def test_eval_shows_its_failures(self):
        findings, warnings = scan_risks.scan(self.EVAL)
        ids = [f.id for f in findings]
        for rule in ("RES-MONGO-02", "RES-REDIS-03", "RES-ES-04"):
            self.assertEqual(ids.count(rule), 1, rule)
        self.assertNotIn("RES-MONGO-01", ids)
        self.assertEqual([("supplierId" in w, "sku" in w) for w in warnings], [(True, False)])

    def test_dialects_in_kotlin(self):
        code = """@Entity data class T(@Id val id: Long, val email: String)
            interface TRepository : JpaRepository<T, Long> { fun findByEmail(email: String): T? }"""
        query = 'class D(private val jdbc: JdbcTemplate) { fun a(e: Long) = jdbc.query("select * from child where t_id = ?", e) }'
        for dialect, advice, foreign_key in (("mysql", "lock=none", []), ("oracle", "online", ["medium"]), ("postgres", "concurrently", ["low"]),
                                             ("", "without blocking writes", ["low"])):
            with self.subTest(dialect=dialect):
                self.clear()
                self.url(TestDialects.URLS[dialect])
                self.file("db/V1__a.sql", TestDialects.BASE + TestDialects.CHILD)
                self.java("T.kt", code)
                found = [f for f in self.found() if f.id == "RES-DB-03"]
                email = [f for f in found if "t (email)" in f.message]
                self.assertEqual([(f.severity, advice in f.fix) for f in email], [("medium", True)])
                self.assertEqual([f.severity for f in found if f.message.startswith("foreign key")], foreign_key)
                self.java("D.kt", query)          # MySQL has the index of the foreign key
                self.assertEqual([f.file[-4:] for f in self.found() if f.id == "RES-DB-03" and "child (t_id)" in f.message],
                                 [] if dialect == "mysql" else ["D.kt"])

    def test_sql_rules_without_a_relational_database(self):
        self.mongodb("db.t.createIndex({ email: 1 })")
        self.java("T.kt", TestMongo.IMPORTS + """@Document("t") data class T(@Id val id: String, val email: String)
            interface TRepository : MongoRepository<T, String> { fun findByEmail(email: String): T? }""")
        self.assertEqual(self.stores().names, ["mongodb"])
        self.assertEqual([i for i in self.ids() if i.startswith("RES-DB")] + self.warnings(), [])

    def test_mongodb_timeout_in_kotlin(self):
        for call, expected in (("it.applyToSocketSettings { s -> s.readTimeout(2, TimeUnit.SECONDS) }", 0),
                               ("it.applyToSocketSettings { s -> s.connectTimeout(2, TimeUnit.SECONDS) }", 1)):
            with self.subTest(call=call):
                self.clear()
                self.conf("spring.data.mongodb.uri=mongodb://h/db\n", "application.properties")
                self.java("Conf.kt", "import com.mongodb.MongoClientSettings\nclass Conf {\n"
                                     "  @Bean fun c() = MongoClientSettingsBuilderCustomizer { %s }\n}" % call)
                self.assertEqual(self.ids().count("RES-MONGO-03"), expected)

    def test_stores_absent(self):
        """Code with the same names, in a service that has none of the three stores."""
        self.url("jdbc:postgresql://h/x")
        self.java("Order.java", """@Entity class Order { @Id Long id; @Indexed String email; @Field(type = FieldType.Text) String status; }
            interface OrderRepository extends JpaRepository<Order, Long> { List<Order> findByEmailContaining(String e); }""")
        self.java("Dao.java", """class Dao { Registry registry; Client client; OrderRepository repo;
            void a() { registry.keys("*"); registry.flushAll(); registry.opsForValue().set(k, v); registry.opsForValue().setIfAbsent(k, v); }
            @Cacheable("orders") Order b(long id) { return template.findOne(query(where("email").is(x)), Order.class); }
            void c() { client.search(s -> s.query(q -> q.term(t -> t.field("status").value(x))), Order.class); client.bulk(r);
                       q.wildcard(w -> w.value("*a")); index(Refresh.True); repo.save(order); } }""")
        self.assertEqual(self.stores().names, ["postgres"])
        self.assertEqual([i for i in self.ids() if re.match("RES-(MONGO|REDIS|ES)-", i)], [])


if __name__ == "__main__":
    unittest.main()
