"""Microsoft Decision-1.1's state (routing_state): the work item's id, title, body and labels, and no code-graph or
ontology fact.

Two preregistered evaluations measured this state against one that added the facts of the entities the issue names,
and found no gain that can be credited to the facts (docs/EVIDENCE.md, "Decision-1.1"). So the factory routes on the
text alone.

For the same id, title, body and labels, the state is byte for byte the text-only state both evaluations built:
routing_state(item, None) at ontofactory 0618645. "facts" stays, empty, for that reason. The inputs can differ: the
second evaluation removed image tags, markdown images and GitHub attachment links from each body, and neither sent
labels. The factory sends the raw body and the issue's labels, so for an issue with screenshots or labels its request
is one that neither evaluation measured. The state is at most STATE_MAX_CHARS of canonical JSON: past that the end of
the body goes, and "trimmed" counts the characters that went.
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
