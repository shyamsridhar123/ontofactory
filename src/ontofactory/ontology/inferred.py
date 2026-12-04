"""Facts that NVIDIA Auto Ontology inferred, kept as a snapshot that a person reviews, and the decisions on them
(SPEC.md sections 3.3 to 3.5).

A harvest (tools/autoontology/) runs Auto Ontology on a fictitious or masked database. It never runs in the build.
It commits three files under .ontofactory/inferred/:

- autoontology.export.json: Auto Ontology's model document (data_layer, semantic_layer, zones) as JSON, with no
  sample_values key. A top-level "pii" object adds "decisions", one PII decision per column: table_name,
  column_name, status (pii, not_pii or review), category, confidence and source (rules, llm or fallback).
- autoontology.evidence.json: {"format": 1, "provenance": {...}, "joins": [...]}. provenance is the harvest's own
  record: ao_commit, image_digest, deployments, egress_probe, data and harvested_on. Each join is one join that Auto
  Ontology proposed, measured on the host with read-only SELECTs: source_table, source_column, target_table,
  target_column, containment (distinct non-null source values the target column holds, over the distinct non-null
  source values, not rounded), joined_rows (rows of the inner join), source_distinct, target_distinct, and the
  sha256 of each side's sorted distinct values as source_values_sha256 and target_values_sha256.
- autoontology.gateway.jsonl: one line per model call, with the deployment and the token usage and no body.

normalize() maps Auto Ontology's table and column names to entity and field ids through the catalog snapshot
(adapters/sql.py) and writes .ontofactory/inferred/autoontology.json:

    {"format": 1,
    "provenance": {...},
    "facts": [
    {"key": "<kind>|<target id>|<normalized value>", "kind": ..., "target": ..., "value": ..., "status": ...},
    ...
    ]}

with one fact per line, sorted by key. A key survives a harvest in which Auto Ontology's own ids change, and no
record holds such an id. The kinds:

- term: a table term (on its Entity) or a column attribute (on its Field), named by its value, with its description
  and synonyms. Proposed. A term that a model step failed to name (generation_status fallback) is left out.
- description: a table or column description. Proposed.
- join: a semantic foreign key, on the Field that refers, whose value is the referenced Field. Its evidence is the
  measurement. It is confirmed when it passes the value test: containment 0.9 or more, a joined row, 5 or more
  distinct values on each side, and compatible declared types (adapters.sql.compatible). Else it is proposed.
- pii: a category of Auto Ontology's rules. The vendored rules (ontology/autoontology) decide a column first, as
  Auto Ontology's PiiDetector does: a column they tag at confidence 0.9 or more gives a confirmed fact. Only a column
  they leave undecided goes to the model, and the model's pii or review decision with a category gives a proposed
  fact.

`ontofactory infer certify KEY --by NAME` and `infer reject KEY --by NAME --reason TEXT` append a decision to
.ontofactory/inferred/decisions.jsonl: {"v": 1, "key", "verdict", "by", "on", "note" or "reason",
"evidence_sha256"}. evidence_sha256 is the sha256 of the fact's record as canonical JSON. A decision applies only while
that hash matches the fact's current record. Otherwise the build warns "certification lapsed: KEY" (or "rejection
lapsed: KEY"), and the fact returns to the queue. The last decision on a key wins.

apply() is step 5 of the build, after pii. A certified term becomes a Term node, certified with prov.approver, that
denotes its target, and its name joins the target's synonyms prop. A certified description becomes the target's
description prop. A confirmed or certified join becomes a linksTo edge, with the evidence in prov. A certified pii
fact sets pii with pii_from autoontology.certified, and a confirmed one sets pii from autoontology.rules on a field
that has none. A rejected fact goes to report.dropped with the reason "rejected by NAME on DATE: TEXT". A proposed fact
with no decision reaches only the review queue. No fact changes a semtype, and no check rule reads these facts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from .autoontology import ColumnInput, evaluate_rules
from .autoontology.rules import CONDITIONAL_PII_PATTERNS, DIRECT_PII_PATTERNS

FOLDER = Path(".ontofactory") / "inferred"
SNAPSHOT = FOLDER / "autoontology.json"
EXPORT = FOLDER / "autoontology.export.json"
EVIDENCE = FOLDER / "autoontology.evidence.json"
LOG = FOLDER / "autoontology.gateway.jsonl"
DECISIONS = FOLDER / "decisions.jsonl"
KINDS = ("pii", "join", "term", "description")  # the order a person reviews them in
VERDICTS = ("certified", "rejected")
HARVEST = ("ao_commit", "data", "deployments", "egress_probe", "harvested_on", "image_digest")
MEASURED = ("containment", "joined_rows", "source_distinct", "target_distinct", "source_values_sha256",
            "target_values_sha256")
MIN_CONTAINMENT, MIN_DISTINCT = 0.9, 5
CATEGORIES = frozenset(p.category for p in (*DIRECT_PII_PATTERNS, *CONDITIONAL_PII_PATTERNS))


# ---------------------------------------------------------------- normalize
def normalize(repo: Path, name: str) -> tuple[Path, list[dict]]:
    """Write the snapshot of the harvest that read the catalog .ontofactory/catalog/<name>.json. Returns its path
    and facts."""
    from ..adapters import sql

    catalog_file = sql.CATALOG_DIR / f"{name}.json"
    raw = {path: _read(repo / path) for path in (catalog_file, EXPORT, EVIDENCE, LOG)}
    catalog, export, evidence = (_json(raw[p], p) for p in (catalog_file, EXPORT, EVIDENCE))
    tables = sql.keyed(catalog)
    types = {where: {c["name"]: c["type"] for c in table["columns"]} for where, (_, table) in tables.items()}
    facts: dict[str, dict] = {}

    def field_id(where: tuple[str, str, str]) -> str:
        return f"Field:{tables[where[:2]][0]}.{where[2]}"

    def add(kind: str, target: str, value: object, status: str, **extra: object) -> None:
        value = " ".join(str(value or "").split())
        if value:
            key = f"{kind}|{target}|{value}"
            facts.setdefault(key, {"key": key, "kind": kind, "target": target, "value": value, "status": status,
                                   **{k: v for k, v in extra.items() if v not in (None, "", [])}})

    table_ids, column_ids = {}, {}  # Auto Ontology's ids -> (schema, table) and (schema, table, column)
    for db in (export.get("data_layer") or {}).get("databases") or []:
        for schema in db.get("schemas") or []:
            for table in schema.get("tables") or []:
                where = (schema.get("name"), table.get("name"))
                if where not in tables:
                    continue
                table_ids[table.get("id")] = where
                add("description", f"Entity:{tables[where][0]}", table.get("description"), "proposed")
                for column in table.get("columns") or []:
                    if column.get("name") in types[where]:
                        column_ids[column.get("id")] = (*where, column["name"])
                        add("description", field_id(column_ids[column["id"]]), column.get("description"), "proposed")
    if not table_ids:
        raise ValueError(f"{EXPORT.as_posix()} names no table of {catalog_file.as_posix()}")

    semantic = export.get("semantic_layer") or {}
    attribute_columns = {a.get("id"): a.get("column_id") for t in semantic.get("terms") or []
                         for a in t.get("columns_attributes") or []}
    for term in semantic.get("terms") or []:
        if term.get("generation_status") == "fallback":
            continue
        synonyms = sorted({" ".join(s.split()) for s in term.get("synonyms") or [] if isinstance(s, str)} - {""})
        for table_id in term.get("represents") or []:
            if table_id in table_ids:
                add("term", f"Entity:{tables[table_ids[table_id]][0]}", term.get("name"), "proposed",
                    description=" ".join(str(term.get("description") or "").split()), synonyms=synonyms)
        for attribute in term.get("columns_attributes") or []:
            if attribute.get("column_id") in column_ids:
                add("term", field_id(column_ids[attribute["column_id"]]), attribute.get("name"), "proposed",
                    description=" ".join(str(attribute.get("description") or "").split()))

    measured = {(m.get("source_table"), m.get("source_column"), m.get("target_table"), m.get("target_column")): m
                for m in evidence.get("joins") or []}
    for fk in semantic.get("semantic_fks") or []:
        source = column_ids.get(fk.get("column_id"))
        target = column_ids.get(attribute_columns.get(fk.get("column_attribute_id")))
        if source is None or target is None or source == target:
            continue
        m = measured.get((*source[1:], *target[1:]))
        join = f"the join {source[1]}.{source[2]} -> {target[1]}.{target[2]}"
        if m is None or (lacking := [k for k in MEASURED if k not in m]):
            raise ValueError(f"{EVIDENCE.as_posix()} has no {'measurement' if m is None else ', '.join(lacking)} for "
                             f"{join}: the harvest measures every join Auto Ontology proposes")
        if bad := next((k for k in MEASURED[:4] if isinstance(m[k], bool) or not isinstance(m[k], (int, float))),
                       None):
            raise ValueError(f"{EVIDENCE.as_posix()}: the {bad} of {join} is not a number")
        ok = sql.compatible(types[source[:2]][source[2]], types[target[:2]][target[2]])
        found = {k: m[k] for k in MEASURED} | {"compatible": ok}
        passes = ok and found["containment"] >= MIN_CONTAINMENT and found["joined_rows"] >= 1 \
            and min(found["source_distinct"], found["target_distinct"]) >= MIN_DISTINCT
        add("join", field_id(source), field_id(target), "confirmed" if passes else "proposed", evidence=found)

    by_table = {}
    for where in sorted(tables):
        by_table.setdefault(where[1], where)
        for column in types[where]:
            decision = evaluate_rules(ColumnInput(column_name=column, table_name=where[1]))
            if decision is not None and decision.should_auto_tag():
                add("pii", field_id((*where, column)), decision.category, "confirmed",
                    confidence=decision.confidence, source="rules")
    for row in (export.get("pii") or {}).get("decisions") or []:
        where = by_table.get(row.get("table_name"))
        if where is None or row.get("column_name") not in types[where] or row.get("category") not in CATEGORIES:
            continue
        if evaluate_rules(ColumnInput(column_name=row["column_name"], table_name=where[1])) is None \
                and row.get("status") in ("pii", "review"):  # only a column the rules leave undecided reaches a model
            add("pii", field_id((*where, row["column_name"])), row["category"], "proposed",
                confidence=row.get("confidence"), source=row.get("source") or "llm")

    harvest = evidence.get("provenance") or {}
    if lacking := [k for k in HARVEST if harvest.get(k) in (None, "", [], {})]:
        raise ValueError(f"{EVIDENCE.as_posix()} provenance has no {', '.join(lacking)}")
    calls = [json.loads(line) for line in raw[LOG].decode("utf-8").splitlines() if line.strip()]
    usage = [c.get("usage") or {} for c in calls]
    provenance = {k: harvest[k] for k in HARVEST} | {
        "calls": len(calls), "tokens_in": sum(int(u.get("prompt_tokens") or 0) for u in usage),
        "tokens_out": sum(int(u.get("completion_tokens") or 0) for u in usage),
        "gateway_log_sha256": _sha(raw[LOG]), "catalog_sha256": _sha(raw[catalog_file]),
        "export_sha256": _sha(raw[EXPORT]), "evidence_sha256": _sha(raw[EVIDENCE])}
    ordered = [facts[k] for k in sorted(facts)]
    path = repo / SNAPSHOT
    path.write_text(snapshot_text(provenance, ordered), encoding="utf-8", newline="\n")
    return path, ordered


def snapshot_text(provenance: dict, facts: Sequence[dict]) -> str:
    """The snapshot file: one fact per line, so a decision and a diff name a line."""
    lines = ",\n".join(_dump(f) for f in facts)
    return f'{{"format": 1,\n"provenance": {_dump(provenance)},\n"facts": [\n{lines}\n]}}\n'


def load(text: str) -> list[dict]:
    """The facts of a snapshot file."""
    data = json.loads(text)
    if not (isinstance(data, dict) and data.get("format") == 1 and isinstance(data.get("facts"), list)):
        raise ValueError('not {"format": 1, "provenance": {...}, "facts": [...]}')
    return data["facts"]


def record_sha256(fact: dict) -> str:
    """The sha256 of a fact's record as canonical JSON: a decision holds it as evidence_sha256."""
    canonical = json.dumps(fact, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- decisions
def decide(repo: Path, snapshots: Sequence[str], key: str, verdict: str, by: str, text: str = "",
           approvers: Sequence[str] = ()) -> dict:
    """Append a decision on the fact with this key to .ontofactory/inferred/decisions.jsonl and return it. verdict
    is certified or rejected; text is the note or, required for a rejection, the reason. With approvers set, by must
    be one of them."""
    by, text = " ".join(by.split()), " ".join(text.split())
    if verdict not in VERDICTS:
        raise ValueError(f"verdict {verdict!r} is not one of {', '.join(VERDICTS)}")
    if not by:
        raise ValueError("a decision needs the name of the person who makes it (--by)")
    if approvers and by not in [a.strip() for a in approvers]:
        raise ValueError(f"{by!r} is not one of the [approval] card_approvers: {', '.join(approvers)}")
    if verdict == "rejected" and not text:
        raise ValueError("a rejection needs a reason (--reason)")
    if not snapshots:
        raise ValueError("[ontology] inferred lists no snapshot")
    fact = next((f for path in snapshots for f in load(_read(repo / path).decode("utf-8"))
                 if isinstance(f, dict) and f.get("key") == key), None)
    if fact is None:
        raise ValueError(f"no fact {key!r} in {', '.join(snapshots)}")
    line = {"v": 1, "key": key, "verdict": verdict, "by": by, "on": datetime.now(timezone.utc).date().isoformat(),
            "evidence_sha256": record_sha256(fact)}
    line |= {"reason" if verdict == "rejected" else "note": text} if text else {}
    path = repo / DECISIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    start = b"\n" if path.is_file() and path.read_bytes()[-1:] not in (b"", b"\n") else b""
    with path.open("ab") as out:
        out.write(start + (_dump(line) + "\n").encode("utf-8"))
    return line


def decisions(text: str, warn: Callable[[str], None]) -> dict[str, dict]:
    """The last decision on each key, from the lines of a decisions.jsonl. A line that is no decision is warned of
    and skipped."""
    found = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            d = None
        if not (isinstance(d, dict) and d.get("v") == 1 and d.get("verdict") in VERDICTS
                and all(isinstance(d.get(k), str) and d[k] for k in ("key", "by", "on", "evidence_sha256"))):
            warn(f"{DECISIONS.as_posix()} line {n} is not a decision; skipped")
            continue
        found[d["key"]] = d
    return found


# ---------------------------------------------------------------- the build
def apply(emit, paths: Sequence[str], root: Path) -> None:
    """Step 5 of the build: the facts of each snapshot in paths (repo-relative) that a decision or their status
    lets reach the graph, written through emit."""
    if not paths:
        return
    decided: dict[str, dict] = {}
    if (root / DECISIONS).is_file():
        data = (root / DECISIONS).read_bytes()
        emit.input(DECISIONS.as_posix(), data)
        decided = decisions(data.decode("utf-8", "replace"), emit.warn)
    for path in paths:
        file = root / path
        if not file.is_file():
            emit.warn(f"inferred snapshot {path} does not exist")
            continue
        data = file.read_bytes()
        emit.input(path, data)
        try:
            facts = load(data.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            emit.warn(f"{path}: unreadable snapshot ({exc})")
            continue
        for fact in facts:
            if isinstance(fact, dict) and all(isinstance(fact.get(k), str) for k in
                                              ("key", "kind", "target", "value", "status")):
                _apply(emit, fact, decided.get(fact["key"]), path)
            else:
                emit.warn(f"{path}: a fact without key, kind, target, value and status; skipped")


def _apply(emit, fact: dict, decision: dict | None, path: str) -> None:
    onto, key, kind, target, value = emit.onto, fact["key"], fact["kind"], fact["target"], fact["value"]
    if decision is not None and decision["evidence_sha256"] != record_sha256(fact):
        emit.warn(f"{'certification' if decision['verdict'] == 'certified' else 'rejection'} lapsed: {key}")
        decision = None
    if kind not in KINDS or target not in onto.nodes:
        emit.warn(f"{path}: {key} has {'no node to apply to' if kind in KINDS else 'an unknown kind'}; skipped")
        return
    prov = {"source": "autoontology", "ref": key}
    if kind == "term":
        ends = (f"Term:{value}", "denotes", target)
    elif kind == "join":
        referenced = onto.nodes.get(value, {}).get("props", {}).get("entity")
        ends = (target, "linksTo", f"Entity:{referenced or value.removeprefix('Field:').rpartition('.')[0]}")
    else:
        ends = (target, kind, value)
    if decision is not None and decision["verdict"] == "rejected":
        reason = decision.get("reason")
        emit.drop(*ends, f"rejected by {decision['by']} on {decision['on']}" + (f": {reason}" if reason else ""), prov)
        return
    if decision is not None:
        status, prov = "certified", prov | {"approver": decision["by"]}
    elif fact["status"] == "confirmed" and kind in ("join", "pii"):
        status = "confirmed"
    else:
        return  # a proposed fact reaches only the review queue (SPEC.md section 3.5)
    props = onto.nodes[target]["props"]
    if kind == "term":
        onto.add_node(ends[0], label=value, prov=prov, status=status,
                      props={"name": value} | {k: fact[k] for k in ("description", "synonyms") if fact.get(k)})
        onto.add_edge(*ends, prov=prov, status=status)
        synonyms = props.get("synonyms") or []
        props["synonyms"] = sorted({*([synonyms] if isinstance(synonyms, str) else synonyms), value})
    elif kind == "description":
        props["description"] = value
    elif kind == "pii":
        if decision is not None or not props.get("pii"):
            props["pii"], props["pii_from"] = value, "autoontology.certified" if decision else "autoontology.rules"
    else:  # join
        if ends[2] not in onto.nodes:
            emit.warn(f"{path}: {key} links to {ends[2]}, which this build does not have; skipped")
            return
        if ends not in onto.edges:  # a declared key keeps its own record
            onto.add_edge(*ends, prov=prov | {"evidence": fact.get("evidence")}, status=status)
    onto.rev += 1  # props changed in place: query.py keys its index on rev


def _read(path: Path) -> bytes:
    """A committed file with LF line ends, as git commits it."""
    if not path.is_file():
        raise FileNotFoundError(f"no {path.as_posix()}")
    return path.read_bytes().replace(b"\r\n", b"\n")


def _json(data: bytes, path: Path) -> dict:
    try:
        found = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f"{path.as_posix()} does not read as JSON: {exc}") from None
    if not isinstance(found, dict):
        raise ValueError(f"{path.as_posix()} is not a JSON object")
    return found


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dump(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)
