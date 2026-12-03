"""A short ontology brief for an agent prompt: matched entities, key fields, handlers, contracts, tests; and the impact
text, the reach of the concepts a text names. Both print in the words of the first enabled adapter."""

from __future__ import annotations

import math

from .query import concepts_for_text, fields_for_text, impact, roles_for_text
from .store import Ontology
from .words import NEUTRAL_WORDS, show_id

CHARS_PER_TOKEN = 4
TITLE = "Ontology brief (statuses other than confirmed are marked):"
MAX_LINE = 160
PER_SECTION = 8
NO_MATCH = "No ontology concept matched this item."


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def brief(onto: Ontology, work_item_text: str, max_tokens: int = 400, words: dict[str, str] | None = None) -> str:
    """At most max_tokens (estimated as chars / 4) of context for a work item, or "" if nothing matched.

    Sections in priority order: entities, Fields, Roles, Handlers, Contracts, Tests, Requirements. Lines are taken
    round-robin (the first line of every section, then the second, ...) so a tight budget still shows a little of
    each; a line that does not fit is skipped and shorter later lines may still fit. words: the adapter's words
    (adapters.words), NEUTRAL_WORDS when None.
    """
    scored = concepts_for_text(onto, work_item_text, limit=12)
    return _fit(_sections(onto, scored, work_item_text, words or NEUTRAL_WORDS), max(0, max_tokens) * CHARS_PER_TOKEN)


def impact_text(onto: Ontology, text: str, max_tokens: int = 400, words: dict[str, str] | None = None) -> str:
    """The reach (impact) of the three concepts that best match text, one line each, cut to max_tokens."""
    hits = [nid for nid, _ in concepts_for_text(onto, text, limit=3)]
    return impact_lines([impact(onto, nid) for nid in hits], max_tokens, words or NEUTRAL_WORDS,
                        [_own(onto, nid) for nid in hits])


def impact_lines(reports: list[dict], max_tokens: int, words: dict[str, str],
                 own: list[set[str]] | None = None) -> str:
    """One line per concept. Each list is in hop order (impact), and the text keeps the first n ids of every list
    for the largest n that fits max_tokens (characters / 4); a cut list says how many it left out, and puts the
    concept's own ids (own, one set per report) first, in hop order among themselves. Entity and Event ids, and the
    entities list, are named in words."""
    if not reports:
        return NO_MATCH
    own = own or [set()] * len(reports)

    def text(n: int) -> str:
        lines = []
        for report, mine in zip(reports, own, strict=True):
            parts = [f"{words['entities_key'] if key == 'entities' else key} "
                     + ", ".join([show_id(v, words) for v in _first(values, n, mine)]
                                 + ([f"{len(values) - n} more"] if len(values) > n else []))
                     for key, values in report.items() if key != "node" and values]
            lines.append(f"- {show_id(report['node'], words)}: " + ("; ".join(parts) or "nothing else reachable"))
        return "\n".join(lines)

    budget, best = max_tokens * CHARS_PER_TOKEN, text(0)
    # ponytail: renders once per n, fine for three concepts; bisect n if reports grow long
    for n in range(1, max((len(v) for r in reports for k, v in r.items() if k != "node"), default=0) + 1):
        if len(candidate := text(n)) > budget:
            break
        best = candidate
    return best if len(best) <= budget else best[:budget - 3] + "..."


def _first(values: list[str], n: int, own: set[str]) -> list[str]:
    """The first n of values. When that cuts the list, own ids come first: a mixin method that serves every model
    puts each model at the queried model's hop, and in id order they can fill the cut."""
    return (sorted(values, key=lambda v: v not in own) if len(values) > n else values)[:n]


def _own(onto: Ontology, nid: str) -> set[str]:
    """A concept's own ids: the node, its entity (itself, or a field's), that entity's child entities, and the fields
    of them all."""
    node = onto.nodes[nid]
    entity = nid if node["cls"] == "Entity" else f"Entity:{node['props'].get('entity')}"
    if node["cls"] not in ("Entity", "Field") or entity not in onto.nodes:
        return {nid}
    entities = {entity} | {e["dst"] for e in onto.out(entity, "hasChild")}
    return {nid} | entities | {e["dst"] for x in entities for e in onto.out(x, "hasField")}


