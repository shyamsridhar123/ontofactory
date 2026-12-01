"""What the routing path reads from the ontology: the concept hits (routing_hits) and the code-graph and ontology facts
Microsoft Decision-1.1 decides the lane from (routing_state).

routing_hits is concepts_for_text with a minimum score: the score of the hit's whole name. A node counts only when
every word of its name is in the text, and a Field only on the DocType the text names best (whole=True). No fixed
number can be that floor, since a score falls as its text grows: the whole name Sales Order scores 0.1402 in LFS-2,
0.1176 in LFS-1, 0.0925 in LFS-3 and 0.0731 in INC-9 (57, 87, 185 and 245 words). A fixed floor that keeps Sales
Order in those four Larkspur issues (0.0731) lets through a median of 22 DocTypes per text over them and replay-1's
60 held-out rows (71 at most), mostly matched on one word of a longer name; the whole-name floor lets through a
median of 2 (9 at most) and keeps Sales Order in all four (docs/DESIGN.md, "Router"). Frappe's automatic and
catch-all roles (GENERIC_ROLES) never count: a text says "all", "guests", "employee" or "the desk" for reasons of
its own.

routing_state is the work item (id, title, body, labels) and one fact per DocType a routing hit names (a DocType hit,
or the DocType of a Field hit), best hit first: its DocEvent handlers (the ontology's handles and on edges) with
their confirmed code-graph calls, app code first; its Currency and Percent fields, those a handler or a callee reads
or writes first; the roles that may read, write or submit it; and the first CONTRACTS_MAX contracts on the handlers
and their callees. A DocType that holds no money and runs no handler gets no fact: role permissions alone say little
a lane turns on, and on those 64 texts such DocTypes are 87 of the 154 the floor lets through, most often Page,
Account, Report and File, named by words meant another way ("product pages", "disabled accounts"). The state is
plain JSON, the same on every build, and at most STATE_MAX_CHARS of canonical JSON, trimmed in a fixed order (_fit).
"""
from __future__ import annotations

import json
import re

from ..ontology.query import concepts_for_text
from .features import label_names

GENERIC_ROLES = ("Role:All", "Role:Guest", "Role:Desk User", "Role:Employee")
STATE_MAX_CHARS = 8000
CONTRACTS_MAX = 10
MONEY_FIELDTYPES = ("Currency", "Percent")
PERMISSIONS = {"canRead": "read", "canWrite": "write", "canSubmit": "submit"}
FACT_STATUSES = ("confirmed", "certified")  # an unchecked calls edge is no fact (query._callers)
TRIM = ("money_fields", "contracts", "roles", "calls", "handlers")  # what _fit drops first


def canonical(state: dict) -> str:
    """The state as canonical JSON, whose sha256 the route line records as state_sha256."""
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def routing_hits(onto, text: str) -> list:
    """concepts_for_text's hits that reach the score of their whole name, less GENERIC_ROLES, best first."""
    return [h for h in concepts_for_text(onto, text, limit=len(onto.nodes), whole=True) if h[0] not in GENERIC_ROLES]


def routing_state(work_item: dict, onto) -> dict:
    """{"item": {id, title, body, labels}, "facts": [...]} for Decision-1.1; "facts" is [] when onto is None."""
    title, body = str(work_item.get("title") or ""), str(work_item.get("body") or "")
    state = {"item": {"id": str(work_item.get("id") or ""), "title": title, "body": body,
                      "labels": label_names(work_item.get("labels"))}, "facts": []}
    if onto is not None:
        named = []
        for nid, _ in routing_hits(onto, f"{title}\n\n{body}".strip()):
            node = onto.nodes[nid]
            doctype = nid if node["cls"] == "DocType" else f"DocType:{node['props'].get('doctype')}" \
                if node["cls"] == "Field" else None
            if doctype in onto.nodes and doctype not in named:
                named.append(doctype)
        state["facts"] = [f for f in (_fact(onto, d) for d in named) if f["handlers"] or f["money_fields"]]
    return _fit(state)


def _fact(onto, doctype: str) -> dict:
    events: dict[str, list[str]] = {}
    for on in onto.inn(doctype, "on"):
        for handles in onto.inn(on["src"], "handles"):
            events.setdefault(handles["src"], []).append(onto.nodes[on["src"]]["props"]["event"])
    handlers, touched, contracts = [], {}, {}
    for handler in sorted(events):
        calls = sorted((e["dst"] for e in onto.out(handler, "calls") if e["status"] in FACT_STATUSES),
                       key=lambda s: (not onto.inn(s, "defines"), s))  # app code: what a code-graph module defines
        handlers.append({"handler": _name(handler), "events": sorted(events[handler]),
                         "calls": [_name(c) for c in calls]})
        for symbol in (handler, *calls):
            for e in onto.out(symbol):
                if e["rel"] in ("readsField", "writesField"):
                    by = "read_by" if e["rel"] == "readsField" else "written_by"
                    touched.setdefault(e["dst"], {}).setdefault(by, set()).add(_name(symbol))
            for e in sorted(onto.inn(symbol, "constrains"), key=lambda e: _natural(e["src"])):
                contracts.setdefault(e["src"], symbol)
    money = [e["dst"] for e in onto.out(doctype, "hasField")
             if (onto.get(e["dst"]) or {"props": {}})["props"].get("fieldtype") in MONEY_FIELDTYPES]
    roles: dict[str, list[str]] = {}
    for rel, permission in PERMISSIONS.items():
        for e in onto.inn(doctype, rel):
            roles.setdefault(e["src"], []).append(permission)
    return {
        "doctype": _name(doctype),
        "handlers": handlers,
        "money_fields": [{"field": onto.nodes[f]["props"]["fieldname"], "label": onto.nodes[f]["label"],
                          "fieldtype": onto.nodes[f]["props"]["fieldtype"],
                          **{by: sorted(names) for by, names in touched.get(f, {}).items()}}
                         for f in sorted(money, key=lambda f: f not in touched)],
        "roles": [{"role": _name(r), "permissions": roles[r]} for r in sorted(roles)],
        "contracts": [{"contract": _name(c), "text": onto.nodes[c]["props"].get("text", "") if c in onto.nodes else "",
                       "constrains": _name(s)} for c, s in list(contracts.items())[:CONTRACTS_MAX]],
    }


def _fit(state: dict) -> dict:
    """Trim state to STATE_MAX_CHARS of canonical JSON: an entry at a time from the end of the longest list of the
    first kind in TRIM that has one (the later on a tie), then whole facts from the last, then the end of the body."""
    item, facts = state["item"], state["facts"]
    while (over := len(canonical(state)) - STATE_MAX_CHARS) > 0:
        lists = []
        for key in TRIM:
            lists = [x for x in _lists(facts, key) if x]
            if lists:
                break
        if lists:
            max(reversed(lists), key=len).pop()
        elif facts:
            facts.pop()
        elif item["body"]:
            item["body"] = item["body"][:-over]
        else:
            break
    return state


def _lists(facts: list[dict], key: str) -> list[list]:
    return [h["calls"] for f in facts for h in f["handlers"]] if key == "calls" else [f[key] for f in facts]


def _name(node_id: str) -> str:
    return node_id.split(":", 1)[1]


def _natural(text: str) -> list:
    """C2 before C10."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]
