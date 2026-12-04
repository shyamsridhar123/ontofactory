"""Run NVIDIA Auto Ontology on a fictitious or masked SQLite database, and write what it found for a person to review
(SPEC.md section 3.3). An operator tool outside the package: the build never calls it.

    python tools/autoontology/harvest.py --repo R --name N --db PATH --data fictitious|masked
        --ao AO_CLONE --resource AZURE_AI_RESOURCE [--budget-usd 0.80]

It calls git, uv, docker and az with fixed argument lists. In order, it:

1. checks the catalog R/.ontofactory/catalog/N.json, the database, the Auto Ontology clone at d5217e0, docker, the az
   sign-in, and the resource's gpt-4.1 and text-embedding-3-small deployments;
2. builds the ao image (Dockerfile) and starts compose.yaml, with the database mounted read-only;
3. checks that the ao container is on the internal network only, and that it cannot open a connection to
   integrate.api.nvidia.com:443 or pypi.org:443, by name or by address, or to Docker Desktop's proxy. Else it stops,
   before any model call;
4. runs driver.py in the ao container: Auto Ontology's ingest, PII detection, semantic compilation and export, with
   every model call through gateway.py;
5. replaces each row value of 4 or more characters that the model wrote into the export with "[value]", and
   measures each join of the export on the database with read-only SELECTs;
6. writes autoontology.export.json, autoontology.evidence.json and autoontology.gateway.jsonl to
   R/.ontofactory/inferred/, runs `ontofactory infer normalize`, and stops the project.

The Azure token is in a temporary folder outside the repository. Only the gateway reads it. The harvest gets a new
token every 30 minutes and deletes the folder at the end. A call that the gateway refused, or the budget, stops the
harvest before it writes to the repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
AO_COMMIT = "d5217e0dc3326d1e8cb816068284c2fc561a5d88"
IMAGE = f"ontofactory-ao:{AO_COMMIT[:7]}"
PROJECT = "ontofactory-ao"  # compose.yaml's name
CHAT, EMBED = "gpt-4.1", "text-embedding-3-small"
SCOPE = "https://cognitiveservices.azure.com"
REFRESH_S = 1800
OUTSIDE = (("integrate.api.nvidia.com", 443), ("pypi.org", 443))
PROXY = ("http.docker.internal", 3128)  # Docker Desktop's proxy for the daemon's own pulls
PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
CLI = "import sys; from ontofactory.cli import main; sys.exit(main())"
PROBE = """\
import socket, sys
reached = []
for target in sys.argv[1:]:
    host, _, port = target.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=5).close()
        reached.append(target)
    except OSError:
        pass
print("reached " + ", ".join(reached) if reached else "blocked", flush=True)
sys.exit(3 if reached else 0)
"""


# ---------------------------------------------------------------- the evidence and the row values (step 5)
def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def measure(con: sqlite3.Connection, source: tuple[str, str], target: tuple[str, str]) -> dict:
    """The value test's measurements of the join source -> target, each a (table, column): containment is the share of
    the source's distinct non-null values that the target column holds, not rounded."""
    (st, sc), (tt, tc) = source, target
    s, c, t, k = q(st), q(sc), q(tt), q(tc)

    def distinct(table: str, column: str) -> list:
        sql = f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY 1"
        return [v for (v,) in con.execute(sql)]

    def one(sql: str) -> int:
        return con.execute(sql).fetchone()[0]

    held, ours, theirs = one(f"SELECT COUNT(DISTINCT {c}) FROM {s} WHERE {c} IN (SELECT {k} FROM {t})"), \
        distinct(s, c), distinct(t, k)
    return {"source_table": st, "source_column": sc, "target_table": tt, "target_column": tc,
            "containment": held / len(ours) if ours else 0.0,
            "joined_rows": one(f"SELECT COUNT(*) FROM {s} AS a JOIN {t} AS b ON a.{c} = b.{k}"),
            "source_distinct": len(ours), "target_distinct": len(theirs),
            "source_values_sha256": _digest(ours), "target_values_sha256": _digest(theirs)}


def joins(export: dict) -> list[tuple[tuple[str, str], tuple[str, str]]]:
    """Each semantic foreign key of an Auto Ontology export as ((table, column), (referenced table, column))."""
    columns = {c.get("id"): (t.get("name"), c.get("name")) for db in export["data_layer"]["databases"]
               for schema in db.get("schemas") or [] for t in schema.get("tables") or []
               for c in t.get("columns") or []}
    semantic = export["semantic_layer"]
    attributes = {a.get("id"): a.get("column_id") for term in semantic.get("terms") or []
                  for a in term.get("columns_attributes") or []}
    found = {(source, target) for fk in semantic.get("semantic_fks") or []
             if (source := columns.get(fk.get("column_id")))
             and (target := columns.get(attributes.get(fk.get("column_attribute_id")))) and source != target}
    return sorted(found)


