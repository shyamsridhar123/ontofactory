"""The SQL catalog adapter (SPEC section 2.5): `ontofactory catalog dump` and the build's reading of committed catalog
snapshots. The build never reads a live database. The Cedar Ridge fixture (section 6.3) is the proof target."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory import adapters
from ontofactory.adapters import sql
from ontofactory.cli import main
from ontofactory.config import from_dict
from ontofactory.ontology import Ontology, build_ontology
from ontofactory.ontology.build import Code, Emit

CEDAR = Path(__file__).parent / "fixtures" / "cedar_ridge"
CATALOG = ".ontofactory/catalog/cedar_ridge.json"
TABLES = ("CUST_MSTR", "CUST_X", "EMP", "ITEM", "ORD_HDR", "ORD_LN", "ORD_PROMO", "PROMO")

SHOP = """
CREATE TABLE customer (id INTEGER PRIMARY KEY, code VARCHAR(8) NOT NULL UNIQUE, born DATE, vip BOOLEAN,
                       credit MONEY, prefs JSON, note TEXT, score REAL DEFAULT 0);
CREATE TABLE sale (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customer (id) ON DELETE CASCADE,
                   total NUMERIC(10,2) NOT NULL DEFAULT 0, placed TIMESTAMP);
CREATE TABLE sale_line (sale_id INTEGER NOT NULL, line INTEGER NOT NULL, sku TEXT, PRIMARY KEY (sale_id, line),
                        FOREIGN KEY (sale_id) REFERENCES sale (id));
