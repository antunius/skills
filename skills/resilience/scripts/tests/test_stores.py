"""Tests for the rules of each data store (standard library only).

    cd skills/resilience && python3 -m unittest discover -s scripts/tests -p test_stores.py -v
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from typing import List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
                               ("spring.elasticsearch.uris=h", ["elasticsearch"])):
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
        self.assertEqual(self.scanner().repo_stores, {"OrderRepository": "relational", "Order2Repository": "mongodb",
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
        self.assertEqual(self.scanner().repo_stores, {"OrderRepository": "relational", "ProductRepository": "elasticsearch",
                                                      "SessionRepository": "redis", "PlainRepository": "relational"})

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


if __name__ == "__main__":
    unittest.main()