def forms(cell) -> set[str]:
    """How a stored value reads in text: a string as stored, an integer in decimal, a real as Python writes it, with
    two decimals, and as an integer when it is whole."""
    if isinstance(cell, str):
        return {cell, cell.strip()}
    if isinstance(cell, bool) or not isinstance(cell, (int, float)):
        return set()
    if isinstance(cell, int):
        return {str(cell)}
    return {repr(cell), f"{cell:.2f}"} | ({str(int(cell))} if cell.is_integer() else set())


def row_values(con: sqlite3.Connection) -> frozenset[str]:
    """Every row value of the database, in each form, of 4 or more characters, but for the names of its schema."""
    names, values = {"main"}, set()
    for name, kind in con.execute("SELECT name, type FROM sqlite_master WHERE name NOT LIKE 'sqlite!_%' ESCAPE '!'"):
        names.add(name.casefold())
        if kind == "table":
            names |= {column.casefold() for (column,) in con.execute("SELECT name FROM pragma_table_info(?)", (name,))}
            for row in con.execute(f"SELECT * FROM {q(name)}"):
                for cell in row:
                    values |= forms(cell)
    return frozenset(v for v in values if len(v) >= 4 and v.casefold() not in names)


def scrub(value, values: frozenset[str]) -> tuple[object, int]:
    """value with each of values replaced by "[value]" in every string, in any case, where no letter or digit adjoins
    it; and the number of replacements. Keys stay."""
    if not values:
        return value, 0

    def edge(ch: str) -> bool:
        return ch.isascii() and ch.isalnum()

    pattern = re.compile("|".join(
        ("(?<![A-Za-z0-9])" if edge(v[0]) else "") + re.escape(v) + ("(?![A-Za-z0-9])" if edge(v[-1]) else "")
        for v in sorted(values, key=lambda v: (-len(v), v))), re.IGNORECASE)
    count = 0

    def walk(item):
        nonlocal count
        if isinstance(item, dict):
            return {k: walk(v) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v) for v in item]
        if isinstance(item, str):
            item, n = pattern.subn("[value]", item)
            count += n
        return item

    return walk(value), count


def _digest(values: list) -> str:
    return hashlib.sha256(json.dumps(values, default=repr).encode("utf-8")).hexdigest()


def _dump(data) -> str:
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------- the run
def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise SystemExit(f"harvest: {name} is not on PATH")
    return path


