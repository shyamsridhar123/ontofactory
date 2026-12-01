"""Questions over the ontology: concepts named in a text, impact of a change, trace of a requirement."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .store import Ontology

MATCH_CLASSES = ("DocType", "Field", "Role", "Requirement", "DecisionCard")
STOPWORDS = frozenset("""
    a an and are as at be by can for from has have if in into is it its may must need needs no not of
    on or per should than that the then this to was we were when which will with without
""".split())
_WORD = re.compile(r"[a-z0-9]+")


def fold(word: str) -> str:
    """Plural folding: orders -> order, entries -> entry, taxes -> tax, addresses -> address."""
    if len(word) <= 3 or not word.endswith("s"):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith(("ss", "us", "is")):
        return word
    return word[:-1]


def terms(text: str) -> set[str]:
    """Lowercased words of a label, fieldname or sentence (snake_case splits), stopwords out, plurals folded."""
    return {fold(w) for w in _WORD.findall(text.lower()) if w not in STOPWORDS}


@dataclass
class _Index:
    rev: int
    entries: list[tuple[str, frozenset[str], float, str]]  # (node id, terms, norm, owner DocType id or "")
    postings: dict[str, list[int]]
    idf: dict[str, float]
    unseen_idf: float
    doctype_terms: dict[str, tuple[frozenset[str], float]]

    def weight(self, term: str) -> float:
        return self.idf.get(term, self.unseen_idf)

    def cosine(self, node_terms: frozenset[str], norm: float, query: set[str], qnorm: float) -> float:
        shared = sum(self.weight(t) ** 2 for t in node_terms & query)
        return shared / (norm * qnorm) if shared else 0.0


def _node_terms(node: dict) -> frozenset[str]:
    synonyms = node["props"].get("synonyms") or []
    synonyms = [synonyms] if isinstance(synonyms, str) else list(synonyms)
    words = [node["label"], node["props"].get("fieldname", ""), *synonyms]
    return frozenset(t for w in words for t in terms(str(w)))


def _owner(node: dict) -> str:
    doctype = node["props"].get("doctype") if node["cls"] == "Field" else None
    return f"DocType:{doctype}" if doctype else ""


def _index(onto: Ontology) -> _Index:
    cached = getattr(onto, "_concept_index", None)
    if cached is not None and cached.rev == onto.rev:
        return cached
    raw = [(n["id"], _node_terms(n), _owner(n)) for n in onto.nodes.values() if n["cls"] in MATCH_CLASSES]
    df = Counter(t for _, ts, _ in raw for t in ts)
    idf = {t: math.log((1 + len(raw)) / (1 + c)) + 1 for t, c in df.items()}

    def norm(ts: frozenset[str]) -> float:
        return math.sqrt(sum(idf[t] ** 2 for t in ts))

    entries = [(nid, ts, norm(ts), owner) for nid, ts, owner in raw if ts]
    postings: dict[str, list[int]] = {}
    for i, (_, ts, _, _) in enumerate(entries):
        for t in ts:
            postings.setdefault(t, []).append(i)
    doctypes = {nid: (ts, n) for nid, ts, n, _ in entries if nid.startswith("DocType:")}
    index = _Index(onto.rev, entries, postings, idf, math.log(1 + len(raw)) + 1, doctypes)
    onto._concept_index = index
    return index


class Hit(tuple):
    """A concepts_for_text hit, (node id, score), that also keeps the node's props["fieldtype"] (a Field's; None for
    other nodes): the typed-fact rule (router/policy.py) reads it, since a Field's id does not say it holds money."""

    fieldtype: str | None = None