CREATE UNIQUE INDEX sale_line_sku ON sale_line (sku);
CREATE VIEW big_sale AS SELECT id, total FROM sale WHERE total > 1000;
CREATE TRIGGER sale_bi BEFORE INSERT ON sale BEGIN SELECT 1; END;
CREATE TRIGGER sale_au AFTER UPDATE OF total ON sale BEGIN SELECT 1; END;
CREATE TRIGGER sale_ad DELETE ON sale BEGIN SELECT 1; END;
INSERT INTO customer VALUES (1, 'ZEPHYRA9', '1990-01-01', 1, 12.5, '{}', 'a secret note', 3.25);
"""


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    path = tmp_path_factory.mktemp("shop") / "shop.sqlite"
    con = sqlite3.connect(path)
    con.executescript(SHOP)
    con.commit()
    con.close()
    return path


@pytest.fixture(scope="module")
def cedar_db(tmp_path_factory):
    out = tmp_path_factory.mktemp("cedar") / "cedar_ridge.sqlite"
    subprocess.run([sys.executable, "-I", str(CEDAR / "make_db.py"), str(out)], check=True)
    return out


def table(catalog, name):
    return next(t for s in catalog["schemas"] for t in s["tables"] if t["name"] == name)


def test_a_sqlite_dump_reads_tables_views_keys_and_triggers_and_no_row(shop):
    catalog = sql.dump(f"sqlite:{shop.as_posix()}")
    assert (catalog["format"], catalog["dialect"]) == (1, "sqlite")
    assert catalog["server_version"] == sqlite3.sqlite_version
    assert [s["name"] for s in catalog["schemas"]] == ["main"]
    assert [t["name"] for t in catalog["schemas"][0]["tables"]] == ["big_sale", "customer", "sale", "sale_line"]
    customer = table(catalog, "customer")
    assert customer["type"] == "table" and customer["primary_key"] == ["id"] and customer["unique_keys"] == [["code"]]
    assert customer["columns"][1] == {"name": "code", "position": 2, "type": "VARCHAR(8)", "not_null": True}
    assert customer["columns"][-1] == {"name": "score", "position": 8, "type": "REAL", "not_null": False,
                                       "default": "0"}
    assert table(catalog, "sale")["foreign_keys"] == [{
        "columns": ["customer_id"], "on_delete": "CASCADE", "on_update": "NO ACTION",
        "references": {"columns": ["id"], "schema": "main", "table": "customer"}}]
    assert table(catalog, "sale")["triggers"] == [
        {"event": "DELETE", "name": "sale_ad", "routine": "main.sale_ad", "timing": "BEFORE"},
        {"event": "UPDATE", "name": "sale_au", "routine": "main.sale_au", "timing": "AFTER"},
        {"event": "INSERT", "name": "sale_bi", "routine": "main.sale_bi", "timing": "BEFORE"}]
    line = table(catalog, "sale_line")
    assert line["primary_key"] == ["sale_id", "line"] and line["unique_keys"] == [["sku"]]
    view = table(catalog, "big_sale")
    assert view["type"] == "view" and [c["name"] for c in view["columns"]] == ["id", "total"]
    text = sql.catalog_text(catalog)
    assert text.endswith("}\n") and json.loads(text) == catalog
    assert "ZEPHYRA9" not in text and "secret" not in text and "1990" not in text  # no row value
    assert [t["name"] for t in sql.dump(f"sqlite:{shop.as_posix()}", ["sale*"])["schemas"][0]["tables"]] == [
        "sale", "sale_line"]


def test_a_dump_opens_the_database_read_only(shop, tmp_path):
    before = shop.read_bytes()
    sql.dump(f"sqlite:{shop.as_posix()}")
    assert shop.read_bytes() == before
    with pytest.raises(ValueError, match="no SQLite database"):
        sql.dump(f"sqlite:{(tmp_path / 'missing.sqlite').as_posix()}")
    assert not (tmp_path / "missing.sqlite").exists()
    with pytest.raises(ValueError, match="DSN"):
        sql.dump("postgres://somewhere/db")


def test_declared_types_map_to_semtypes_and_join_families():
    assert [sql.kind(t) for t in ("MONEY", "NUMERIC(12,2)", "integer", "bigint", "double precision", "REAL")] == [
        "money", "number", "number", "number", "number", "number"]
    assert [sql.kind(t) for t in ("DATE", "timestamp without time zone", "time", "datetime")] == ["temporal"] * 4
    assert [sql.kind(t) for t in ("BOOLEAN", "bool", "jsonb", "JSON", "BLOB", "bytea")] == [
        "boolean", "boolean", "other", "other", "other", "other"]
    assert [sql.kind(t) for t in ("VARCHAR(8)", "character varying(40)", "CHAR(3)", "TEXT", "uuid", "")] == [
        "text"] * 6
    assert sql.compatible("INTEGER", "NUMERIC(12,2)") and sql.compatible("VARCHAR(8)", "TEXT")
    assert not sql.compatible("INTEGER", "TEXT") and not sql.compatible("DATE", "TEXT")


def build_shop(root, catalog, **settings):
    (root / ".ontofactory" / "catalog").mkdir(parents=True, exist_ok=True)
    (root / ".ontofactory" / "catalog" / "shop.json").write_text(sql.catalog_text(catalog), encoding="utf-8",
                                                                  newline="\n")
    return build_ontology({"adapters": ["sql"]}, root=root, catalogs=[".ontofactory/catalog/shop.json"], **settings)


def test_the_build_reads_tables_columns_keys_and_triggers_as_the_neutral_ontology(shop, tmp_path):
    catalog = sql.dump(f"sqlite:{shop.as_posix()}")
    onto = build_shop(tmp_path, catalog)
    assert onto.validate() == []
    assert onto.meta["adapters"] == {"sql": 1}
    data = (tmp_path / ".ontofactory" / "catalog" / "shop.json").read_bytes()
    assert onto.meta["inputs"] == {".ontofactory/catalog/shop.json": hashlib.sha256(data).hexdigest()}
    sale = onto.get("Entity:sale")
    assert (sale["label"], sale["props"], sale["status"]) == ("sale", {"module": "main", "table": "sale"}, "confirmed")
    assert onto.get("Entity:big_sale")["props"]["table"] == "big_sale"  # a view is an entity too
    props = {f: onto.get(f"Field:{f}")["props"] for f in (
        "customer.id", "customer.code", "customer.born", "customer.vip", "customer.credit", "customer.prefs",
        "customer.note", "customer.score", "sale.customer_id", "sale.total", "sale_line.line")}
    assert {f: p["semtype"] for f, p in props.items()} == {
        "customer.id": "identifier", "customer.code": "identifier", "customer.born": "temporal",
        "customer.vip": "boolean", "customer.credit": "money", "customer.prefs": "other", "customer.note": "text",
        "customer.score": "number", "sale.customer_id": "reference", "sale.total": "number",
        "sale_line.line": "identifier"}
    assert props["sale.total"] == {"entity": "sale", "fieldname": "total", "fieldtype": "NUMERIC(10,2)",
                                   "semtype": "number", "column": "total", "required": True, "default": "0"}
    assert props["sale.customer_id"]["target"] == "customer"
    assert "required" not in props["customer.note"]  # a flag only where the catalog states it
    links = sorted(key for key in onto.edges if key[1] == "linksTo")
    assert links == [("Field:sale.customer_id", "linksTo", "Entity:customer"),
                     ("Field:sale_line.sale_id", "linksTo", "Entity:sale")]
    assert all(onto.edges[key]["status"] == "confirmed" for key in links)
    assert ("Event:sale.before_insert", "on", "Entity:sale") in onto.edges
    assert ("Symbol:sql.main.sale_au", "handles", "Event:sale.after_update") in onto.edges
    assert onto.get("Symbol:sql.main.sale_ad")["props"] == {"kind": "routine", "module": "sql.main"}
    assert onto.get("Event:sale.before_delete")["props"] == {"entity": "sale", "event": "before_delete"}


def test_grants_comments_schemas_and_globs(tmp_path):
    catalog = {"format": 1, "dialect": "postgres", "server_version": "17", "schemas": [
        {"name": "ops", "tables": [{
            "name": "invoice", "type": "table", "comment": "Customer invoices",
            "columns": [{"name": "id", "position": 1, "type": "integer", "not_null": True},
                        {"name": "amount", "position": 2, "type": "money", "not_null": False,
                         "comment": "Billed amount"}],
            "primary_key": ["id"], "unique_keys": [], "foreign_keys": [], "triggers": [],
            "grants": [{"grantee": "billing", "privilege": "INSERT"}, {"grantee": "billing", "privilege": "SELECT"},
                       {"grantee": "audit", "privilege": "SELECT"}, {"grantee": "audit", "privilege": "TRUNCATE"}]}]},
        {"name": "public", "tables": [{
            "name": "note", "type": "table", "columns": [{"name": "body", "position": 1, "type": "text",
                                                           "not_null": False}],
            "primary_key": [], "unique_keys": [], "foreign_keys": [], "triggers": [], "grants": []}]}]}
    onto = build_shop(tmp_path, catalog)
    assert onto.validate() == []
    assert sorted(n["id"] for n in onto.nodes_of("Entity")) == ["Entity:ops.invoice", "Entity:public.note"]
    invoice = onto.get("Entity:ops.invoice")
    assert invoice["props"] == {"module": "ops", "table": "invoice", "description": "Customer invoices"}
    assert onto.get("Field:ops.invoice.amount")["props"]["description"] == "Billed amount"
    assert sorted(key for key in onto.edges if key[0].startswith("Role:")) == [
        ("Role:audit", "canRead", "Entity:ops.invoice"), ("Role:billing", "canRead", "Entity:ops.invoice"),
        ("Role:billing", "canWrite", "Entity:ops.invoice")]
    only = build_shop(tmp_path, catalog, tables=["ops.*"])
    assert [n["id"] for n in only.nodes_of("Entity")] == ["Entity:ops.invoice"]


def test_a_missing_or_broken_catalog_is_a_path_free_warning(tmp_path):
    onto = build_ontology({"adapters": ["sql"]}, root=tmp_path, catalogs=[".ontofactory/catalog/none.json"])
    assert onto.report["warnings"] == ["catalog .ontofactory/catalog/none.json does not exist"]
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    onto = build_ontology({"adapters": ["sql"]}, root=tmp_path, catalogs=["bad.json"])
    assert len(onto.report["warnings"]) == 1 and onto.report["warnings"][0].startswith("bad.json: unreadable catalog")
    assert str(tmp_path) not in onto.report["warnings"][0]


def test_a_table_attaches_to_the_entity_whose_table_prop_names_it_and_reports_drift(tmp_path):
    onto = Ontology()
    emit = Emit(onto, Code([]))
    prov = {"source": "test", "ref": "models.py"}
    emit.entity("shop.Order", prov=prov, label="Order", module="shop", table="shop_order")
    for name, semtype, extra in (("number", "identifier", {}), ("customer", "reference", {"target": "shop.Customer"}),
                                 ("placed", "temporal", {"column": "placed_at"}), ("note", "text", {}),
                                 ("lines", "children", {"target": "shop.Line"})):
        emit.field("shop.Order", name, prov=prov, fieldtype="X", semtype=semtype, **extra)
    catalog = {"format": 1, "dialect": "sqlite", "server_version": "3", "schemas": [{"name": "main", "tables": [{
        "name": "shop_order", "type": "table",
        "columns": [{"name": n, "position": i, "type": "TEXT", "not_null": False}
                    for i, n in enumerate(("number", "customer_id", "placed_at", "legacy_flag"), 1)],
        "primary_key": [], "unique_keys": [], "foreign_keys": [], "grants": [{"grantee": "clerk",
                                                                              "privilege": "UPDATE"}],
        "triggers": [{"name": "t", "timing": "AFTER", "event": "INSERT", "routine": "main.t"}]}]}]}
    path = tmp_path / "c.json"
    path.write_text(sql.catalog_text(catalog), encoding="utf-8")
    sql.ADAPTER.read(emit, {"catalogs": ["c.json"], "tables": []}, tmp_path)
    assert [n["id"] for n in onto.nodes_of("Entity")] == ["Entity:shop.Customer", "Entity:shop.Order"]
    assert ("Role:clerk", "canWrite", "Entity:shop.Order") in onto.edges
    assert ("Event:shop.Order.after_insert", "on", "Entity:shop.Order") in onto.edges
    assert onto.get("Field:shop.Order.legacy_flag") is None
    assert sorted(onto.report["warnings"]) == [
        "drift: column shop_order.legacy_flag has no field on Entity:shop.Order",
        "drift: field Field:shop.Order.note has no column in table shop_order"]


def test_the_sql_adapter_owns_catalogs_and_tables():
    assert adapters.owned_keys()["catalogs"] == ("sql", []) and adapters.owned_keys()["tables"] == ("sql", [])
    config = from_dict({"ontology": {"adapters": ["sql"], "catalogs": ["c.json"], "tables": ["ORD_*"],
                                     "inferred": ["s.json"]}})
    assert config.ontology.settings == {"catalogs": ["c.json"], "tables": ["ORD_*"]}
    assert config.ontology.inferred == ["s.json"]
    assert [a.name for a in adapters.enabled(from_dict({"ontology": {"catalogs": ["c.json"]}}))] == ["sql"]


def test_docker_dsns_run_read_only_selects_through_docker_exec(monkeypatch):
    calls = []
    replies = {
        "postgres": {"version": "17.2", "tables": [{"schema": "public", "name": "t", "type": "table", "comment": None}],
                     "columns": [{"schema": "public", "table": "t", "name": "id", "position": 1, "type": "integer",
                                  "not_null": True, "default": None, "comment": "the key"}],
                     "keys": [{"schema": "public", "table": "t", "name": "t_pkey", "primary": True, "column": "id",
                               "seq": 1}],
                     "foreign_keys": [], "grants": [{"schema": "public", "table": "t", "grantee": "PUBLIC",
                                                     "privilege": "SELECT"}],
                     "triggers": [{"schema": "public", "table": "t", "name": "audit", "type": 2 | 4 | 16,
                                   "routine": "public.log_change"}]},
        "mysql": {"version": "11.8.2-MariaDB", "tables": [{"schema": "shop", "name": "t", "type": "BASE TABLE",
                                                          "comment": ""}],
                  "columns": [{"schema": "shop", "table": "t", "name": "id", "position": 1, "type": "int(11)",
                               "not_null": 1, "default": None, "comment": ""}],
                  "keys": [{"schema": "shop", "table": "t", "name": "PRIMARY", "primary": 1, "column": "id", "seq": 1}],
                  "foreign_keys": [], "grants": [], "triggers": [
                      {"schema": "shop", "table": "t", "name": "t_bi", "timing": "BEFORE", "event": "INSERT"}]},
    }

    def fake(argv, **kwargs):
        calls.append((argv, kwargs.get("env", {})))
        dialect = "postgres" if "psql" in argv else "mysql"
        query = next(name for name in sql.QUERIES[dialect] if sql.QUERIES[dialect][name] == argv[-1])
        return subprocess.CompletedProcess(argv, 0, json.dumps(replies[dialect][query]), "")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("ONTOFACTORY_DB_PASSWORD", "s3cret-pw")
    pg = sql.dump("docker-postgres:pgbox/shop?user=reader")
    argv, env = calls[0]
    assert argv[:2] == ["docker", "exec"] and "pgbox" in argv and "psql" in argv and "reader" in argv
    assert "s3cret-pw" not in " ".join(argv) and env["PGPASSWORD"] == "s3cret-pw"
    assert "default_transaction_read_only=on" in env["PGOPTIONS"]
    assert pg["server_version"] == "17.2" and pg["dialect"] == "postgres"
    t = table(pg, "t")
    assert t["columns"] == [{"name": "id", "position": 1, "type": "integer", "not_null": True, "comment": "the key"}]
    assert t["primary_key"] == ["id"] and t["grants"] == [{"grantee": "PUBLIC", "privilege": "SELECT"}]
    assert t["triggers"] == [{"event": "INSERT", "name": "audit", "routine": "public.log_change", "timing": "BEFORE"},
                             {"event": "UPDATE", "name": "audit", "routine": "public.log_change", "timing": "BEFORE"}]
    calls.clear()
    my = sql.dump("docker-mysql:mybox/shop?user=reader")
    argv, env = calls[0]
    assert "mariadb" in argv or "mysql" in argv
    assert "s3cret-pw" not in " ".join(argv) and env["MYSQL_PWD"] == "s3cret-pw"
    t = table(my, "t")
    assert t["columns"][0]["not_null"] is True and t["primary_key"] == ["id"]
    assert t["triggers"] == [{"event": "INSERT", "name": "t_bi", "routine": "shop.t_bi", "timing": "BEFORE"}]
    for bad in ("docker-postgres:-it/db?user=r", "docker-mysql:box/db", "docker-postgres:box/db?user=-U"):
        with pytest.raises(ValueError):
            sql.dump(bad)


# ---------------------------------------------------------------- Cedar Ridge (section 6.3)
def test_cedar_ridge_has_the_tables_rows_and_planted_joins_of_section_6_3(cedar_db):
    con = sqlite3.connect(f"{cedar_db.as_uri()}?mode=ro", uri=True)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    assert {t: counts[t] for t in ("CUST_MSTR", "ITEM", "ORD_HDR", "ORD_LN", "EMP", "PROMO")} == {
        "CUST_MSTR": 60, "ITEM": 25, "ORD_HDR": 400, "ORD_LN": 1200, "EMP": 8, "PROMO": 10}
    fks = [(t, *row[2:5]) for t in TABLES for row in con.execute(f"PRAGMA foreign_key_list({t})")]
    assert fks == [("ORD_LN", "ORD_HDR", "ORD_NO", "ORD_NO")]
    for table, column, ref, key, distinct in (("ORD_HDR", "CUST_REF", "CUST_MSTR", "CUST_ID", 60),
                                              ("ORD_HDR", "APPR_BY", "EMP", "EMP_ID", 3),
                                              ("ORD_LN", "ITEM_CD", "ITEM", "ITEM_CD", 25),
                                              ("ORD_PROMO", "ORD_NO", "ORD_HDR", "ORD_NO", 90),
                                              ("ORD_PROMO", "PROMO_ID", "PROMO", "PROMO_ID", 4)):
        orphans = con.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} NOT IN (SELECT {key} FROM {ref})")
        assert orphans.fetchone()[0] == 0
        assert con.execute(f"SELECT COUNT(DISTINCT {column}) FROM {table}").fetchone()[0] == distinct
    con.close()


def test_the_committed_cedar_ridge_catalog_is_the_dump_of_the_generated_database(cedar_db, tmp_path):
    repo = tmp_path / "repo"
    code = main(["catalog", "dump", "--repo", str(repo), "--name", "cedar_ridge", "--dsn", f"sqlite:{cedar_db}"])
    assert code == 0
    got, want = (repo / CATALOG).read_bytes(), (CEDAR / "repo" / CATALOG).read_bytes().replace(b"\r\n", b"\n")
    version = json.loads(want)["server_version"]
    assert got.replace(sqlite3.sqlite_version.encode(), b"*") == want.replace(version.encode(), b"*")


def test_the_cedar_ridge_fixture_builds_the_adapters_facts(tmp_path):
    from ontofactory.config import load_config
    from ontofactory.lifecycle.runner import repo_ontology

    repo = CEDAR / "repo"
    config = load_config(repo)
    config.ontology.inferred = []
    onto = repo_ontology(repo, config)[0]
    assert onto.validate() == []
    assert [n["id"] for n in onto.nodes_of("Entity")] == [f"Entity:{t}" for t in TABLES]
    assert [key for key in onto.edges if key[1] == "linksTo"] == [("Field:ORD_LN.ORD_NO", "linksTo", "Entity:ORD_HDR")]
    assert ("Symbol:sql.main.ORD_HDR_BU", "handles", "Event:ORD_HDR.before_update") in onto.edges
    assert onto.get("Field:CUST_MSTR.TAX_ID")["props"]["pii"] == "government_id"
    assert onto.report["warnings"] == ["specs dir specs does not exist"]