def run(args: list, *, env: dict | None = None, cwd: Path | None = None, show: bool = False) -> str:
    """stdout of a command; with show, its output goes to the console instead. A failure stops the harvest."""
    proc = subprocess.run([str(a) for a in args], env=env, cwd=cwd, capture_output=not show, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode:
        said = "" if show else ": " + " ".join((proc.stderr or proc.stdout or "").split())[-400:]
        raise SystemExit(f"harvest: {Path(str(args[0])).stem} {' '.join(map(str, args[1:3]))} exited "
                         f"{proc.returncode}{said}")
    return (proc.stdout or "").strip()


def write_token(az: str, path: Path) -> None:
    """A new bearer token for the Azure resource, in the file the gateway reads. It is never printed."""
    token = run([az, "account", "get-access-token", "--resource", SCOPE, "--query", "accessToken", "-o", "tsv"])
    part = path.with_suffix(".part")
    part.write_text(token, encoding="utf-8")
    os.replace(part, path)


def check(args) -> tuple[dict, str]:
    """Step 1: the tools, and the endpoint of the Azure resource."""
    if args.data not in ("fictitious", "masked"):
        raise SystemExit("harvest: --data states the database's data, fictitious or masked")
    if not (args.repo / ".ontofactory" / "catalog" / f"{args.name}.json").is_file():
        raise SystemExit(f"harvest: no catalog .ontofactory/catalog/{args.name}.json in {args.repo}; run "
                         "`ontofactory catalog dump` first")
    if not args.db.is_file():
        raise SystemExit(f"harvest: no database at {args.db}")
    if not PLAIN.fullmatch(args.resource) or not PLAIN.fullmatch(args.name.replace("_", "-")):
        raise SystemExit("harvest: --resource and --name are plain names")
    tools = {name: tool(name) for name in ("git", "uv", "docker", "az")}
    run([tools["git"], "-C", args.ao, "cat-file", "-e", f"{AO_COMMIT}^{{commit}}"])
    run([tools["docker"], "version", "--format", "{{.Server.Version}}"])
    run([tools["az"], "account", "show", "--query", "id", "-o", "tsv"])
    found = json.loads(run([tools["az"], "cognitiveservices", "account", "list", "--query",
                            f"[?name=='{args.resource}'].{{endpoint: properties.endpoint, group: resourceGroup}}",
                            "-o", "json"]) or "[]")
    if len(found) != 1:
        raise SystemExit(f"harvest: az finds {len(found)} AI resources named {args.resource}, not one")
    ready = json.loads(run([tools["az"], "cognitiveservices", "account", "deployment", "list", "--name", args.resource,
                            "--resource-group", found[0]["group"], "--query",
                            "[?properties.provisioningState=='Succeeded'].name", "-o", "json"]) or "[]")
    if lacking := sorted({CHAT, EMBED} - set(ready)):
        raise SystemExit(f"harvest: {args.resource} has no ready deployment {', '.join(lacking)}")
    return tools, found[0]["endpoint"]


def build(tools: dict, ao: Path, work: Path) -> str:
    """Step 2: the ao image, from Auto Ontology's files at AO_COMMIT and its lock; returns the image's digest."""
    context = work / "image"
    context.mkdir()
    archive = work / "ao.tar"
    run([tools["git"], "-C", ao, "archive", "--format=tar", "--output", archive, AO_COMMIT,
         "auto_ontology", "alembic", "alembic.ini", "pyproject.toml", "uv.lock"])
    with tarfile.open(archive) as tar:
        tar.extractall(context, filter="data")
    run([tools["uv"], "export", "--frozen", "--no-dev", "--no-emit-project", "--no-header", "--no-annotate",
         "--no-emit-package", "twofish", "--no-emit-package", "apache-ossie-nvidia-auto-ontology",
         "--format", "requirements-txt", "--output-file", context / "requirements.txt"], cwd=context)
    shutil.copyfile(HERE / "Dockerfile", context / "Dockerfile")
    run([tools["docker"], "build", "--tag", IMAGE, context], show=True)
    return run([tools["docker"], "image", "inspect", "--format", "{{.Id}}", IMAGE])


def probe(tools: dict, compose: list, env: dict) -> str:
    """Step 3: "blocked" when the ao container has no way out; else the harvest stops here."""
    docker = tools["docker"]
    if run([docker, "network", "inspect", "--format", "{{.Internal}}", f"{PROJECT}_ao-internal"]) != "true":
        raise SystemExit(f"harvest: the network {PROJECT}_ao-internal is not internal")
    container = run([*compose, "ps", "--quiet", "ao"], env=env)
    joined = json.loads(run([docker, "inspect", "--format", "{{json .NetworkSettings.Networks}}", container]))
    if sorted(joined) != [f"{PROJECT}_ao-internal"]:
        raise SystemExit(f"harvest: the ao container joins {sorted(joined)}, not the internal network alone")
    addresses = {info[4][0] for host, port in OUTSIDE for info in _resolve(host, port)}
    targets = [f"{h}:{p}" for h, p in (*OUTSIDE, PROXY)] + [f"{a}:443" for a in sorted(addresses)]
    proc = subprocess.run([*map(str, compose), "exec", "-T", "ao", "python", "-I", "-c", PROBE, *targets], env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode or proc.stdout.strip() != "blocked":
        raise SystemExit(f"harvest: the egress probe is not blocked ({proc.stdout.strip() or proc.stderr.strip()}); "
                         "no model was called")
    print(f"harvest: egress probe blocked for {', '.join(targets)}", flush=True)
    return "blocked"


def _resolve(host: str, port: int) -> list:
    try:
        return socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []


def harvest(args) -> int:
    tools, endpoint = check(args)
    work = Path(tempfile.mkdtemp(prefix="ontofactory-ao-"))
    secret, log, out = work / "secret", work / "log", work / "out"
    for folder in (secret, log, out):
        folder.mkdir()
    token = secret / "token"
    compose = [tools["docker"], "compose", "--file", HERE / "compose.yaml"]
    env = dict(os.environ) | {
        "AO_IMAGE": IMAGE, "AO_NAME": args.name, "AO_DB": str(args.db.resolve()), "AO_OUT_DIR": str(out),
        "AO_LOG_DIR": str(log), "AO_SECRET_DIR": str(secret), "AO_ENDPOINT": endpoint, "AO_CHAT": CHAT,
        "AO_EMBED": EMBED, "AO_BUDGET_USD": str(args.budget_usd), "AO_STORE_PASSWORD": secrets.token_hex(16)}
    stop = threading.Event()
    try:
        digest = build(tools, args.ao, work)
        print(f"harvest: image {IMAGE} {digest}", flush=True)
        write_token(tools["az"], token)

        def refresh() -> None:
            while not stop.wait(REFRESH_S):
                try:
                    write_token(tools["az"], token)
                except SystemExit as exc:
                    print(f"{exc}; the gateway keeps the last token", file=sys.stderr, flush=True)

        threading.Thread(target=refresh, daemon=True).start()
        run([*compose, "down", "--volumes", "--remove-orphans"], env=env)
        run([*compose, "up", "--detach", "--wait"], env=env, show=True)
        egress = probe(tools, compose, env)
        run([*compose, "exec", "-T", "ao", "python", "/tools/driver.py", args.name], env=env, show=True)

        calls = [json.loads(line) for line in (log / "gateway.jsonl").read_text(encoding="utf-8").splitlines()]
        if refused := [c for c in calls if 400 <= c["status"] < 500 and c["status"] != 429]:
            raise SystemExit(f"harvest: {len(refused)} call(s) refused or failed, the first {refused[0]}; nothing "
                             "was written to the repository")
        with closing(sqlite3.connect(f"{args.db.resolve().as_uri()}?mode=ro", uri=True)) as con:
            export, replaced = scrub(json.loads((out / "export.json").read_text(encoding="utf-8")), row_values(con))
            measured = [measure(con, source, target) for source, target in joins(export)]
        provenance = {"ao_commit": AO_COMMIT, "image_digest": digest,
                      "deployments": {"chat": CHAT, "embeddings": EMBED},
                      "egress_probe": egress, "data": args.data,
                      "harvested_on": datetime.now(timezone.utc).date().isoformat()}
        inferred = args.repo / ".ontofactory" / "inferred"
        inferred.mkdir(parents=True, exist_ok=True)
        (inferred / "autoontology.export.json").write_text(_dump(export), encoding="utf-8", newline="\n")
        (inferred / "autoontology.evidence.json").write_text(
            _dump({"format": 1, "provenance": provenance, "joins": measured}), encoding="utf-8", newline="\n")
        shutil.copyfile(log / "gateway.jsonl", inferred / "autoontology.gateway.jsonl")
        run([sys.executable, "-c", CLI, "infer", "normalize", "--repo", args.repo, "--name", args.name],
            env=dict(os.environ) | {"PYTHONPATH": str(SRC)}, show=True)

        sys.path.insert(0, str(HERE))
        from gateway import PRICES  # noqa: E402 - the gateway's own prices, for the summary

        used = {kind: [sum(c["usage"].get(k, 0) for c in calls if c["deployment"] == name)
                       for k in ("prompt_tokens", "completion_tokens")]
                for kind, name in (("chat", CHAT), ("embed", EMBED))}
        usd = sum(n * price / 1e6 for kind in used for n, price in zip(used[kind], PRICES[kind]))
        print(f"harvest: {len(calls)} calls; {CHAT} {used['chat'][0]} tokens in and {used['chat'][1]} out; {EMBED} "
              f"{used['embed'][0]} tokens; about {usd:.4f} USD at list prices; {replaced} row value(s) replaced; "
              f"{len(measured)} joins measured", flush=True)
        return 0
    finally:
        stop.set()
        subprocess.run([*map(str, compose), "down", "--volumes", "--remove-orphans"], env=env, capture_output=True)
        token.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
        if token.exists():
            print(f"harvest: could not delete the token file {token}; delete it now", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harvest.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, required=True, help="the repo whose .ontofactory/ gets the harvest")
    parser.add_argument("--name", required=True, help="the catalog's name: .ontofactory/catalog/<name>.json")
    parser.add_argument("--db", type=Path, required=True, help="the SQLite database that catalog describes")
    parser.add_argument("--data", required=True, choices=("fictitious", "masked"), help="what the database holds")
    parser.add_argument("--ao", type=Path, required=True, help=f"a clone of Auto Ontology with commit {AO_COMMIT[:7]}")
    parser.add_argument("--resource", required=True, help=f"the Azure AI resource with the {CHAT} and {EMBED} "
                                                          "deployments")
    parser.add_argument("--budget-usd", type=float, default=0.80, help="the gateway refuses calls past this spend")
    return harvest(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