def concepts_for_text(onto: Ontology, text: str, limit: int = 10, *, whole: bool = False) -> list[tuple[str, float]]:
    """[(node_id, score)] best first, score in (0, 1], each a Hit that keeps the node's fieldtype.

    Matches DocType, Field, Role, Requirement and DecisionCard nodes on their label, Field fieldname
    and props["synonyms"], case- and plural-folded, as idf-weighted cosine similarity. When the text
    names a DocType, a field's score is scaled by 0.5 + 0.5 * (its DocType's score / the best DocType
    score), so 'customer' on the named DocType outranks the same field elsewhere. Ties sort by id.
    whole keeps only the hits whose whole name the text says (scores unchanged): every word of the node's name is in
    the text, as a phrase (in order and side by side, stopwords aside) for a multi-word DocType or Role, and a Field
    counts only on the DocType the text names best of those it names whole. The router reads these
    (router/state.routing_hits).
    """
    index = _index(onto)
    query = terms(text)
    if not query:
        return []
    qnorm = math.sqrt(sum(index.weight(t) ** 2 for t in query))

    def score(entry_terms: frozenset[str], norm: float) -> float:
        return index.cosine(entry_terms, norm, query, qnorm)

    candidates = [index.entries[i] for i in sorted({i for t in query for i in index.postings.get(t, ())})]
    owners = {e[3] for e in candidates if e[3]}
    owner_scores = {o: score(*index.doctype_terms[o]) for o in owners if o in index.doctype_terms}
    best_doctype = max([score(ts, n) for nid, ts, n, _ in candidates if nid.startswith("DocType:")], default=0.0)
    if whole:
        said = _words(text)
        whole_hit = {nid for nid, ts, _, _ in candidates if ts <= query and _said(onto.nodes[nid], said)}
        named = {nid: score(ts, n) for nid, ts, n, _ in candidates if nid in whole_hit and nid.startswith("DocType:")}
        top = max(named.values(), default=0.0)
        best_named = {d for d, s in named.items() if s == top}
    hits = []
    for nid, node_terms, norm, owner in candidates:
        value = score(node_terms, norm)
        scaled = bool(owner and best_doctype) and owner_scores.get(owner, 0.0) != best_doctype
        if scaled:
            value *= 0.5 + 0.5 * owner_scores.get(owner, 0.0) / best_doctype
        if whole and (nid not in whole_hit or owner and owner not in best_named):
            continue
        if round(value, 4) > 0:
            hit = Hit((nid, round(value, 4)))
            hit.fieldtype = onto.nodes[nid]["props"].get("fieldtype")
            hits.append(hit)
    hits.sort(key=lambda h: (-h[1], h[0]))
    return hits[:max(0, limit)]


def _words(text: str) -> list[str]:
    """The text's words in order, as terms() folds them, stopwords out."""
    return [fold(w) for w in _WORD.findall(text.lower()) if w not in STOPWORDS]


def _said(node: dict, words: list[str]) -> bool:
    """A DocType or Role with a multi-word name is said only as a phrase: "Sales" in a signature and "order" as a
    verb do not name Sales Order. Any other node has no phrase to say."""
    name = _words(node["label"]) if node["cls"] in ("DocType", "Role") else []
    return len(name) < 2 or any(words[i:i + len(name)] == name for i in range(len(words) - len(name) + 1))


def fields_for_text(onto: Ontology, doctype_ids: list[str], text: str, limit: int = 8) -> list[tuple[str, float]]:
    """[(field id, score)] for fields of the given DocTypes and their child tables that share a term with text.

    Two-step retrieval, as NVIDIA Auto Ontology does with terms and then columns: the caller picks the
    DocTypes (best first), and this ranks their fields by the idf weight of the text terms each field's label
    and fieldname contain. Terms from the first line (the issue title) count double. Words of the DocType
    names themselves ("sales", "order") do not count, so a field does not match only because the text names
    its DocType. A child table's fields score at 0.6 of the parent's, and ties keep the callers' DocType order.
    """
    index = _index(onto)
    scope: list[tuple[str, float, int]] = []  # (doctype id, factor, rank)
    for dt in doctype_ids:
        if dt in onto.nodes and dt not in {d for d, _, _ in scope}:
            scope.append((dt, 1.0, len(scope)))
            for e in onto.out(dt, "hasChild"):
                if e["dst"] in onto.nodes and e["dst"] not in {d for d, _, _ in scope}:
                    scope.append((e["dst"], 0.6, len(scope)))
    own = set().union(*(terms(onto.nodes[d]["label"]) for d, _, _ in scope))
    lines = [ln for ln in text.splitlines() if ln.strip()]
    title = terms(lines[0]) if lines else set()
    useful = terms(text) - own
    hits = []
    for dt, factor, rank in scope:
        for e in onto.out(dt, "hasField"):
            node = onto.nodes.get(e["dst"])
            shared = _node_terms(node) & useful if node else frozenset()
            if shared:
                value = factor * sum(index.weight(t) * (2 if t in title else 1) for t in shared)
                hits.append((node["id"], round(value, 4), rank))
    hits.sort(key=lambda h: (-h[1], h[2], h[0]))
    return [(fid, score) for fid, score, _ in hits[:max(0, limit)]]


