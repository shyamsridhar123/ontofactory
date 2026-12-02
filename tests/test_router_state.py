"""routing_state (router/state.py): Decision-1.1's state, the issue text alone. For the same item it is, byte for
byte, the state both preregistered evaluations built for their text-only arm (experiments/decision-eval:
routing_state(item, None) at ontofactory 0618645)."""

import hashlib
import json
from dataclasses import replace

import pytest

from ontofactory.router.state import STATE_MAX_CHARS, canonical, routing_state

TEXT = ("Approval for big discounts on sales orders", "Above 20 percent needs a director.")
LOG = "Traceback follows.\n" + 'File "stock.py", line 42\tKeyError: été \\ ok\n' * 400  # JSON escapes take 2 characters
# each item, the sha256 of the canonical JSON of routing_state(item, None) in the evaluated snapshot, and its trim
EVALUATED = [
    ({"id": "SO-9", "title": TEXT[0], "body": TEXT[1], "labels": ["finance", {"name": "bug"}]},
     "dbbdc8b361051374b892b71cdc75808f91c5b8b1a302b0478d234b53ec740687", None),
    ({"id": "SO-9", "title": TEXT[0], "body": "x" * 20000, "labels": []},
     "9fae8d15192c4bcccd455f8709991b6ef53e673bfdf4495e0d40a47119efa19b", {"body": 12133}),
    ({"id": "LOG-1", "title": "Stock entry fails on submit", "body": LOG, "labels": ["bug"]},
     "af1e450a0112335f8ace74d85a559d2d652977fddf7908a6c8c72b968a093715", {"body": 11719}),
    ({"id": "T-1", "title": "T" * 9000, "body": "a short body", "labels": []},
     "9784cdacc1f20f49b2778d141aeff6be281235b02d7168226476525f0e5f89c2", {"body": 12}),
]
ANSWERS = {"work_type": {"feature": 0.9, "bug": 0.025, "incident": 0.025, "question": 0.025, "chore": 0.025},
           "lane": {"test": 0.9, "proof": 0.05, "human": 0.05}, "touches_money_or_access": {"yes": 0.1, "no": 0.9}}


def test_the_state_is_the_issue_text_alone():
    """{"item": {id, title, body, labels}, "facts": []}, with no code-graph or ontology fact. "facts" stays, empty,
    because the evaluated request had it. Labels are plain names, and the state is plain JSON, the same on every
    build."""
    item = {"id": "SO-9", "title": TEXT[0], "body": TEXT[1], "labels": ["finance", {"name": "bug"}],
            "issue_url": "not read"}
    state = routing_state(item)
    assert state == {"item": {"id": "SO-9", "title": TEXT[0], "body": TEXT[1], "labels": ["finance", "bug"]},
                     "facts": []}
    assert routing_state(item) == state and json.loads(canonical(state)) == state
    assert canonical(state) == json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@pytest.mark.parametrize("item, digest, trimmed", EVALUATED, ids=["short", "long", "escaped", "long-title"])
def test_the_state_is_the_evaluated_text_only_request_byte_for_byte(item, digest, trimmed):
    """Over STATE_MAX_CHARS of canonical JSON the end of the body goes, counted in characters under "trimmed", until
    the state fits with that count in it. A body full of JSON escapes overshoots, since the cut is counted in
    characters. A title too long to fit leaves an empty body and a state over the limit. Each digest is the evaluated
    snapshot's for the same item."""
    state = routing_state(item)
    assert hashlib.sha256(canonical(state).encode("utf-8")).hexdigest() == digest
    assert state.get("trimmed") == trimmed
    assert len(canonical(state)) <= STATE_MAX_CHARS or state["item"]["body"] == ""


def test_the_live_route_path_records_no_concepts():
    """The runner's router, which route_at and replay route with, reads the work item alone: it takes the runner's
    router_fn(work_item, ontology) call, with ontology None, and reads no routing hits. Decision-1.1 gets routing_state
    of the item, and no route records concepts, under backend local or md1. So a route line cannot name a Frappe role
    for "all three teams" or "an employee"."""
    from ontofactory.config import Config
    from ontofactory.lifecycle.model import WorkItem
    from ontofactory.lifecycle.runner import _default_router

    asked = []

    class Decision:
        def ask(self, state, questions):
            asked.append(state)
            return {"answers": {q.name: ANSWERS[q.name] for q in questions}, "confidence": {},
                    "model": "microsoft-decision-1.1", "error": None}

    wi = WorkItem("GEN-1", "Tell all three teams when a delivery is late",
                  "An employee in Facilities asked that the desk and all three teams get a note when a delivery slips.")
    for backend in ("local", "md1"):
        config = replace(Config(), router=replace(Config().router, backend=backend))
        decision = _default_router(config, Decision())(wi, None)
        assert decision.provenance["answered_by"]["lane"] == backend
        assert not decision.provenance.get("concepts")
    assert asked == [routing_state(wi.to_dict())]
