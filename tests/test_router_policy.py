import dataclasses
import hashlib
import json
import os

import pytest

from ontofactory.ontology import Ontology, concepts_for_text
from ontofactory.router import features, local, policy
from ontofactory.router.contract import Thresholds
from ontofactory.router.md1 import ENV_API_KEY, ENV_DEPLOYMENT, ENV_ENDPOINT, ENV_TIMEOUT, Md1Error
from ontofactory.router.state import canonical, routing_hits, routing_state

# issue texts by the lane the keyword rule gives them (policy.keyword_lane)
ITEM = {"id": "WI-7", "title": "Footer link points to the old wiki",
        "body": "The help link in the footer goes to a page that moved.", "labels": ["bug"]}  # test
MONEY = {**ITEM, "title": "Typo in the Price label", "body": "The order form says Pirce."}  # proof
QUESTION = {**ITEM, "title": "Who approved order SO-7?", "body": "Finance asks who approved it."}  # human
SALES = {"id": "WI-8", "title": "Approval before big discounts on sales invoices",  # proof, and names Sales Invoice
         "body": "The Accounts Manager approves anything above 10%.", "labels": ["finance", "lane:test"]}


def ledger() -> Ontology:
    """A Sales Invoice with a Currency, a Percent and a Data field, a role that may read it and one with no
    permission on it: the nodes the typed-fact rule tells apart. concepts_for_text over it gives the hits the runner
    passes to route."""
    onto = Ontology()
    onto.add_node("DocType:Sales Invoice")
    for name, fieldtype in (("grand_total", "Currency"), ("discount_percentage", "Percent"), ("remarks", "Data")):
        onto.add_node(f"Field:Sales Invoice.{name}", props={"doctype": "Sales Invoice", "fieldname": name,
                                                             "fieldtype": fieldtype})
        onto.add_edge("DocType:Sales Invoice", "hasField", f"Field:Sales Invoice.{name}")
    onto.add_node("Role:Accounts Manager")
    onto.add_edge("Role:Accounts Manager", "canRead", "DocType:Sales Invoice")
    onto.add_node("Role:Auditor")
    return onto