PSEUDO_ROLES = frozenset({"All", "Guest"})


def roles_for_text(onto: Ontology, text: str) -> list[str]:
    """Roles whose whole name appears in the text: "Sales Manager" matches it, "Item Manager" does not.
    Frappe's pseudo-roles All and Guest never match."""
    query = terms(text)
    return sorted(n["id"] for n in onto.nodes_of("Role")
                  if n["label"] not in PSEUDO_ROLES and (words := terms(n["label"])) and words <= query)


def neighbors(onto: Ontology, node_id: str, rel: str | None = None) -> list[str]:
    """Ids linked to node_id in either direction, optionally through one relation."""
    return sorted({e["dst"] for e in onto.out(node_id, rel)} | {e["src"] for e in onto.inn(node_id, rel)})


def impact(onto: Ontology, node_id: str, depth: int = 3) -> dict:
    """What a change to node_id reaches: symbols involved (the node or the symbols touching it), their
    callers up to `depth` hops, the DocTypes and fields they touch, and the contracts, requirements and
    tests that constrain or check them. Works for Symbol, DocType, Field, Contract and Requirement.
    Each list is ordered by hop count, the nearest first (a symbol's own hop, or the hop of the nearest
    symbol, field, DocType or contract that reaches it), then by id."""
    node = onto.get(node_id)
    if node is None:
        raise KeyError(node_id)
    seeds = _seed_symbols(onto, node)
    hop = {**_callers(onto, seeds, depth), **dict.fromkeys(seeds, 0)}  # symbol -> hops from the node
    doctypes = {node_id: 0} if node["cls"] == "DocType" else {}
    fields = {node_id: 0} if node["cls"] == "Field" else {}
    contracts = {node_id: 0} if node["cls"] == "Contract" else {}
    for sym, h in hop.items():
        for e in onto.out(sym):
            if e["rel"] == "implements":
                _near(doctypes, [e["dst"]], h)
            elif e["rel"] == "handles":
                _near(doctypes, [x["dst"] for x in onto.out(e["dst"], "on")], h)
            elif e["rel"] in ("readsField", "writesField"):
                _near(fields, [e["dst"]], h)
        _near(contracts, [e["src"] for e in onto.inn(sym, "constrains")], h)
    for f, h in list(fields.items()):
        _near(doctypes, [e["src"] for e in onto.inn(f, "hasField")], h)
    _near(contracts, [e["dst"] for e in onto.out(node_id, "refinedBy")], 0)
    requirements: dict[str, int] = {}
    for x, h in [*contracts.items(), *doctypes.items(), *fields.items()]:
        _near(requirements, [e["src"] for e in onto.inn(x, "refinedBy" if x in contracts else "concerns")], h)
    trusted: dict[str, int] = {}
    for sym, h in hop.items():
        _near(trusted, [e["src"] for e in onto.inn(sym, "guards")], h)
    tests: dict[str, int] = {}
    for x, h in [*contracts.items(), *trusted.items()]:
        _near(tests, [e["src"] for e in onto.inn(x, "verifies")], h)
    return {
        "node": node_id, "callers": _nearest({s: h for s, h in hop.items() if s not in seeds}),
        "symbols": _nearest(hop), "doctypes": _nearest(doctypes), "fields": _nearest(fields),
        "requirements": _nearest(requirements), "contracts": _nearest(contracts), "tests": _nearest(tests),
    }


