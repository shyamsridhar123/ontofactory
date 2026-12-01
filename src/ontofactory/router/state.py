"""What the routing path reads from the ontology: the concept hits (routing_hits) and the code-graph and ontology facts
Microsoft Decision-1.1 decides the lane from (routing_state).

routing_hits is concepts_for_text(whole=True): a node counts only when the text says its whole name. Every word of
the name is in the text, and for a multi-word DocType or Role in order and side by side, so "Sales" in a signature
line and "order" as a verb do not name Sales Order. A Field counts only on the DocType the text names best of those
it names whole, so a field never brings in a DocType the text does not name. No fixed score can be that floor, since
a score falls as its text grows: the whole name Sales Order scores 0.1402 in LFS-2, 0.1176 in LFS-1, 0.0925 in LFS-3
and 0.0731 in INC-9 (57, 87, 185 and 245 words). A fixed floor that keeps Sales Order in those four Larkspur issues
(0.0731) lets through a median of 22 DocTypes per text over them and replay-1's 60 held-out rows (71 at most), mostly
matched on one word of a longer name; the whole-name rule lets through a median of 2 (5 at most) and keeps Sales Order
in LFS-1, LFS-3 and INC-9, which name it (docs/DESIGN.md, "Router"). Frappe's automatic and catch-all roles
(GENERIC_ROLES) never count: a text says "all", "guests", "employee" or "the desk" for reasons of its own.

routing_state is the work item (id, title, body, labels) and one fact per DocType a routing hit names (a DocType hit,
or the DocType of a Field hit), in the order of the hits: a longer, rarer name scores higher, so _fit drops a fact
named by one common word before one named by a phrase. A fact holds the DocType's DocEvent handlers (the ontology's
handles and on edges) with their confirmed code-graph calls (callees that contracts constrain or that read or write
a field first, then other app code, then framework code); its Currency and Percent fields, and those of other
DocTypes, a child table's, that a handler or a callee reads or writes, the touched ones first and a base_ field that
mirrors another in the company's currency last; the roles that may read, write or submit it; and the first
CONTRACTS_MAX contracts on the handlers and their callees. A DocType that holds no money and runs no handler gets a
fact only when a role the text names may read, write or submit it: on those 64 texts such DocTypes are 64 of the 112
the hits name, most often Page, Report, File and Account, named by words meant another way ("product pages",
"disabled accounts"). A one-word name in an everyday phrase still gets a fact when its DocType has a handler or a
money field ("the user guide" names User, "this item" names Item): 41 of the 48 facts on those texts come from
one-word names. The state is plain JSON, the same on every build, and at most STATE_MAX_CHARS of canonical JSON,
trimmed in a fixed order with what went counted under "trimmed" (_fit).
"""
from __future__ import annotations

import json
import re

from ..ontology.query import concepts_for_text
from .features import label_names

GENERIC_ROLES = ("Role:All", "Role:Guest", "Role:Desk User", "Role:Employee")
STATE_MAX_CHARS = 8000
BODY_KEEP = 2000  # characters of the body _fit keeps while a fact is left to cut
CONTRACTS_MAX = 10
MONEY_FIELDTYPES = ("Currency", "Percent")
PERMISSIONS = {"canRead": "read", "canWrite": "write", "canSubmit": "submit"}
FACT_STATUSES = ("confirmed", "certified")  # an unchecked calls edge is no fact (query._callers)
TRIM = ("money_fields", "contracts", "roles", "calls", "handlers")  # what _fit cuts first, after the body's tail


def canonical(state: dict) -> str:
    """The state as canonical JSON, whose sha256 the route line records as state_sha256."""
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def routing_hits(onto, text: str) -> list:
    """concepts_for_text's hits whose whole name the text says (whole=True), less GENERIC_ROLES, best first."""
    return [h for h in concepts_for_text(onto, text, limit=len(onto.nodes), whole=True) if h[0] not in GENERIC_ROLES]


def routing_state(work_item: dict, onto) -> dict:
    """{"item": {id, title, body, labels}, "facts": [...]} for Decision-1.1, and "trimmed" when _fit cut anything;
    "facts" is [] when onto is None."""
    title, body = str(work_item.get("title") or ""), str(work_item.get("body") or "")
    state = {"item": {"id": str(work_item.get("id") or ""), "title": title, "body": body,
                      "labels": label_names(work_item.get("labels"))}, "facts": []}
    if onto is not None:
        hits = [nid for nid, _ in routing_hits(onto, f"{title}\n\n{body}".strip())]
        roles, named = {nid for nid in hits if nid.startswith("Role:")}, []
        for nid in hits:
            node = onto.nodes[nid]
            doctype = nid if node["cls"] == "DocType" else f"DocType:{node['props'].get('doctype')}" \
                if node["cls"] == "Field" else None
            if doctype in onto.nodes and doctype not in named:
                named.append(doctype)
        state["facts"] = [f for f in (_fact(onto, d) for d in named) if f["handlers"] or f["money_fields"]
                          or roles & {f"Role:{r['role']}" for r in f["roles"]}]
    return _fit(state)