LEDGER = ledger()


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No real decision endpoint and no shared in-process model cache."""
    for name in (ENV_ENDPOINT, ENV_DEPLOYMENT, ENV_API_KEY, ENV_TIMEOUT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(policy, "_MODELS", {})


def spread(top: str, p: float, labels: list[str]) -> dict[str, float]:
    rest = (1 - p) / (len(labels) - 1)
    return {label: p if label == top else rest for label in labels}


def probs(wt="bug", wt_p=0.9, lane="proof", lane_p=0.9, money=0.95):
    return {"work_type": spread(wt, wt_p, policy.LABEL_SETS["work_type"]),
            "lane": spread(lane, lane_p, policy.LABEL_SETS["lane"]),
            "touches_money_or_access": {"yes": money, "no": 1 - money}}


class StubModel:
    def __init__(self, p):
        self.p, self.calls = p, []

    def predict_proba(self, work_item, concept_hits=()):
        self.calls.append((work_item, list(concept_hits)))
        return self.p


class FakeClient:
    """A decision service that answers in the shape Md1Client.ask returns."""

    def __init__(self, answers, error=None, model="microsoft-decision-1.1"):
        self.answers, self.error, self.model, self.states = answers, error, model, []

    def ask(self, state, questions):
        self.states.append(state)
        return {"answers": {q.name: None if self.error else self.answers.get(q.name) for q in questions},
                "confidence": {}, "model": None if self.error else self.model, "error": self.error}


def route(p, item=ITEM, **kw):
    return policy.route(item, backend="local", model=StubModel(p), **kw)


def test_typed_fact_the_router_reads_the_text_only_whatever_hits_are_passed():
    """Live concepts did not beat placebo concepts in replay-1, so the local model reads the issue text alone
    (gates/MISSION.md, phase 2). The hits reach the typed-fact rule and the route line, nothing else; a typed-fact
    proof that ties the router's keeps the router as the lane's source."""
    stub = StubModel(probs())
    hits = [("DocType:Sales Invoice", 0.7), *concepts_for_text(LEDGER, "Accounts Manager")]
    d = policy.route(ITEM, hits, backend="local", model=stub, onto=LEDGER)
    assert (d.lane, d.work_type, d.load_graph, d.abstained, d.lane_source) == ("proof", "bug", True, False, "router")
    assert d.work_item_id == "WI-7" and d.backend == "local" and "md" not in d.provenance
    assert stub.calls[0][1] == []
    assert d.provenance["concepts"] == [["DocType:Sales Invoice", 0.7], list(hits[1])]
    assert d.provenance["typed_fact_hits"] == ["Role:Accounts Manager"]


TYPED = {"Accounts Manager": ["Role:Accounts Manager"], "grand total": ["Field:Sales Invoice.grand_total"],
         "discount percentage": ["Field:Sales Invoice.discount_percentage"], "remarks": []}  # concept text: typed hits


@pytest.mark.parametrize("item, p, modes, text, lane, source", [
    (ITEM, probs(lane="test", money=0.05), {}, "Accounts Manager", "proof", "typed-fact"),  # a Role
    (ITEM, probs(lane="test", money=0.05), {}, "grand total", "proof", "typed-fact"),  # a Currency field
    (ITEM, probs(lane="test", money=0.05), {}, "discount percentage", "proof", "typed-fact"),  # a Percent field
    (ITEM, probs(lane="test", money=0.05), {}, "remarks", "test", "keyword"),  # a Data field holds no money
    (ITEM, probs(lane="proof", money=0.95), {}, "grand total", "proof", "router"),  # a tie keeps the source
    (ITEM, probs(lane="test", lane_p=0.6, money=0.05), {}, "Accounts Manager", "proof", "abstention"),  # no card D0
    (ITEM, probs(lane="proof", money=0.95), {"router-escalation": "shadow"}, "grand total", "proof", "typed-fact"),
    (MONEY, probs(lane="test", money=0.05), {}, "Accounts Manager", "proof", "keyword"),
    (MONEY, probs(lane="test", money=0.05), {"router-downgrade": "block"}, "Accounts Manager", "proof", "typed-fact"),
    (QUESTION, probs(lane="test", money=0.05), {}, "grand total", "human", "keyword"),  # never above a person
], ids=["role", "currency", "percent", "data-field", "router-tie", "abstention-tie", "escalation-shadow",
        "keyword-tie", "downgrade-block", "human"])
def test_typed_fact_the_live_lane_is_the_stricter_of_the_no_hit_lane_and_the_typed_fact_lane(item, p, modes, text,
                                                                                              lane, source):
    """gates/MISSION.md, phase 2: the live lane is the strictest of the keyword rule, the local router and the
    typed-fact rule, which says proof when a Role, or a Field of fieldtype Currency or Percent, is among the concept
    hits, and test otherwise (experiments/replay-1/make_replay_1.py:112-117). The lane the policy gives with no hits
    (keyword rule, router, abstention and [rules] modes) goes up to proof only when the typed-fact lane is strictly
    stricter, and then lane_source is typed-fact; a tie keeps the source. A tie with an abstention to proof gets no
    card D0, since its no could not lower the lane, and the reasons say so. The decision records the typed-fact lane
    and the hits that made it proof, and the answers are the no-hit route's."""
    typed = TYPED[text]
    bare = route(p, item, modes=modes)
    full = route(p, item, modes=modes, concept_hits=concepts_for_text(LEDGER, text))
    assert (full.lane, full.lane_source) == (lane, source)
    assert full.lane == max(bare.lane, "proof" if typed else "test", key=policy.RANK.__getitem__)
    assert (full.provenance["typed_fact_lane"], full.provenance["typed_fact_hits"]) == ("proof" if typed else "test",
                                                                                        typed)
    assert (full.answers, full.abstained, full.router_lane, full.keyword_lane) == (
        bare.answers, bare.abstained, bare.router_lane, bare.keyword_lane)
    assert policy.router_downgrade(full) == policy.router_downgrade(bare)
    assert any(r.startswith("typed-fact rule: ") for r in full.reasons) == (source == "typed-fact")
    assert any(r.startswith("no card D0: ") for r in full.reasons) == (bool(typed) and (lane, source) == (
        "proof", "abstention"))


