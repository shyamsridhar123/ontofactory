"""Microsoft Decision-1.1's state (routing_state): the work item's id, title, body and labels, and no code-graph or
ontology fact.

Two preregistered evaluations measured this request against one that added the facts of the DocTypes the issue names
(docs/EVIDENCE.md, "Decision-1.1"). On 208 written Larkspur items Decision-1.1 acted on the agreed lane for 97.1% with
the facts and 97.1% with the text alone (p = 1.0). On 201 real frappe/erpnext issues the facts scored 83.1% against
78.1%, but another issue's facts also scored 83.1%, and through the lane policy the three arms scored 84.6%, 85.1% and
85.6%. There the facts cost 2.3 times the input tokens. So the factory routes on the text alone.

The state is the text-only request both evaluations sent, byte for byte: routing_state(item, None) at ontofactory
0618645. "facts" stays, empty, for that reason. The state is at most STATE_MAX_CHARS of canonical JSON: past that the
end of the body goes, and "trimmed" counts the characters that went.
"""
from __future__ import annotations

import json

from .features import label_names

STATE_MAX_CHARS = 8000


def canonical(state: dict) -> str:
    """The state as canonical JSON, whose sha256 the route line records as state_sha256."""
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def routing_state(work_item: dict) -> dict:
    """{"item": {id, title, body, labels}, "facts": []} for Decision-1.1, and "trimmed": {"body": n} when the last n
    characters of the body went. A cut counted in characters can shorten the JSON by more (an escaped character takes
    two or more), and the "trimmed" key lengthens it, so the cut repeats until the state fits or the body is gone."""
    title, body = str(work_item.get("title") or ""), str(work_item.get("body") or "")
    state = {"item": {"id": str(work_item.get("id") or ""), "title": title, "body": body,
                      "labels": label_names(work_item.get("labels"))}, "facts": []}
    item, cut = state["item"], 0
    while (over := len(canonical(state)) - STATE_MAX_CHARS) > 0 and item["body"]:
        n = min(over, len(item["body"]))
        item["body"], cut = item["body"][:-n], cut + n
        state["trimmed"] = {"body": cut}
    return state
