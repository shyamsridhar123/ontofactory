"""A short ontology brief for an agent prompt: matched DocTypes, key fields, handlers, contracts, tests."""

from __future__ import annotations

import math

from .query import concepts_for_text, fields_for_text, roles_for_text
from .store import Ontology

CHARS_PER_TOKEN = 4
TITLE = "Ontology brief (statuses other than confirmed are marked):"
MAX_LINE = 160
PER_SECTION = 8


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def brief(onto: Ontology, work_item_text: str, max_tokens: int = 400) -> str:
    """At most max_tokens (estimated as chars / 4) of context for a work item, or "" if nothing matched.

    Sections in priority order: DocTypes, Fields, Handlers, Contracts, Tests, Requirements. Lines are
    taken round-robin (the first line of every section, then the second, ...) so a tight budget still
    shows a little of each; a line that does not fit is skipped and shorter later lines may still fit.
    """
    scored = concepts_for_text(onto, work_item_text, limit=12)
    return _fit(_sections(onto, scored, work_item_text), max(0, max_tokens) * CHARS_PER_TOKEN)


def _sections(onto: Ontology, scored: list[tuple[str, float]], text: str = "") -> list[tuple[str, list[str]]]:
    hits = [nid for nid, _ in scored]
    doctypes: list[str] = []
    fields: list[str] = []
    reqs: list[str] = []
    for nid in hits:
        node = onto.nodes[nid]
        if node["cls"] == "DocType":
            _add(doctypes, nid)
        elif node["cls"] == "Field":
            _add(fields, nid)
            owner = f"DocType:{node['props'].get('doctype')}"
            if owner in onto.nodes:
                _add(doctypes, owner)
        elif node["cls"] in ("Requirement", "DecisionCard"):
            _add(reqs, nid)

    # Two-step retrieval: the best-matching DocTypes first, then their own fields ranked by the text's terms.
    best = max((s for nid, s in scored if nid.startswith("DocType:")), default=0.0)
    primary = [nid for nid, s in scored if nid.startswith("DocType:") and best and s >= 0.85 * best]
    scoped = [f for f, _ in fields_for_text(onto, primary, text)] if text else []
    fields = scoped + [f for f in fields if f not in scoped]
    roles = roles_for_text(onto, text) if text else []
    # Focus DocTypes (the primary matches and the owners of the ranked fields) come first and are the only
    # ones whose handlers and controllers are listed; weaker matches follow in the DocTypes section.
    focus: list[str] = []
    for dt in primary + [f"DocType:{onto.nodes[f]['props'].get('doctype')}" for f in scoped]:
        if dt in onto.nodes:
            _add(focus, dt)
    doctypes = focus + [d for d in doctypes if d not in focus] if focus else doctypes

    handlers: list[tuple[str, str, str]] = []  # (symbol, DocEvent, edge status)
    controllers: list[tuple[str, str]] = []
    for dt in (focus or doctypes):
        for on in onto.inn(dt, "on"):
            handlers += [(h["src"], on["src"], h["status"]) for h in onto.inn(on["src"], "handles")]
        controllers += [(c["src"], dt) for c in onto.inn(dt, "implements")]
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
        ("DocTypes", [_doctype_line(onto.nodes[d]) for d in doctypes]),
        ("Fields", [_field_line(onto.nodes[f]) for f in fields]),
        ("Roles", [f"- {r.split(':', 1)[1]}" for r in roles]),
        ("Handlers", [f"- {s.split(':', 1)[1]} on {ev.split(':', 1)[1]}{_mark(st)}" for s, ev, st in handlers]
         + [f"- {s.split(':', 1)[1]} (controller of {dt.split(':', 1)[1]})" for s, dt in controllers]),
        ("Contracts", [_contract_line(onto.nodes[c]) for c in contracts if c in onto.nodes]),
        ("Tests", [f"- {t.split(':', 1)[1]}{_mark(onto.nodes[t]['status'])}" for t in tests if t in onto.nodes]),
        ("Requirements", [_requirement_line(onto.nodes[r]) for r in reqs if r in onto.nodes]),
    ]


def _add(seq: list[str], item: str) -> None:
    if item not in seq:
        seq.append(item)


def _mark(status: str) -> str:
    return "" if status == "confirmed" else f" [{status}]"


def _doctype_line(node: dict) -> str:
    props = node["props"]
    notes = [f"module {props['module']}"] if props.get("module") else []
    notes += ["submittable"] * bool(props.get("is_submittable")) + ["child table"] * bool(props.get("istable"))
    notes += ["metadata not loaded"] * bool(props.get("stub"))
    return f"- {node['label']}" + (f" ({', '.join(notes)})" if notes else "")


def _field_line(node: dict) -> str:
    props = node["props"]
    line = f"- {props.get('doctype')}.{props.get('fieldname')}: {props.get('fieldtype')}"
    if props.get("fieldtype") in ("Link", "Table", "Table MultiSelect") and props.get("options"):
        line += f" -> {props['options']}"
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