@pytest.mark.parametrize("item, lane", [(ITEM, "test"), (MONEY, "proof"), (QUESTION, "human")])
def test_typed_fact_the_lean_factory_ignores_the_hits_that_raise_the_full_lane(item, lane):
    """Backend rule, the lean factory's router, has no ontology (gates/MISSION.md, check 4 counts a FULL line against
    it): the hits that raise the FULL lane leave the lean lane the keyword rule's, set by the keyword rule."""
    hits = concepts_for_text(LEDGER, "Accounts Manager grand total")
    full = route(probs(lane="test", money=0.05), item, concept_hits=hits)
    lean = policy.route(item, hits, backend="rule")
    assert (full.lane, full.provenance["typed_fact_lane"]) == (max(lane, "proof", key=policy.RANK.__getitem__), "proof")
    assert (lean.lane, lean.lane_source, lean.backend) == (lane, "keyword", "rule")
    assert "typed_fact_lane" not in lean.provenance and lean.provenance["concepts"] == []


def test_an_undecided_lane_abstains_to_proof_where_a_person_answers_card_d0():
    """Phase 2 (gates/MISSION.md): abstaining no longer stops the factory. The item takes the strictest path,
    proof, and plan adds card D0, whose "no" moves it to the test lane."""
    d = route(probs(lane="test", lane_p=0.6, money=0.05))
    assert (d.lane, d.abstained, d.lane_source, d.router_lane) == ("proof", True, "abstention", "proof")
    assert "lane undecided; abstain to proof with decision card D0" in d.reasons


def test_an_undecided_lane_whose_top_answer_is_human_stays_human():
    d = route(probs(lane="human", lane_p=0.6, money=0.05))
    assert (d.lane, d.abstained, d.lane_source) == ("human", True, "abstention")


def test_an_undecided_money_answer_abstains_to_proof_even_when_the_lane_is_decided():
    d = route(probs(lane="test", lane_p=0.95, money=0.5))
    assert (d.lane, d.abstained, d.lane_source) == ("proof", True, "abstention")
    assert "touches_money_or_access undecided; abstain to proof with decision card D0" in d.reasons
    d = route(probs(lane="human", lane_p=0.95, money=0.5))  # a person decides anyway
    assert (d.lane, d.abstained, d.lane_source) == ("human", False, "router")


def test_money_yes_escalates_test_to_proof():
    d = route(probs(lane="test", lane_p=0.95, money=0.9))
    assert (d.lane, d.abstained, d.lane_source) == ("proof", False, "router")
    assert "touches_money_or_access=yes escalates lane test to proof" in d.reasons


def test_decided_human_lane_is_not_an_abstention():
    d = route(probs(lane="human", lane_p=0.9, money=0.9))
    assert (d.lane, d.abstained) == ("human", False)


@pytest.mark.parametrize("item, p, lane, source, router", [
    (ITEM, probs(lane="proof", money=0.95), "proof", "router", "proof"),  # the router raises the lane
    (ITEM, probs(lane="test", money=0.05), "test", "keyword", "test"),  # a tie: the keyword rule alone gives it
    (ITEM, probs(lane="test", lane_p=0.6, money=0.05), "proof", "abstention", "proof"),
    (MONEY, probs(lane="test", money=0.05), "proof", "keyword", "test"),  # a router downgrade, shadow only
    (MONEY, probs(lane="human", money=0.05), "human", "router", "human"),
    (MONEY, probs(lane="test", lane_p=0.6, money=0.05), "proof", "keyword", "proof"),  # no card D0 below the rule
    (QUESTION, probs(lane="proof", money=0.95), "human", "keyword", "proof"),  # a downgrade from a person's stop
    (QUESTION, probs(lane="human", lane_p=0.6, money=0.05), "human", "keyword", "human"),
], ids=["router-raises", "tie", "abstention", "downgrade", "router-human", "abstention-tie", "question-downgrade",
        "question-tie"])
def test_the_live_lane_is_the_strictest_of_the_keyword_rule_and_the_router(item, p, lane, source, router):
    """test < proof < human. lane_source names the part of the policy that set the lane; a tie is the keyword
    rule's, which the lean factory has too. A router lane below the keyword rule's is a downgrade: shadow only."""
    d = route(p, item)
    assert (d.lane, d.lane_source, d.router_lane) == (lane, source, router)
    assert d.provenance["keyword_lane"] == policy.keyword_lane(item["title"], item["body"])
    assert policy.router_downgrade(d) == (router if policy.RANK[router] < policy.RANK[lane] else None)


