"""Ontology graph store: typed nodes and edges with provenance, status and confidence."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from .schema import CLASSES, REQUIRED_PROPS, SCHEMA_VERSION, SEMTYPES, STATUS_RANK, STATUSES, split_id, validate_triple

EdgeKey = tuple[str, str, str]


class Ontology:
    """Node: {id, cls, label, props, prov, status, confidence}; edge: {src, rel, dst, prov, status, confidence}.

    Re-adding an existing node or edge merges into it: props update, a given label replaces, status and
    confidence only rise (ambiguous < proposed < confirmed < certified), and a given prov replaces the
    old one unless it comes with a lower status. Insertion does not check the schema; validate() does.
    `report` holds what build dropped and warned about ({"dropped": [...], "warnings": [...]}), and `meta` what made
    the graph ({"adapters": {name: VERSION}}).
    """

    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.edges: dict[EdgeKey, dict] = {}
        self.report: dict[str, list] = {"dropped": [], "warnings": []}
        self.meta: dict = {}
        self.rev = 0  # bumped on every add; query.py keys its cache on it
        self._out: dict[str, dict[EdgeKey, dict]] = {}
        self._in: dict[str, dict[EdgeKey, dict]] = {}

    def add_node(self, id: str, cls: str | None = None, label: str | None = None, props: dict | None = None,
                 prov: dict | None = None, status: str = "confirmed", confidence: float = 1.0) -> dict:
        prefix, key = split_id(id)
        if cls and cls != prefix:
            raise ValueError(f"node id {id!r} does not start with class {cls!r}")
        new = {"id": id, "cls": prefix, "label": label or key, "props": dict(props or {}),
               "prov": _prov(prov), "status": _status(status), "confidence": float(confidence)}
        self.rev += 1
        old = self.nodes.get(id)
        if old is None:
            self.nodes[id] = new
            return new
        old["props"].update(new["props"])
        if label:
            old["label"] = label
        _merge(old, new, prov is not None)
        return old

    def add_edge(self, src: str, rel: str, dst: str, prov: dict | None = None, status: str = "confirmed",
                 confidence: float = 1.0) -> dict:
        key = (src, rel, dst)
        new = {"src": src, "rel": rel, "dst": dst, "prov": _prov(prov), "status": _status(status),
               "confidence": float(confidence)}
        self.rev += 1
        old = self.edges.get(key)
        if old is None:
            self.edges[key] = new
            self._out.setdefault(src, {})[key] = new
            self._in.setdefault(dst, {})[key] = new
            return new
        _merge(old, new, prov is not None)
        return old

    def get(self, id: str) -> dict | None:
        """The stored node dict (live, not a copy), or None."""
        return self.nodes.get(id)

    def remove_edge(self, src: str, rel: str, dst: str) -> dict | None:
        """Drop an edge (build's confirm-or-drop rule); returns it, or None when absent."""
        key = (src, rel, dst)
        edge = self.edges.pop(key, None)
        if edge is not None:
            self._out[src].pop(key, None)
            self._in[dst].pop(key, None)
            self.rev += 1
        return edge

    def out(self, id: str, rel: str | None = None) -> list[dict]:
        """Outgoing edge dicts of a node, sorted by (rel, dst)."""
        return _pick(self._out.get(id, {}), rel)

    def inn(self, id: str, rel: str | None = None) -> list[dict]:
        """Incoming edge dicts of a node, sorted by (src, rel)."""
        return _pick(self._in.get(id, {}), rel)

    def nodes_of(self, cls: str) -> list[dict]:
        return [self.nodes[k] for k in sorted(self.nodes) if self.nodes[k]["cls"] == cls]

    def validate(self) -> list[str]:
        problems: list[str] = []
        for nid in sorted(self.nodes):
            node = self.nodes[nid]
            name = f"node {nid!r}"
            if not split_id(nid)[1]:
                problems.append(f"{name}: id is not 'Class:key'")
            if node["cls"] not in CLASSES:
                problems.append(f"{name}: unknown class {node['cls']!r}")
            missing = [p for p in REQUIRED_PROPS.get(node["cls"], ()) if node["props"].get(p) in (None, "")]
            if missing:
                problems.append(f"{name}: missing required props {missing}")
            problems += _check(name, node)
            if node["cls"] == "Field":
                problems += _field(name, node, self._in.get(nid, {}))
        for key in sorted(self.edges):
            edge = self.edges[key]
            name = f"edge {edge['src']} -{edge['rel']}-> {edge['dst']}"
            src, dst = self.nodes.get(edge["src"]), self.nodes.get(edge["dst"])
            if src is None or dst is None:
                problems.append(f"{name}: endpoint node missing")
            elif not validate_triple(src["cls"], edge["rel"], dst["cls"]):
                problems.append(f"{name}: ({src['cls']}, {edge['rel']}, {dst['cls']}) is not an allowed triple")
            problems += _check(name, edge)
        return problems

    def save(self, path: str | Path) -> None:
        """One record per line, records sorted by id / (src, rel, dst): the same graph saves to the same bytes."""
        report = {
            "dropped": sorted(self.report.get("dropped", []), key=_dump),
            "warnings": sorted(self.report.get("warnings", [])),
        }
        nodes = ",\n".join(_dump(self.nodes[k]) for k in sorted(self.nodes))
        edges = ",\n".join(_dump(self.edges[k]) for k in sorted(self.edges))
        text = (f'{{"version": {SCHEMA_VERSION},\n"meta": {_dump(self.meta)},\n"report": {_dump(report)},\n'
                f'"nodes": [\n{nodes}\n],\n"edges": [\n{edges}\n]}}\n')
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    @classmethod
    def load(cls, path: str | Path) -> Ontology:
        """Returns a new Ontology; it does not fill the instance it is called on. A file of an older version is
        migrated first (migrate)."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("version", 1) != SCHEMA_VERSION:
            data = migrate(data)
        onto = cls()
        for n in data.get("nodes", []):
            onto.add_node(n["id"], n.get("cls"), n.get("label"), n.get("props"), n.get("prov"),
                          n.get("status", "confirmed"), n.get("confidence", 1.0))
        for e in data.get("edges", []):
            onto.add_edge(e["src"], e["rel"], e["dst"], e.get("prov"), e.get("status", "confirmed"),
                          e.get("confidence", 1.0))
        report = data.get("report") or {}
        onto.report = {"dropped": list(report.get("dropped", [])), "warnings": list(report.get("warnings", []))}
        onto.meta = dict(data.get("meta") or {})
        return onto

    def stats(self) -> dict:
        return {
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "classes": _count(n["cls"] for n in self.nodes.values()),
            "relations": _count(e["rel"] for e in self.edges.values()),
            "node_status": _count(n["status"] for n in self.nodes.values()),
            "edge_status": _count(e["status"] for e in self.edges.values()),
        }

    def merge(self, other: Ontology, *, exclude: frozenset[str] = frozenset()) -> Ontology:
        """Upsert `other`, omitting excluded nodes and their incident edges; returns self."""
        for n in other.nodes.values():
            if n["id"] not in exclude:
                self.add_node(n["id"], n["cls"], n["label"], n["props"], n["prov"], n["status"], n["confidence"])
        for e in other.edges.values():
            if e["src"] not in exclude and e["dst"] not in exclude:
                self.add_edge(e["src"], e["rel"], e["dst"], e["prov"], e["status"], e["confidence"])
        for part in ("dropped", "warnings"):
            mine = self.report.setdefault(part, [])
            mine += [x for x in other.report.get(part, []) if x not in mine]
        return self


def migrate(data: dict) -> dict:
    """A saved ontology of an older version as this version: renamed by the adapter that claims it, then given the
    props the build computes (ontofactory.adapters.migrate)."""
    from ontofactory.adapters import migrate as through_adapters

    return through_adapters(data)


def _field(name: str, node: dict, owners: dict) -> list[str]:
    """A Field's semtype is one of SEMTYPES, and exactly one hasField edge, from any node, owns it."""
    problems = []
    semtype = node["props"].get("semtype")
    if semtype not in (None, "") and semtype not in SEMTYPES:
        problems.append(f"{name}: semtype {semtype!r} is not one of SEMTYPES")
    count = sum(1 for key in owners if key[1] == "hasField")
    if count != 1:
        problems.append(f"{name}: {count} hasField owners, not 1")
    return problems


def _status(status: str) -> str:
    if status not in STATUS_RANK:
        raise ValueError(f"unknown status {status!r}; expected one of {STATUSES}")
    return status


def _prov(prov: dict | None) -> dict:
    return {"source": "", "ref": ""} | dict(prov or {})


def _merge(old: dict, new: dict, prov_given: bool) -> None:
    rising = STATUS_RANK[new["status"]] >= STATUS_RANK[old["status"]]
    if prov_given and rising:
        old["prov"] = new["prov"]
    if rising:
        old["status"] = new["status"]
    old["confidence"] = max(old["confidence"], new["confidence"])


def _pick(edges: dict[EdgeKey, dict], rel: str | None) -> list[dict]:
    return [edges[k] for k in sorted(edges) if rel is None or k[1] == rel]


def _check(name: str, rec: dict) -> list[str]:
    problems = []
    if rec["status"] not in STATUS_RANK:
        problems.append(f"{name}: unknown status {rec['status']!r}")
    if not 0.0 <= rec["confidence"] <= 1.0:
        problems.append(f"{name}: confidence {rec['confidence']} outside [0, 1]")
    if rec["status"] == "certified" and not rec["prov"].get("approver"):
        problems.append(f"{name}: certified without a recorded approver (prov.approver)")
    return problems


def _count(values: Iterable[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _dump(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)