def in_state(state: dict, ids) -> list[str]:
    """The ids (the typed-fact rule's hits) whose Role, or Currency or Percent Field, a fact of the state holds."""
    held = {f"Role:{r['role']}" for f in state["facts"] for r in f["roles"]}
    held |= {f"Field:{m['field']}" if "." in m["field"] else f"Field:{f['doctype']}.{m['field']}"
             for f in state["facts"] for m in f["money_fields"]}
    return [i for i in ids if i in held]


def _fact(onto, doctype: str) -> dict:
    events: dict[str, list[str]] = {}
    for on in onto.inn(doctype, "on"):
        for handles in onto.inn(on["src"], "handles"):
            events.setdefault(handles["src"], []).append(onto.nodes[on["src"]]["props"]["event"])
    handlers, touched, contracts = [], {}, {}
    for handler in sorted(events):
        calls = sorted((e["dst"] for e in onto.out(handler, "calls") if e["status"] in FACT_STATUSES),
                       key=lambda s: (_rank(onto, s), s))
        handlers.append({"handler": _name(handler), "events": sorted(events[handler]),
                         "calls": [_name(c) for c in calls]})
        for symbol in (handler, *calls):
            for e in onto.out(symbol):
                if e["rel"] in ("readsField", "writesField"):
                    by = "read_by" if e["rel"] == "readsField" else "written_by"
                    touched.setdefault(e["dst"], {}).setdefault(by, set()).add(_name(symbol))
            for e in sorted(onto.inn(symbol, "constrains"), key=lambda e: _natural(e["src"])):
                contracts.setdefault(e["src"], symbol)
    own = [e["dst"] for e in onto.out(doctype, "hasField") if _money(onto, e["dst"])]
    fieldnames = {onto.nodes[f]["props"]["fieldname"] for f in own}
    money = own + sorted(f for f in touched if f not in own and _money(onto, f))  # another DocType's, a child table's

    def mirror(field: str) -> bool:  # base_grand_total: grand_total in the company's currency
        name = onto.nodes[field]["props"]["fieldname"]
        return field in own and name.startswith("base_") and name[5:] in fieldnames

    roles: dict[str, list[str]] = {}
    for rel, permission in PERMISSIONS.items():
        for e in onto.inn(doctype, rel):
            roles.setdefault(e["src"], []).append(permission)
    return {
        "doctype": _name(doctype),
        "handlers": handlers,
        "money_fields": [{"field": onto.nodes[f]["props"]["fieldname"] if f in own else _name(f),
                          "label": onto.nodes[f]["label"], "fieldtype": onto.nodes[f]["props"]["fieldtype"],
                          **{by: sorted(names) for by, names in touched.get(f, {}).items()}}
                         for f in sorted(money, key=lambda f: (f not in touched, mirror(f)))],
        "roles": [{"role": _name(r), "permissions": roles[r]} for r in sorted(roles)],
        "contracts": [{"contract": _name(c), "text": onto.nodes[c]["props"].get("text", "") if c in onto.nodes else "",
                       "constrains": _name(s)} for c, s in list(contracts.items())[:CONTRACTS_MAX]],
    }


def _rank(onto, symbol: str) -> int:
    """A callee's place in a handler's calls: one a contract constrains or that reads or writes a field, then other
    app code (what a code-graph module defines), then framework code. _fit cuts from the end."""
    if onto.inn(symbol, "constrains") or any(e["rel"] in ("readsField", "writesField") for e in onto.out(symbol)):
        return 0
    return 1 if onto.inn(symbol, "defines") else 2


def _money(onto, field: str) -> bool:
    return (onto.get(field) or {"props": {}})["props"].get("fieldtype") in MONEY_FIELDTYPES


def _fit(state: dict) -> dict:
    """Trim state to STATE_MAX_CHARS of canonical JSON: the end of the body down to BODY_KEEP characters, then an entry
    at a time from the end of the longest list of the first kind in TRIM that has one (the later on a tie), then whole
    facts from the last, then the rest of the body. "trimmed" counts what went, by kind (the body in characters)."""
    item, facts, cut = state["item"], state["facts"], {}
    while (over := len(canonical(state)) - STATE_MAX_CHARS) > 0:
        floor, key = BODY_KEEP if facts else 0, next((k for k in TRIM if any(_lists(facts, k))), None)
        if len(item["body"]) > floor:
            n, kind = len(item["body"]) - max(floor, len(item["body"]) - over), "body"
            item["body"] = item["body"][:-n]
        elif key:
            n, kind = 1, key
            max(reversed([x for x in _lists(facts, key) if x]), key=len).pop()
        elif facts:
            n, kind = 1, "facts"
            facts.pop()
        else:
            break
        cut[kind] = cut.get(kind, 0) + n
        state["trimmed"] = cut
    return state


def _lists(facts: list[dict], key: str) -> list[list]:
    return [h["calls"] for f in facts for h in f["handlers"]] if key == "calls" else [f[key] for f in facts]


def _name(node_id: str) -> str:
    return node_id.split(":", 1)[1]


def _natural(text: str) -> list:
    """C2 before C10."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]