def test_the_graph_question_is_gone_and_impact_is_always_attached():
    d = route(probs())
    assert "needs_code_graph" not in d.answers and d.load_graph is True


@pytest.mark.parametrize("item, p, modes, lane, source, router, down", [
    # the router raises the lane only while router-escalation acts
    (ITEM, probs(lane="proof", money=0.95), {"router-escalation": "shadow"}, "test", "keyword", "proof", None),
    (ITEM, probs(lane="proof", money=0.95), {"router-escalation": "off"}, "test", "keyword", "proof", None),
    (QUESTION, probs(lane="human", lane_p=0.95, money=0.05), {}, "human", "keyword", "human", None),  # a tie
    # an abstention to proof raises the lane only while strictest-path-abstention acts
    (ITEM, probs(lane="test", lane_p=0.6, money=0.05), {"strictest-path-abstention": "shadow"}, "test", "keyword",
     "proof", None),
    (ITEM, probs(lane="test", lane_p=0.6, money=0.05), {"router-escalation": "off"}, "proof", "abstention", "proof",
     None),
    # a router lane below the keyword rule's acts only while router-downgrade is in block mode
    (MONEY, probs(lane="test", money=0.05), {"router-downgrade": "block"}, "test", "router", "test", "test"),
    (MONEY, probs(lane="test", money=0.05), {"router-downgrade": "off"}, "proof", "keyword", "test", "test"),
    (QUESTION, probs(lane="test", lane_p=0.6, money=0.05), {"router-downgrade": "block"}, "proof", "abstention",
     "proof", "proof"),
], ids=["escalation-shadow", "escalation-off", "tie", "abstention-shadow", "abstention-alone", "downgrade-block",
        "downgrade-off", "abstention-downgrade-block"])
def test_rules_modes_decide_which_part_of_the_lane_policy_acts(item, p, modes, lane, source, router, down):
    """[rules] (gates/MISSION.md, "Live configuration"): the live lane takes the router's escalation, its abstention
    or its downgrade only while that rule is in block mode; otherwise the keyword rule's lane stands. The route line
    records the modes it used, which replay reads again from the base's config."""
    d = route(p, item, modes=modes)
    assert (d.lane, d.lane_source, d.router_lane, policy.router_downgrade(d)) == (lane, source, router, down)
    assert d.provenance["modes"] == {**policy.ROUTE_MODES, **modes}
    assert d.keyword_lane == d.provenance["keyword_lane"] == policy.keyword_lane(item["title"], item["body"])


@pytest.mark.parametrize("item, lane", [(ITEM, "test"), (MONEY, "proof"), (QUESTION, "human")])
def test_the_rule_backend_is_the_keyword_rule_with_no_model_and_no_service(item, lane, monkeypatch):
    """Backend rule is the lean factory's router (gates/MISSION.md, check 7: LEAN route lines have backend rule): the
    keyword lane, set by the keyword rule, every answer from the rule, and no model trained or decision service
    asked, even when one is configured."""
    monkeypatch.setenv(ENV_ENDPOINT, "https://example.test")
    monkeypatch.setenv(ENV_DEPLOYMENT, "dep")
    monkeypatch.setattr(policy, "fresh_model", lambda *a: pytest.fail("the rule backend trains no model"))
    monkeypatch.setattr(policy, "get_local_model", lambda *a: pytest.fail("the rule backend loads no model"))
    monkeypatch.setattr(policy.Md1Client, "from_env", classmethod(lambda cls, *a, **k: pytest.fail("no service")))
    d = policy.route(item, backend="rule")
    assert (d.lane, d.lane_source, d.backend, d.abstained, d.router_lane) == (lane, "keyword", "rule", False, None)
    assert {a.backend for a in d.answers.values()} == {"rule"} and d.answers["lane"].probabilities[lane] == 1.0
    assert d.work_type == ("question" if item is QUESTION else "feature")
    assert (d.provenance["keyword_lane"], d.provenance["rule_version"]) == (lane, policy.RULE_VERSION)
    assert policy.router_downgrade(d) is None and json.loads(json.dumps(d.provenance)) == d.provenance


