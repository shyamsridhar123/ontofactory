import json

import pytest

from ontofactory.router.contract import (Answer, Question, RoutingDecision, Thresholds,
                                         decide_choice, decide_noul, make_answer)


def test_decide_choice_threshold_is_inclusive():
    assert decide_choice({"a": 0.70, "b": 0.30}, 0.70) == "a"
    assert decide_choice({"a": 0.69, "b": 0.31}, 0.70) is None
    assert decide_choice({}, 0.70) is None


def test_decide_noul_bands():
    assert decide_noul(0.80) == "yes"
    assert decide_noul(0.79) is None
    assert decide_noul(0.21) is None
    assert decide_noul(0.20) == "no"
    assert decide_noul(0.6, yes=0.6, no=0.1) == "yes"


def test_question_type_and_labels():
    with pytest.raises(ValueError):
        Question("x", "multi", "?", {})
    assert Question("n", "noul", "?", {"yes": "", "no": ""}).labels == ["no", "yes"]
    assert Question("c", "choice", "?", {"a": "", "b": ""}).labels == ["a", "b"]


def test_make_answer_noul():
    q = Question("n", "noul", "?", {})
    yes = make_answer(q, {"yes": 0.9, "no": 0.1}, "local")
    assert (yes.choice, yes.decided, yes.p_yes, yes.backend) == ("yes", True, 0.9, "local")
    assert yes.probabilities == pytest.approx({"yes": 0.9, "no": 0.1})
    mid = make_answer(q, {"yes": 0.5, "no": 0.5}, "md1", Thresholds(yes=0.8, no=0.2))
    assert (mid.choice, mid.decided, mid.backend) == (None, False, "md1")


def test_make_answer_choice_fills_missing_labels():
    q = Question("c", "choice", "?", {"a": "", "b": "", "c": ""})
    a = make_answer(q, {"a": 0.6, "b": 0.4}, "local", Thresholds(choice=0.5))
    assert a.choice == "a" and a.decided and a.p_yes is None
    assert a.probabilities == {"a": 0.6, "b": 0.4, "c": 0.0}
    assert make_answer(q, {"a": 0.6, "b": 0.4}, "local").choice is None


def _decision():
    answers = {
        "lane": Answer("lane", "proof", {"proof": 0.91234, "test": 0.05, "human": 0.03766}, None, True, "local"),
        "touches_money_or_access": Answer("touches_money_or_access", "yes", {"yes": 0.95, "no": 0.05}, 0.95,
                                          True, "md1"),
    }
    return RoutingDecision("WI-1", answers, "proof", "feature", True, False, ["why"])


def test_routing_decision_round_trips_through_json():
    d = _decision()
    assert RoutingDecision.from_dict(json.loads(json.dumps(d.to_dict()))) == d


def test_backend_summary():
    d = _decision()
    assert d.backend == "mixed"
    d.answers["touches_money_or_access"].backend = "local"
    assert d.backend == "local"


def test_route_record_matches_lifecycle_schema():
    rec = _decision().route_record()
    assert set(rec) == {"lane", "work_type", "load_graph", "abstained", "backend", "probabilities"}
    assert rec["probabilities"]["lane"] == {"proof": 0.9123, "test": 0.05, "human": 0.0377}
    assert (rec["lane"], rec["work_type"], rec["load_graph"], rec["abstained"]) == ("proof", "feature", True, False)