def _near(found: dict[str, int], ids: list[str], hops: int) -> None:
    """Record each id at hops unless it was already reached in fewer."""
    for x in ids:
        if hops < found.get(x, hops + 1):
            found[x] = hops


def _nearest(found: dict[str, int]) -> list[str]:
    return sorted(found, key=lambda x: (found[x], x))


def _seed_symbols(onto: Ontology, node: dict) -> set[str]:
    nid, cls = node["id"], node["cls"]
    if cls == "Symbol":
        return {nid}
    if cls == "Field":
        return {e["src"] for e in onto.inn(nid) if e["rel"] in ("readsField", "writesField")}
    if cls == "DocType":
        found = {e["src"] for e in onto.inn(nid, "implements")}
        found |= {h["src"] for ev in onto.inn(nid, "on") for h in onto.inn(ev["src"], "handles")}
        for f in onto.out(nid, "hasField"):
            found |= _seed_symbols(onto, onto.nodes[f["dst"]]) if f["dst"] in onto.nodes else set()
        return found
    if cls == "Contract":
        return {e["dst"] for e in onto.out(nid, "constrains")}
    if cls == "Requirement":
        return {s["dst"] for c in onto.out(nid, "refinedBy") for s in onto.out(c["dst"], "constrains")}
    return set()


def _callers(onto: Ontology, seeds: set[str], depth: int) -> dict[str, int]:
    """Callers over confirmed calls edges only, each with its hop count: an unchecked edge never reaches a
    prompt as fact."""
    found: dict[str, int] = {}
    frontier = set(seeds)
    for hops in range(1, max(0, depth) + 1):
        frontier = {e["src"] for s in frontier for e in onto.inn(s, "calls")
                    if e["status"] in ("confirmed", "certified")} - found.keys() - seeds
        if not frontier:
            break
        found.update(dict.fromkeys(frontier, hops))
    return found


def trace(onto: Ontology, requirement_id: str) -> dict:
    """A requirement with its work items, decision cards, receipts, concerns and, per contract, the
    constrained symbols, tests and verification results."""
    req = onto.get(requirement_id)
    if req is None:
        raise KeyError(requirement_id)
    contracts = []
    for e in onto.out(requirement_id, "refinedBy"):
        cid = e["dst"]
        contract = onto.get(cid) or {"status": "missing", "props": {}}
        contracts.append({
            "id": cid,
            "status": contract["status"],
            "text": contract["props"].get("text", ""),
            "symbols": [x["dst"] for x in onto.out(cid, "constrains")],
            "tests": [x["src"] for x in onto.inn(cid, "verifies")],
            "verifications": [{"id": x["src"], "status": _props(onto, x["src"]).get("status", "")}
                              for x in onto.inn(cid, "evidences")],
        })
    return {
        "requirement": requirement_id,
        "text": req["props"].get("text", req["label"]),
        "status": req["status"],
        "work_items": [e["src"] for e in onto.inn(requirement_id, "states")],
        "decision_cards": [e["src"] for e in onto.inn(requirement_id, "resolves")],
        "receipts": [e["src"] for e in onto.inn(requirement_id, "covers")],
        "concerns": [e["dst"] for e in onto.out(requirement_id, "concerns")],
        "contracts": contracts,
    }


def _props(onto: Ontology, node_id: str) -> dict:
    node = onto.get(node_id)
    return node["props"] if node else {}


def summary(onto: Ontology) -> dict:
    """stats() plus validation problems and the build's drop report, as plain JSON-ready values."""
    problems = onto.validate()
    dropped = onto.report.get("dropped", [])
    return onto.stats() | {
        "problems": len(problems),
        "problem_examples": problems[:5],
        "dropped": len(dropped),
        "dropped_by_relation": dict(sorted(Counter(d["rel"] for d in dropped).items())),
        "warnings": len(onto.report.get("warnings", [])),
    }