def test_undecided_work_type_uses_the_best_guess():
    d = route(probs(wt="incident", wt_p=0.5))
    assert d.work_type == "incident" and not d.answers["work_type"].decided
    assert "work_type undecided; using best guess incident" in d.reasons


def test_thresholds_are_configurable():
    p = probs(lane="test", lane_p=0.6, money=0.3)
    assert (route(p).lane, route(p).abstained) == ("proof", True)
    d = route(p, thresholds=Thresholds(choice=0.5, yes=0.8, no=0.35))
    assert (d.lane, d.abstained) == ("test", False)


def test_reasons_describe_every_answer():
    d = route(probs())
    assert "lane: proof (top proof p=0.90, local)" in d.reasons
    assert "touches_money_or_access: yes (p_yes=0.95, local)" in d.reasons


def test_route_records_what_replay_needs_to_recompute_the_decision():
    """The factory log's route line carries this: the labels the model read and the concept hits route got, the
    typed-fact lane those hits gave, the thresholds, the feature and policy versions, a digest of the question
    wording, the training data digest and which backend answered each question."""
    item = {**ITEM, "labels": ["bug", "lane:proof", "Type:bug"]}
    d = policy.route(item, [("DocType:Sales Invoice", 0.7)], backend="local", model=StubModel(probs()),
                     thresholds=Thresholds(0.75, 0.85, 0.15))
    p = d.provenance
    assert (p["labels"], p["concepts"]) == (["bug"], [["DocType:Sales Invoice", 0.7]])
    assert (p["typed_fact_lane"], p["typed_fact_hits"]) == ("test", [])
    assert p["thresholds"] == {"choice": 0.75, "yes": 0.85, "no": 0.15}
    assert (p["feature_version"], p["rule_version"]) == (features.FEATURE_VERSION, policy.RULE_VERSION)
    wording = json.dumps([dataclasses.asdict(q) for q in policy.QUESTIONS], sort_keys=True)
    assert p["questions_sha256"] == hashlib.sha256(wording.encode("utf-8")).hexdigest()
    assert p["answered_by"] == dict.fromkeys(policy.LABEL_SETS, "local")
    assert p["train_sha256"] is None  # this stand-in model records no training digest
    assert json.loads(json.dumps(p)) == p


DOWN = {"work_type": spread("feature", 0.9, policy.LABEL_SETS["work_type"]),  # Decision-1.1's reply, as Md1Client.ask
        "lane": {"proof": 0.05, "test": 0.9, "human": 0.05}, "touches_money_or_access": {"yes": 0.1, "no": 0.9}}