def _sections(onto: Ontology, scored: list[tuple[str, float]], text: str,
              words: dict[str, str]) -> list[tuple[str, list[str]]]:
    hits = [nid for nid, _ in scored]
    entities: list[str] = []
    fields: list[str] = []
    reqs: list[str] = []
    for nid in hits:
        node = onto.nodes[nid]
        if node["cls"] == "Entity":
            _add(entities, nid)
        elif node["cls"] == "Field":
            _add(fields, nid)
            owner = f"Entity:{node['props'].get('entity')}"
            if owner in onto.nodes:
                _add(entities, owner)
        elif node["cls"] in ("Requirement", "DecisionCard"):
            _add(reqs, nid)

    # Two-step retrieval: the best-matching entities first, then their own fields ranked by the text's terms.
    best = max((s for nid, s in scored if nid.startswith("Entity:")), default=0.0)
    primary = [nid for nid, s in scored if nid.startswith("Entity:") and best and s >= 0.85 * best]
    scoped = [f for f, _ in fields_for_text(onto, primary, text)] if text else []
    fields = scoped + [f for f in fields if f not in scoped]
    roles = roles_for_text(onto, text, words["pseudo_roles"].splitlines()) if text else []
    # Focus entities (the primary matches and the owners of the ranked fields) come first and are the only ones
    # whose handlers and implementations are listed; weaker matches follow in the entities section.
    focus: list[str] = []
    for eid in primary + [f"Entity:{onto.nodes[f]['props'].get('entity')}" for f in scoped]:
        if eid in onto.nodes:
            _add(focus, eid)
    entities = focus + [e for e in entities if e not in focus] if focus else entities

    handlers: list[tuple[str, str, str]] = []  # (symbol, event, edge status)
    implementations: list[tuple[str, str]] = []
    for eid in (focus or entities):
        for on in onto.inn(eid, "on"):
            handlers += [(h["src"], on["src"], h["status"]) for h in onto.inn(on["src"], "handles")]
        implementations += [(c["src"], eid) for c in onto.inn(eid, "implements")]
    symbols = {s for s, _, _ in handlers}
    for sym in sorted(symbols):
        for e in onto.out(sym):
            if e["rel"] in ("readsField", "writesField") and e["dst"] in onto.nodes:
                _add(fields, e["dst"])

    near = symbols | {c["dst"] for s in symbols for c in onto.out(s, "calls")}
    contracts: list[str] = []
    for sym in sorted(near):
        for c in onto.inn(sym, "constrains"):
            _add(contracts, c["src"])
    for rid in reqs:
        for c in onto.out(rid, "refinedBy"):
            _add(contracts, c["dst"])
    for cid in contracts:
        for r in onto.inn(cid, "refinedBy"):
            _add(reqs, r["src"])

    items = {onto.nodes[c]["props"].get("item") for c in contracts if c in onto.nodes}
    checked = contracts + [t["id"] for t in onto.nodes_of("Trusted") if t["props"].get("item") in items]
    tests: list[str] = []
    for target in checked:
        for t in onto.inn(target, "verifies"):
            _add(tests, t["src"])

    return [
        (words["Entities"], [_entity_line(onto.nodes[e], words) for e in entities]),
        ("Fields", [_field_line(onto.nodes[f]) for f in fields]),
        ("Roles", [f"- {r.split(':', 1)[1]}" for r in roles]),
        ("Handlers", [f"- {s.split(':', 1)[1]} on {ev.split(':', 1)[1]}{_mark(st)}" for s, ev, st in handlers]
         + [f"- {s.split(':', 1)[1]} ({words['implements_note']} {e.split(':', 1)[1]})"
            for s, e in implementations]),
        ("Contracts", [_contract_line(onto.nodes[c]) for c in contracts if c in onto.nodes]),
        ("Tests", [f"- {t.split(':', 1)[1]}{_mark(onto.nodes[t]['status'])}" for t in tests if t in onto.nodes]),
        ("Requirements", [_requirement_line(onto.nodes[r]) for r in reqs if r in onto.nodes]),
    ]


def _add(seq: list[str], item: str) -> None:
    if item not in seq:
        seq.append(item)


def _mark(status: str) -> str:
    return "" if status == "confirmed" else f" [{status}]"


def _entity_line(node: dict, words: dict[str, str]) -> str:
    props = node["props"]
    notes = [f"module {props['module']}"] if props.get("module") else []
    notes += [words["lockable"]] * bool(props.get("lockable")) + [words["child"]] * bool(props.get("child"))
    notes += ["metadata not loaded"] * bool(props.get("stub"))
    return f"- {node['label']}" + (f" ({', '.join(notes)})" if notes else "")


def _field_line(node: dict) -> str:
    props = node["props"]
    line = f"- {props.get('entity')}.{props.get('fieldname')}: {props.get('fieldtype')}"
    if props.get("target"):
        line += f" -> {props['target']}"
    return line + (" (custom)" if props.get("custom") else "")


def _contract_line(node: dict) -> str:
    props = node["props"]
    head = node["id"].split(":", 1)[1] + (f" ({props['requirement']})" if props.get("requirement") else "")
    target = f" on {props['target']}" if props.get("target") else ""
    text = f": {props['text']}" if props.get("text") else f": {props.get('kind', 'clause')}"
    return f"- {head}{target}{text}{_mark(node['status'])}"


def _requirement_line(node: dict) -> str:
    return f"- {node['id'].split(':', 1)[1]}: {node['props'].get('text', node['label'])}{_mark(node['status'])}"


def _clip(line: str) -> str:
    return line if len(line) <= MAX_LINE else line[:MAX_LINE - 3] + "..."


def _fit(sections: list[tuple[str, list[str]]], budget: int) -> str:
    """Join TITLE, headers and lines; the cost of every line is counted exactly (text + newline)."""
    sections = [(name, [_clip(x) for x in lines[:PER_SECTION]]) for name, lines in sections]
    chosen: dict[str, list[str]] = {name: [] for name, _ in sections}
    used = len(TITLE)
    for rank in range(max((len(lines) for _, lines in sections), default=0)):
        for name, lines in sections:
            if rank >= len(lines):
                continue
            cost = len(lines[rank]) + 1 + (0 if chosen[name] else len(name) + 2)  # "\n- ..." (+ "\nName:")
            if used + cost <= budget:
                chosen[name].append(lines[rank])
                used += cost
    if not any(chosen.values()):
        return ""
    out = [TITLE]
    for name, _ in sections:
        if chosen[name]:
            out += [f"{name}:", *chosen[name]]
    return "\n".join(out)
