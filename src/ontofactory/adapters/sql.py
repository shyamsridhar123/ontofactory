"""The SQL catalog adapter: the tables and views of committed catalog snapshots, as the neutral ontology (SPEC.md
section 2.5).

An Entity is a table or a view. Its key is the table name, or <schema>.<table> when a catalog has more than one
schema. A Field is a column. Its fieldtype is the declared type. Its semtype is reference for a column of a declared
foreign key, identifier for a primary key column or a one-column unique key, and else the type's kind (kind()). A
declared foreign key links its columns to the table it references. An explicit grant gives a role canRead (SELECT) or
canWrite (INSERT, UPDATE, DELETE). A trigger gives the Event <entity>.<timing>_<event>, handled by the Symbol
sql.<schema>.<routine> of kind routine. A comment becomes a description prop. A table whose name another adapter's
entity holds in its table prop attaches to that entity: its triggers and grants go there, and a column with no field,
or a field with no column, is a drift warning.

The build reads only the JSON snapshots that `ontofactory catalog dump` writes to .ontofactory/catalog/<name>.json,
and never a live database. dump() reads a database through one of three DSN forms, with SELECTs only:

    sqlite:<path>                                  stdlib sqlite3, opened read-only
    docker-postgres:<container>/<db>?user=<role>   psql in the container, through docker exec, in a read-only session
    docker-mysql:<container>/<db>?user=<role>      mariadb or mysql in the container, the same way

A password comes from ONTOFACTORY_DB_PASSWORD. It reaches the container as PGPASSWORD or MYSQL_PWD through docker's
environment, never on a command line. A catalog holds no row, sample value or row count. It records the server version.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import Path

from . import Adapter

CATALOG_DIR = Path(".ontofactory") / "catalog"
PRIVILEGES = {"SELECT": "canRead", "INSERT": "canWrite", "UPDATE": "canWrite", "DELETE": "canWrite"}
# The words of a declared type, in lower case, that give each kind; a type with none of them is text.
KINDS = {
    "money": ("money", "smallmoney"),
    "number": ("int", "integer", "smallint", "bigint", "tinyint", "mediumint", "int2", "int4", "int8", "serial",
               "smallserial", "bigserial", "numeric", "decimal", "dec", "real", "float", "float4", "float8", "double",
               "number"),
    "temporal": ("date", "time", "timestamp", "timestamptz", "timetz", "datetime", "datetime2", "interval", "year"),
    "boolean": ("bool", "boolean"),
    "other": ("json", "jsonb", "blob", "bytea", "binary", "varbinary", "tinyblob", "mediumblob", "longblob"),
}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # a catalog name, a container, a database or a role
DOCKER = re.compile(rf"docker-(postgres|mysql):({NAME.pattern})/({NAME.pattern})\?user=({NAME.pattern})")
TRIGGER = re.compile(r"CREATE\s+(?:TEMP\w*\s+)?TRIGGER\s+(?:IF\s+NOT\s+EXISTS\s+)?"
                     r"(?:\"[^\"]*\"|`[^`]*`|\[[^\]]*]|[\w.]+)\s+"
                     r"(BEFORE|AFTER|INSTEAD\s+OF)?\s*(DELETE|INSERT|UPDATE)\b", re.I)
PG_ACTIONS = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
PG_EVENTS = ((4, "INSERT"), (8, "DELETE"), (16, "UPDATE"), (32, "TRUNCATE"))  # pg_trigger.tgtype bits


class Sql(Adapter):
    name = "sql"
    VERSION = 1
    owns = {"catalogs": [], "tables": []}  # catalog snapshots, repo-relative; globs over <table> or <schema>.<table>

    def read(self, emit, settings: dict[str, list[str]], root: Path) -> None:
        for path in settings["catalogs"]:
            file = root / path
            if not file.is_file():
                emit.warn(f"catalog {path} does not exist")
                continue
            data = file.read_bytes()
            emit.input(path, data)
            try:
                _read(emit, json.loads(data.decode("utf-8")), path, settings["tables"])
            except (UnicodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
                emit.warn(f"{path}: unreadable catalog ({type(exc).__name__}: {exc})")


ADAPTER = Sql()


def kind(sql_type: str) -> str:
    """The semtype a declared SQL type gives: money, number, temporal, boolean, other (JSON and binary data) or text."""
    words = set(re.findall(r"[a-z0-9]+", re.sub(r"\([^)]*\)", " ", (sql_type or "").lower())))
    return next((semtype for semtype, names in KINDS.items() if words & set(names)), "text")


def compatible(a: str, b: str) -> bool:
    """Whether two declared types hold the same kind of value, or two kinds of number."""
    return kind(a) == kind(b) or {kind(a), kind(b)} <= {"money", "number"}


def selected(schema: str, table: str, globs: Sequence[str]) -> bool:
    """Whether a glob matches <table> or <schema>.<table>; with no glob, every table is selected."""
    return not globs or any(fnmatchcase(table, g) or fnmatchcase(f"{schema}.{table}", g) for g in globs)


def keyed(catalog: dict, globs: Sequence[str] = ()) -> dict[tuple[str, str], tuple[str, dict]]:
    """(schema, table) -> (entity key, table record) for each table and view of a catalog that the globs select."""
    schemas = catalog["schemas"]
    return {(s["name"], t["name"]): (f"{s['name']}.{t['name']}" if len(schemas) > 1 else t["name"], t)
            for s in schemas for t in s["tables"] if selected(s["name"], t["name"], globs)}


def _read(emit, catalog: dict, path: str, globs: Sequence[str]) -> None:
    tables = keyed(catalog, globs)
    multi = len(catalog["schemas"]) > 1
    owners = {n["props"]["table"]: n["id"].split(":", 1)[1] for n in emit.onto.nodes.values()
              if n["cls"] == "Entity" and n["props"].get("table") and not n["props"].get("stub")}

    def key_of(schema: str, table: str) -> str:
        return owners.get(table) or (f"{schema}.{table}" if multi else table)

    for (schema, name), (key, table) in sorted(tables.items()):
        prov = {"source": "sql.catalog", "ref": f"{path}#{key}"}
        if name in owners:
            key = owners[name]
            _drift(emit, key, table)
        else:
            _table(emit, key, schema, table, prov, key_of)
        for t in table["triggers"]:
            event = f"{t['timing']}_{t['event']}".lower().replace(" ", "_")
            emit.event(key, event, f"sql.{t['routine']}", prov=prov, routine=True)
        for g in table["grants"]:
            if rel := PRIVILEGES.get(g["privilege"].upper()):
                emit.role(g["grantee"], prov=prov)
                emit.grant(g["grantee"], rel, key, prov=prov)


def _table(emit, key: str, schema: str, table: dict, prov: dict, key_of) -> None:
    emit.entity(key, prov=prov, label=table["name"], module=schema, table=table["name"],
                description=table.get("comment", ""))
    targets = {column: key_of(fk["references"]["schema"], fk["references"]["table"])
               for fk in table["foreign_keys"] for column in fk["columns"]}
    keys = set(table["primary_key"]) | {k[0] for k in table["unique_keys"] if len(k) == 1}
    for column in table["columns"]:
        name = column["name"]
        semtype = "reference" if name in targets else "identifier" if name in keys else kind(column["type"])
        flags = {"required": True} if column["not_null"] else {}
        flags |= {"default": column["default"]} if "default" in column else {}
        emit.field(key, name, prov=prov, fieldtype=column["type"] or "untyped", semtype=semtype,
                   target=targets.get(name, ""), column=name, description=column.get("comment", ""), **flags)


def _drift(emit, entity: str, table: dict) -> None:
    """Warnings for a table that attaches to another adapter's entity: a column with no field, and a field with no
    column. A field matches by its column prop, its fieldname or <fieldname>_id; children and alias fields have no
    column of their own."""
    # ponytail: name matching only; a many-to-many field, whose column is in a join table, warns too
    columns, matched = {c["name"] for c in table["columns"]}, set()
    for edge in emit.onto.out(f"Entity:{entity}", "hasField"):
        props = emit.onto.nodes[edge["dst"]]["props"]
        if props.get("semtype") == "children" or props.get("alias_of"):
            continue
        found = {props.get("column"), props.get("fieldname"), f"{props.get('fieldname')}_id"} & columns
        matched |= found
        if not found:
            emit.warn(f"drift: field {edge['dst']} has no column in table {table['name']}")
    for column in sorted(columns - matched):
        emit.warn(f"drift: column {table['name']}.{column} has no field on Entity:{entity}")


# ---------------------------------------------------------------- catalog dump
def catalog_text(catalog: dict) -> str:
    """A catalog as the file dump writes: sorted keys, two-space indent, one LF at the end."""
    return json.dumps(catalog, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_catalog(repo: Path, name: str, catalog: dict) -> Path:
    """Write .ontofactory/catalog/<name>.json under repo; name is a plain file name."""
    if not NAME.fullmatch(name):
        raise ValueError(f"catalog name {name!r} is not a plain name (letters, digits, '.', '_' and '-')")
    path = repo / CATALOG_DIR / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(catalog_text(catalog), encoding="utf-8", newline="\n")
    return path


def dump(dsn: str, tables: Sequence[str] = ()) -> dict:
    """The catalog of the database at dsn, limited to the tables and views the globs select. It runs SELECTs only."""
    if dsn.startswith("sqlite:"):
        return _assemble("sqlite", _sqlite(dsn[len("sqlite:"):]), tables)
    m = DOCKER.fullmatch(dsn)
    if m is None:
        raise ValueError(f"unknown DSN {dsn!r}: expected sqlite:<path>, docker-postgres:<container>/<db>?user=<role> "
                         "or docker-mysql:<container>/<db>?user=<role>")
    dialect, container, db, user = m.groups()
    return _assemble(dialect, _docker(dialect, container, db, user), tables)


def _sqlite(path: str) -> dict[str, list]:
    """The rows _assemble reads, from sqlite_master and the pragma table functions, read-only."""
    import sqlite3

    file = Path(path)
    if not file.is_file():
        raise ValueError(f"no SQLite database at {path}")
    con = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)
    rows: dict[str, list] = {"tables": [], "columns": [], "keys": [], "foreign_keys": [], "grants": [],
                             "triggers": []}
    try:
        def q(sql: str, *args) -> list[tuple]:
            return con.execute(sql, args).fetchall()

        rows["version"] = q("SELECT sqlite_version()")[0][0]
        listed = q("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE type IN ('table', 'view', 'trigger') "
                   "AND name NOT LIKE 'sqlite!_%' ESCAPE '!' ORDER BY name")
        primary: dict[str, list[str]] = {}
        for kind_, name, owner, text in listed:
            where = {"schema": "main", "table": owner}
            if kind_ == "trigger":
                m = TRIGGER.match((text or "").strip())
                if m is None:
                    raise ValueError(f"cannot read the timing and event of trigger {name!r}")
                timing = " ".join((m.group(1) or "BEFORE").upper().split())
                rows["triggers"].append(where | {"name": name, "timing": timing, "event": m.group(2).upper()})
                continue
            rows["tables"].append({"schema": "main", "name": name, "type": kind_})
            info = q('SELECT cid, name, type, "notnull", dflt_value, pk FROM pragma_table_info(?)', name)
            for cid, column, declared, notnull, default, pk in info:
                rows["columns"].append(where | {"name": column, "position": cid + 1, "type": declared,
                                                "not_null": bool(notnull), "default": default})
            primary[name] = [column for *_, column in sorted((pk, column) for _, column, _, _, _, pk in info if pk)]
            rows["keys"] += [where | {"name": "primary", "primary": True, "column": column, "seq": n}
                             for n, column in enumerate(primary[name], 1)]
            for index, unique, origin, partial in q('SELECT name, "unique", origin, partial FROM pragma_index_list(?)',
                                                    name):
                columns = [column for _, column in sorted(q("SELECT seqno, name FROM pragma_index_info(?)", index))]
                if unique and origin != "pk" and not partial and None not in columns:
                    rows["keys"] += [where | {"name": index, "primary": False, "column": column, "seq": n}
                                     for n, column in enumerate(columns, 1)]
            for fk, seq, ref, column, to, on_update, on_delete, _ in q("SELECT * FROM pragma_foreign_key_list(?)",
                                                                        name):
                rows["foreign_keys"].append(where | {
                    "name": str(fk), "column": column, "seq": seq + 1, "ref_schema": "main", "ref_table": ref,
                    "ref_column": to, "on_update": on_update, "on_delete": on_delete})
    finally:
        con.close()
    for fk in rows["foreign_keys"]:  # REFERENCES t with no column list names t's primary key
        if fk["ref_column"] is None and len(primary.get(fk["ref_table"], [])) >= fk["seq"]:
            fk["ref_column"] = primary[fk["ref_table"]][fk["seq"] - 1]
    return rows


def _json_pg(sql: str) -> str:
    return f"SELECT coalesce(json_agg(q), '[]') FROM ({sql}) q"


def _json_my(fields: str, rest: str) -> str:
    return f"{MY_READ_ONLY}SELECT JSON_ARRAYAGG(JSON_OBJECT({fields})) {rest}"


PG_SCHEMAS = r"n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_%'"
PG_RELATIONS = "c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition"
PG_FROM = "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
MY_READ_ONLY = "SET SESSION TRANSACTION READ ONLY; "
MY_SCHEMA = "TABLE_SCHEMA = DATABASE()"
# Each query prints one JSON value: the server version, or an array of the rows _assemble reads.
QUERIES = {
    "postgres": {
        "version": "SELECT to_json(current_setting('server_version'))",
        "tables": _json_pg("SELECT n.nspname AS schema, c.relname AS name, CASE WHEN c.relkind IN ('v', 'm') THEN "
                           "'view' ELSE 'table' END AS type, obj_description(c.oid, 'pg_class') AS comment "
                           f"{PG_FROM} WHERE {PG_RELATIONS} AND {PG_SCHEMAS}"),
        "columns": _json_pg("SELECT n.nspname AS schema, c.relname AS table, a.attname AS name, a.attnum AS position, "
                            "format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull AS not_null, "
                            "pg_get_expr(d.adbin, d.adrelid) AS default, col_description(c.oid, a.attnum) AS comment "
                            f"{PG_FROM} JOIN pg_attribute a ON a.attrelid = c.oid LEFT JOIN pg_attrdef d "
                            "ON d.adrelid = a.attrelid AND d.adnum = a.attnum WHERE a.attnum > 0 AND NOT "
                            f"a.attisdropped AND {PG_RELATIONS} AND {PG_SCHEMAS}"),
        "keys": _json_pg("SELECT n.nspname AS schema, c.relname AS table, x.relname AS name, i.indisprimary AS "
                         f"primary, a.attname AS column, k.seq {PG_FROM} JOIN pg_index i ON i.indrelid = c.oid "
                         "JOIN pg_class x ON x.oid = i.indexrelid CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH "
                         "ORDINALITY AS k(num, seq) JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.num "
                         f"WHERE i.indisunique AND i.indpred IS NULL AND i.indexprs IS NULL AND {PG_SCHEMAS}"),
        "foreign_keys": _json_pg("SELECT n.nspname AS schema, c.relname AS table, k.conname AS name, a.attname AS "
                                 "column, u.seq, fn.nspname AS ref_schema, fc.relname AS ref_table, fa.attname AS "
                                 "ref_column, k.confupdtype AS on_update, k.confdeltype AS on_delete "
                                 f"{PG_FROM} JOIN pg_constraint k ON k.conrelid = c.oid JOIN pg_class fc ON fc.oid = "
                                 "k.confrelid JOIN pg_namespace fn ON fn.oid = fc.relnamespace CROSS JOIN LATERAL "
                                 "unnest(k.conkey, k.confkey) WITH ORDINALITY AS u(num, ref, seq) JOIN pg_attribute a "
                                 "ON a.attrelid = c.oid AND a.attnum = u.num JOIN pg_attribute fa ON fa.attrelid = "
                                 f"fc.oid AND fa.attnum = u.ref WHERE k.contype = 'f' AND {PG_SCHEMAS}"),
        "triggers": _json_pg("SELECT n.nspname AS schema, c.relname AS table, t.tgname AS name, t.tgtype AS type, "
                             f"pn.nspname || '.' || p.proname AS routine {PG_FROM} JOIN pg_trigger t ON t.tgrelid = "
                             "c.oid JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_namespace pn ON pn.oid = "
                             f"p.pronamespace WHERE NOT t.tgisinternal AND {PG_SCHEMAS}"),
        "grants": _json_pg("SELECT n.nspname AS schema, c.relname AS table, coalesce(r.rolname, 'PUBLIC') AS "
                           f"grantee, g.privilege_type AS privilege {PG_FROM} CROSS JOIN LATERAL "
                           "aclexplode(c.relacl) AS g LEFT JOIN pg_roles r ON r.oid = g.grantee WHERE g.grantee <> "
                           f"c.relowner AND {PG_RELATIONS} AND {PG_SCHEMAS}"),
    },
    "mysql": {
        "version": f"{MY_READ_ONLY}SELECT JSON_QUOTE(VERSION())",
        # MariaDB gives a view the comment VIEW, and a nullable column with no default the default NULL
        "tables": _json_my("'schema', TABLE_SCHEMA, 'name', TABLE_NAME, 'type', TABLE_TYPE, 'comment', "
                           "IF(TABLE_TYPE LIKE '%VIEW', '', TABLE_COMMENT)",
                           f"FROM information_schema.TABLES WHERE {MY_SCHEMA}"),
        "columns": _json_my("'schema', TABLE_SCHEMA, 'table', TABLE_NAME, 'name', COLUMN_NAME, 'position', "
                            "ORDINAL_POSITION, 'type', COLUMN_TYPE, 'not_null', IS_NULLABLE = 'NO', 'default', "
                            "NULLIF(COLUMN_DEFAULT, 'NULL'), 'comment', COLUMN_COMMENT",
                            f"FROM information_schema.COLUMNS WHERE {MY_SCHEMA}"),
        "keys": _json_my("'schema', TABLE_SCHEMA, 'table', TABLE_NAME, 'name', INDEX_NAME, 'primary', INDEX_NAME = "
                         "'PRIMARY', 'column', COLUMN_NAME, 'seq', SEQ_IN_INDEX",
                         f"FROM information_schema.STATISTICS WHERE {MY_SCHEMA} AND NON_UNIQUE = 0 AND COLUMN_NAME "
                         "IS NOT NULL"),
        "foreign_keys": _json_my("'schema', k.TABLE_SCHEMA, 'table', k.TABLE_NAME, 'name', k.CONSTRAINT_NAME, "
                                 "'column', k.COLUMN_NAME, 'seq', k.ORDINAL_POSITION, 'ref_schema', "
                                 "k.REFERENCED_TABLE_SCHEMA, 'ref_table', k.REFERENCED_TABLE_NAME, 'ref_column', "
                                 "k.REFERENCED_COLUMN_NAME, 'on_update', r.UPDATE_RULE, 'on_delete', r.DELETE_RULE",
                                 "FROM information_schema.KEY_COLUMN_USAGE k JOIN "
                                 "information_schema.REFERENTIAL_CONSTRAINTS r ON r.CONSTRAINT_SCHEMA = "
                                 "k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME AND r.TABLE_NAME = "
                                 "k.TABLE_NAME WHERE k.TABLE_SCHEMA = DATABASE() AND k.REFERENCED_TABLE_NAME IS NOT "
                                 "NULL"),
        "triggers": _json_my("'schema', TRIGGER_SCHEMA, 'table', EVENT_OBJECT_TABLE, 'name', TRIGGER_NAME, "
                             "'timing', ACTION_TIMING, 'event', EVENT_MANIPULATION",
                             "FROM information_schema.TRIGGERS WHERE EVENT_OBJECT_SCHEMA = DATABASE()"),
        "grants": _json_my("'schema', TABLE_SCHEMA, 'table', TABLE_NAME, 'grantee', GRANTEE, 'privilege', "
                           "PRIVILEGE_TYPE", f"FROM information_schema.TABLE_PRIVILEGES WHERE {MY_SCHEMA}"),
    },
}


def _docker(dialect: str, container: str, db: str, user: str) -> dict[str, list]:
    """The rows _assemble reads, from psql, mariadb or mysql in the container, one docker exec per query."""
    import subprocess

    env, names = dict(os.environ), []
    password = os.environ.get("ONTOFACTORY_DB_PASSWORD")
    if dialect == "postgres":
        env["PGOPTIONS"], names = "-c default_transaction_read_only=on", ["PGOPTIONS"]
        clients = [["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", db, "-c"]]
    else:
        clients = [[client, "--batch", "--raw", "--skip-column-names", "-u", user, "-D", db, "-e"]
                   for client in ("mariadb", "mysql")]
    if password:
        secret = "PGPASSWORD" if dialect == "postgres" else "MYSQL_PWD"
        env[secret] = password
        names.append(secret)
    flags = [part for name in names for part in ("-e", name)]  # the value comes from env, never from argv

    def query(sql: str) -> object:
        for n, client in enumerate(clients):
            proc = subprocess.run(["docker", "exec", *flags, container, *client, sql], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", env=env)
            if proc.returncode in (126, 127) and n + 1 < len(clients):  # no such client in the image: try the next
                continue
            if proc.returncode:
                raise ValueError(f"{client[0]} in container {container} exited {proc.returncode}: "
                                 f"{' '.join(proc.stderr.split())[-300:]}")
            out = proc.stdout.strip()
            return json.loads(out) if out and out != "NULL" else []
        raise AssertionError("unreachable")

    return {name: query(sql) for name, sql in QUERIES[dialect].items()}


def _assemble(dialect: str, rows: dict[str, list], globs: Sequence[str]) -> dict:
    """The catalog: format, dialect, server_version and schemas, each with its tables and views, sorted."""
    tables: dict[tuple[str, str], dict] = {}
    for t in rows["tables"]:
        if selected(t["schema"], t["name"], globs):
            table = {"name": t["name"], "type": "view" if "view" in t["type"].lower() else "table", "columns": [],
                     "primary_key": [], "unique_keys": [], "foreign_keys": [], "triggers": [], "grants": []}
            tables[(t["schema"], t["name"])] = table | ({"comment": t["comment"]} if t.get("comment") else {})
    for c in rows["columns"]:
        if (table := tables.get((c["schema"], c["table"]))) is not None:
            column = {"name": c["name"], "position": int(c["position"]), "type": c["type"] or "",
                      "not_null": bool(c["not_null"])}
            column |= {"default": str(c["default"])} if c.get("default") is not None else {}
            table["columns"].append(column | ({"comment": c["comment"]} if c.get("comment") else {}))
    for (schema, name, index), parts in _grouped(rows["keys"]).items():
        if (table := tables.get((schema, name))) is not None:
            columns = [p["column"] for p in parts]
            if parts[0]["primary"]:
                table["primary_key"] = columns
            elif columns not in table["unique_keys"]:
                table["unique_keys"].append(columns)
    for (schema, name, _), parts in _grouped(rows["foreign_keys"]).items():
        if (table := tables.get((schema, name))) is not None:
            first = parts[0]
            table["foreign_keys"].append({
                "columns": [p["column"] for p in parts],
                "references": {"schema": first["ref_schema"], "table": first["ref_table"],
                               "columns": [p["ref_column"] for p in parts]},
                "on_update": PG_ACTIONS.get(first["on_update"], first["on_update"]),
                "on_delete": PG_ACTIONS.get(first["on_delete"], first["on_delete"])})
    for t in rows["triggers"]:
        if (table := tables.get((t["schema"], t["table"]))) is not None:
            routine = t.get("routine") or f"{t['schema']}.{t['name']}"
            bits = t.get("type")
            events = ([("INSTEAD OF" if bits & 64 else "BEFORE" if bits & 2 else "AFTER", event)
                       for bit, event in PG_EVENTS if bits & bit] if bits is not None else [(t["timing"], t["event"])])
            table["triggers"] += [{"name": t["name"], "timing": timing, "event": event, "routine": routine}
                                  for timing, event in events]
    for g in rows["grants"]:
        if (table := tables.get((g["schema"], g["table"]))) is not None:
            grant = {"grantee": g["grantee"], "privilege": g["privilege"]}
            table["grants"] += [] if grant in table["grants"] else [grant]
    for table in tables.values():
        table["columns"].sort(key=lambda c: c["position"])
        table["unique_keys"].sort()
        table["foreign_keys"].sort(key=lambda f: (f["columns"], f["references"]["schema"], f["references"]["table"]))
        table["triggers"].sort(key=lambda t: (t["name"], t["event"]))
        table["grants"].sort(key=lambda g: (g["grantee"], g["privilege"]))
    schemas = sorted({schema for schema, _ in tables})
    return {"format": 1, "dialect": dialect, "server_version": str(rows["version"]),
            "schemas": [{"name": s, "tables": [tables[k] for k in sorted(tables) if k[0] == s]} for s in schemas]}


def _grouped(rows: list[dict]) -> dict[tuple[str, str, str], list[dict]]:
    """Key or foreign-key rows, one per column, grouped by (schema, table, name) and put in column order."""
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        groups.setdefault((row["schema"], row["table"], str(row["name"])), []).append(row)
    return {key: sorted(parts, key=lambda p: int(p["seq"])) for key, parts in sorted(groups.items())}