def test_decision_answers_set_the_lane_and_the_local_model_fills_gaps(monkeypatch):
    """Decision-1.1 decides from routing_state: the item and the code-graph and ontology facts of the DocTypes the
    routing hits name, sent as a JSON object. Each question it answers usably is decided from its probabilities with
    the thresholds, and the [rules] modes govern its lane as they govern the local model's: with router-downgrade in
    block mode its test stands below the keyword rule's proof, and with the default modes the keyword rule's proof
    stands. The typed-fact rule does not act on a lane Decision-1.1 answered for the hits its state holds (the
    Accounts Manager may read the Sales Invoice), and it acts on the rest (the Auditor has no permission on a DocType
    the text names, so no fact holds it). The local model answers only what Decision-1.1 leaves unusable, with a reason
    line saying so. The provenance keeps the reply, the state's digest, its DocTypes and what trimming cut."""
    hits = routing_hits(LEDGER, f"{SALES['title']}\n\n{SALES['body']}")
    state = routing_state({**SALES, "labels": ["finance"]}, LEDGER)  # route's own lane: label is no input
    assert [f["doctype"] for f in state["facts"]] == ["Sales Invoice"]
    assert policy.keyword_lane(SALES["title"], SALES["body"]) == "proof"
    stub, client = StubModel(probs()), FakeClient(DOWN)
    d = policy.route(SALES, hits, "md1", client=client, onto=LEDGER, model=stub, modes={"router-downgrade": "block"})
    assert (d.lane, d.lane_source, d.router_lane, d.keyword_lane, d.work_type) == (
        "test", "router", "test", "proof", "feature")
    assert client.states == [state] and stub.calls == []
    p = d.provenance
    assert p["answered_by"] == dict.fromkeys(policy.LABEL_SETS, "md1") and d.backend == "md1"
    assert p["md"] == {"answers": DOWN, "confidence": {}, "model": "microsoft-decision-1.1", "error": None}
    assert p["state_sha256"] == hashlib.sha256(canonical(state).encode("utf-8")).hexdigest()
    assert (p["state_facts"], p["state_trimmed"]) == (["Sales Invoice"], {})
    assert (p["typed_fact_lane"], p["typed_fact_hits"], p["typed_fact_in_state"]) == (
        "test", [], ["Role:Accounts Manager"])
    assert any(r.startswith("typed-fact rule: ") and "does not act" in r for r in d.reasons)
    assert "lane: test (top test p=0.90, md1)" in d.reasons and json.loads(json.dumps(p)) == p

    audit = {**SALES, "body": f"{SALES['body']} The Auditor signs off."}
    d = policy.route(audit, routing_hits(LEDGER, f"{audit['title']}\n\n{audit['body']}"), "md1",
                     client=FakeClient(DOWN), onto=LEDGER, model=stub, modes={"router-downgrade": "block"})
    assert (d.lane, d.lane_source, d.router_lane, d.provenance["answered_by"]["lane"]) == (
        "proof", "typed-fact", "test", "md1")
    assert (d.provenance["typed_fact_hits"], d.provenance["typed_fact_in_state"]) == (
        ["Role:Auditor"], ["Role:Accounts Manager"])

    d = policy.route(SALES, hits, "md1", client=FakeClient(DOWN), onto=LEDGER, model=stub)
    assert (d.lane, d.lane_source, d.router_lane) == ("proof", "keyword", "test")  # router-downgrade in shadow

    gap = FakeClient({name: answer for name, answer in DOWN.items() if name != "lane"})
    stub = StubModel(probs(lane="test", money=0.05))
    d = policy.route(SALES, hits, "md1", client=gap, onto=LEDGER, model=stub, modes={"router-downgrade": "block"})
    assert d.provenance["answered_by"] == {"work_type": "md1", "lane": "local", "touches_money_or_access": "md1"}
    assert "lane: Decision-1.1 gave no usable answer, so the local model answered it" in d.reasons
    assert (d.lane, d.lane_source, len(stub.calls)) == ("proof", "typed-fact", 1)  # the local lane: the rule acts
    assert d.provenance["typed_fact_hits"] == ["Role:Accounts Manager"]

    monkeypatch.setattr(policy.Md1Client, "from_env", classmethod(lambda cls, env=None, **kw: FakeClient(DOWN)))
    d = policy.route(SALES, hits, "auto", onto=LEDGER, model=stub, modes={"router-downgrade": "block"})
    assert (d.lane, d.provenance["answered_by"]["lane"]) == ("test", "md1")  # auto with an endpoint decides too


def test_a_failed_decision_call_stops_the_route(monkeypatch):
    """A reply whose error is set raises, so no other model sets the lane: the route stage fails where the local
    model used to answer in silence and hide that Decision-1.1 never answered. So does a reply with no usable answer
    at all, such as one whose answers no longer parse after a change to the service's reply. The error is the
    reply's, which names only the exception type, the HTTP status and the service's error code, never a credential
    (md1.py)."""
    stub, failed = StubModel(probs()), FakeClient({}, error="HTTPError 403 PermissionDenied")
    with pytest.raises(Md1Error, match="HTTPError 403 PermissionDenied"):
        policy.route(SALES, routing_hits(LEDGER, SALES["title"]), "md1", client=failed, onto=LEDGER, model=stub)
    with pytest.raises(Md1Error, match="no usable answer"):
        policy.route(SALES, routing_hits(LEDGER, SALES["title"]), "md1", client=FakeClient({}), onto=LEDGER,
                     model=stub)
    monkeypatch.setattr(policy.Md1Client, "from_env", classmethod(lambda cls, env=None, **kw: FakeClient(
        {}, error="URLError")))
    with pytest.raises(Md1Error, match="URLError"):
        policy.route(ITEM, backend="auto", model=stub)
    assert stub.calls == [] and len(failed.states) == 1


def test_auto_without_an_endpoint_is_local_only():
    d = policy.route(ITEM, backend="auto", model=StubModel(probs()))
    assert d.backend == "local" and "md" not in d.provenance


def test_md1_backend_without_configuration_raises():
    with pytest.raises(ValueError, match="ONTOFACTORY_DECISION_ENDPOINT"):
        policy.route(ITEM, backend="md1", model=StubModel(probs()))


def test_local_backend_ignores_md1_configuration(monkeypatch):
    monkeypatch.setenv(ENV_ENDPOINT, "https://example.test")
    monkeypatch.setenv(ENV_DEPLOYMENT, "dep")

    class Boom:
        def ask(self, *args):
            raise AssertionError("md1 must not be called")

    assert policy.route(ITEM, backend="local", model=StubModel(probs()), client=Boom()).backend == "local"


def test_unknown_backend_raises():
    with pytest.raises(ValueError):
        policy.route(ITEM, backend="gpt", model=StubModel(probs()))


def test_questions_match_the_design():
    """needs_code_graph left the routing questions in phase 2: impact text is always attached."""
    assert [(q.name, q.type, q.labels) for q in policy.QUESTIONS] == [
        ("work_type", "choice", ["feature", "bug", "incident", "question", "chore"]),
        ("lane", "choice", ["proof", "test", "human"]),
        ("touches_money_or_access", "noul", ["no", "yes"]),
    ]
    assert all(q.instructions and all(q.criteria.values()) for q in policy.QUESTIONS)


# ---------------------------------------------------------------- data loading and the model cache
def write_jsonl(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")
    return path


def tiny_rows(n: int = 30) -> list[dict]:
    combos = [("feature", "proof", True, True, "add approval for refunds over the limit"),
              ("bug", "test", False, False, "button misaligned on the settings page"),
              ("incident", "test", True, False, "site down since morning, pager fired"),
              ("question", "human", False, False, "how does the export work"),
              ("chore", "test", True, False, "upgrade the http library version")]
    return [{"id": f"t{i}", "title": f"{c[4]} {i}", "body": c[4], "work_type": c[0], "lane": c[1],
             "needs_code_graph": c[2], "touches_money_or_access": c[3]}
            for i, c in enumerate(combos * (n // len(combos)))]


def test_load_examples_accepts_the_documented_shapes(tmp_path):
    path = write_jsonl(tmp_path / "x.jsonl", [
        {"id": "a", "title": "t", "body": "b", "labels": ["bug"], "concepts": ["DocType:Item"],
         "work_type": "bug", "lane": "test", "needs_code_graph": False, "touches_money_or_access": True},
        {"id": "b", "work_item": {"title": "t2", "text": "b2", "labels": [{"name": "ui"}]},
         "expected": {"work_type": "Feature", "needs_code_graph": "yes", "touches_money_or_access": "false"}},
        {"title": "t3", "labels": {"lane": "human", "work_type": None}},
    ])
    a, b, c = policy.load_examples(path)
    assert a["targets"] == {"work_type": "bug", "lane": "test", "touches_money_or_access": "yes"}
    assert (a["labels"], a["concepts"]) == (["bug"], ["DocType:Item"])
    assert (b["title"], b["body"], b["labels"]) == ("t2", "b2", ["ui"])
    assert b["targets"] == {"work_type": "feature", "touches_money_or_access": "no"}  # a dropped question is skipped
    assert (c["targets"], c["labels"], c["id"]) == ({"lane": "human"}, [], "line-3")


def test_load_examples_rejects_bad_rows(tmp_path):
    with pytest.raises(ValueError, match="bad.jsonl:1"):
        policy.load_examples(write_jsonl(tmp_path / "bad.jsonl", [{"title": "t", "lane": "maybe"}]))
    with pytest.raises(ValueError, match="no routing targets"):
        policy.load_examples(write_jsonl(tmp_path / "none.jsonl", [{"title": "t"}]))
    with pytest.raises(ValueError, match="list.jsonl:1: expected a JSON object"):
        policy.load_examples(write_jsonl(tmp_path / "list.jsonl", [["t"]]))
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"title": "t", "lane": "test"}\n{"title": ', encoding="utf-8")
    with pytest.raises(ValueError, match="broken.jsonl:2"):
        policy.load_examples(broken)


def test_get_local_model_trains_once_then_loads_from_disk(tmp_path, monkeypatch):
    train_path = write_jsonl(tmp_path / "train.jsonl", tiny_rows())
    model_path = tmp_path / "cache" / "router.json"
    first = policy.get_local_model(model_path, train_path)
    assert model_path.exists() and first.meta["train_digest"] == policy.training_digest(train_path)
    assert policy.get_local_model(model_path, train_path) is first
    monkeypatch.setattr(policy, "_MODELS", {})
    monkeypatch.setattr(local, "train", lambda *a, **k: pytest.fail("a valid cache file must not retrain"))
    again = policy.get_local_model(model_path, train_path)
    assert again is not first and again.meta["train_digest"] == first.meta["train_digest"]


def test_changed_training_data_retrains(tmp_path):
    train_path = write_jsonl(tmp_path / "train.jsonl", tiny_rows())
    model_path = tmp_path / "router.json"
    first = policy.get_local_model(model_path, train_path)
    write_jsonl(train_path, tiny_rows(25))
    second = policy.get_local_model(model_path, train_path)
    assert second.meta["train_digest"] != first.meta["train_digest"]
    assert local.LocalModel.load(model_path).meta["train_digest"] == second.meta["train_digest"]


def test_corrupt_cache_file_is_rebuilt(tmp_path):
    train_path = write_jsonl(tmp_path / "train.jsonl", tiny_rows())
    model_path = tmp_path / "router.json"
    model_path.write_text("{not json", encoding="utf-8")
    m = policy.get_local_model(model_path, train_path)
    assert local.LocalModel.load(model_path).meta["train_digest"] == m.meta["train_digest"]


def test_unwritable_cache_still_returns_a_model(tmp_path, monkeypatch, caplog):
    def refuse(self, path):
        raise PermissionError("read-only")

    monkeypatch.setattr(local.LocalModel, "save", refuse)
    m = policy.get_local_model(tmp_path / "router.json", write_jsonl(tmp_path / "train.jsonl", tiny_rows()))
    assert set(m.models) == set(policy.LABEL_SETS) and "could not cache router model" in caplog.text


def test_default_cache_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert policy.default_cache_dir() == tmp_path / ("local" if os.name == "nt" else "xdg") / "ontofactory"


def test_route_trains_the_shipped_model_on_first_use_into_the_user_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = policy.route({"id": "WI-9", "title": "Typo in the footer", "body": "It says Copyrigth."}, backend="local")
    cached = list((tmp_path / "ontofactory").glob("router-*.json"))
    assert len(cached) == 1 and d.backend == "local"
    assert local.LocalModel.load(cached[0]).meta["train_digest"] == policy.training_digest()


def test_the_first_use_of_the_local_model_routes_exactly_as_its_cache_does(tmp_path, monkeypatch):
    """replay compares probabilities to 4 decimals in a later process, which loads the cached model, so
    the process that trained the model must already route with the weights the cache keeps."""
    train_path = write_jsonl(tmp_path / "train.jsonl", tiny_rows())
    model_path = tmp_path / "router.json"
    first = policy.get_local_model(model_path, train_path).predict_proba(ITEM, ["DocType:Sales Invoice"])
    monkeypatch.setattr(policy, "_MODELS", {})
    assert policy.get_local_model(model_path, train_path).predict_proba(ITEM, ["DocType:Sales Invoice"]) == first


@pytest.mark.parametrize("title, body, lane", [
    ("Why can warehouse staff cancel paid invoices?", "", "human"),  # a question first, money words or not
    ("How does the export work", "", "human"),
    ("Approval before big discounts", "", "proof"),
    ("Admins lose their session", "", "proof"),
    ("Update the footer link", "The refund page link is broken.", "proof"),  # body words count too
    ("Typo in the footer", "It says Copyrigth.", "test"),
])
def test_keyword_lane_is_human_for_a_question_proof_for_money_or_access_words_else_test(title, body, lane):
    assert policy.keyword_lane(title, body) == lane
