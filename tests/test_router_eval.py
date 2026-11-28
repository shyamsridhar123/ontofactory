import json

import pytest

from ontofactory.router import eval as router_eval
from ontofactory.router.policy import LABEL_SETS


def spread(top, p, labels):
    rest = (1 - p) / (len(labels) - 1)
    return {label: p if label == top else rest for label in labels}


def predicted(wt, wt_p, lane, lane_p, graph, money):
    return {"work_type": spread(wt, wt_p, LABEL_SETS["work_type"]),
            "lane": spread(lane, lane_p, LABEL_SETS["lane"]),
            "needs_code_graph": {"yes": graph, "no": 1 - graph},
            "touches_money_or_access": {"yes": money, "no": 1 - money}}


# title -> (targets, model output). Hand-computed expectations are in the test below.
CASES = {
    "e1": ({"work_type": "feature", "lane": "proof", "needs_code_graph": True, "touches_money_or_access": True},
           predicted("feature", 0.9, "proof", 0.8, 0.9, 0.95)),
    "e2": ({"work_type": "bug", "lane": "test", "needs_code_graph": False, "touches_money_or_access": False},
           predicted("bug", 0.6, "test", 0.9, 0.1, 0.1)),
    "e3": ({"work_type": "question", "lane": "human", "needs_code_graph": False, "touches_money_or_access": False},
           predicted("question", 0.75, "test", 0.6, 0.5, 0.05)),
    "e4": ({"work_type": "incident", "lane": "test", "needs_code_graph": True, "touches_money_or_access": False},
           predicted("bug", 0.8, "test", 0.95, 0.85, 0.5)),
}


class TableModel:
    def predict_proba(self, work_item, concept_hits=()):
        return CASES[work_item["title"]][1]


@pytest.fixture
def heldout(tmp_path):
    path = tmp_path / "heldout.jsonl"
    path.write_text("\n".join(json.dumps({"id": t, "title": t, "body": "", **targets})
                              for t, (targets, _) in CASES.items()), encoding="utf-8")
    return path


def test_macro_f1_known_values():
    assert router_eval.macro_f1(["a", "a", "b", "b"], ["a", "b", "b", "b"]) == pytest.approx((2 / 3 + 0.8) / 2)
    assert router_eval.macro_f1([], []) == 0.0


def test_evaluate_matches_hand_computed_metrics(heldout):
    r = router_eval.evaluate(TableModel(), heldout)
    assert r["n"] == 4
    assert r["accuracy"] == pytest.approx({q: 0.75 for q in LABEL_SETS})
    # e3: lane 0.6 is undecided; e4: touches_money_or_access p_yes 0.5 is undecided
    assert r["abstain_rate"] == 0.5
    assert r["undecided_rate"]["work_type"] == 0.25 and r["undecided_rate"]["lane"] == 0.25
    assert r["decided_accuracy"]["work_type"] == pytest.approx(2 / 3)
    assert r["macro_f1"]["work_type"] == pytest.approx((1 + 2 / 3 + 1 + 0) / 4)
    # work_type confidences 0.9, 0.6, 0.75, 0.8 land in separate bins; only e4 is wrong
    assert r["ece"]["work_type"] == pytest.approx((0.1 + 0.4 + 0.25 + 0.8) / 4)
    assert r["confusion"]["lane"] == {"proof": {"proof": 1, "test": 0, "human": 0},
                                      "test": {"proof": 0, "test": 2, "human": 0},
                                      "human": {"proof": 0, "test": 1, "human": 0}}
    assert r["confusion"]["work_type"]["incident"]["bug"] == 1


def test_evaluate_skips_missing_targets(tmp_path):
    path = tmp_path / "partial.jsonl"
    path.write_text(json.dumps({"title": "e1", "lane": "proof"}), encoding="utf-8")
    r = router_eval.evaluate(TableModel(), path)
    assert r["accuracy"]["lane"] == 1.0 and r["accuracy"]["work_type"] == 0.0
    assert sum(sum(row.values()) for row in r["confusion"]["work_type"].values()) == 0


def test_main_prints_a_json_report(heldout, monkeypatch, capsys):
    monkeypatch.setattr(router_eval, "get_local_model", lambda: TableModel())
    assert router_eval.main([str(heldout)]) == 0
    assert json.loads(capsys.readouterr().out)["abstain_rate"] == 0.5


def test_wilson_and_exact_mcnemar_known_values():
    assert router_eval.wilson(0, 10) == [0.0, 0.2775] and router_eval.wilson(5, 10) == [0.2366, 0.7634]
    assert router_eval.wilson(1, 1) == [0.2065, 1.0] and router_eval.wilson(0, 0) is None
    assert router_eval.mcnemar(5, 0) == 0.0625 and router_eval.mcnemar(1, 9) == 0.0215
    assert router_eval.mcnemar(3, 3) == 1.0 and router_eval.mcnemar(0, 0) == 1.0


def test_replay_scores_any_lane_policy_on_the_same_examples(heldout):
    """Two policies over CASES (labelled lanes proof, test, human, test): the table model's top lane, with
    its probabilities, and a rule that always says test. Hand-computed expectations."""
    def table(ex):
        lanes = CASES[ex["title"]][1]["lane"]
        return max(lanes, key=lanes.get), lanes

    r = router_eval.replay({"table": table, "always-test": lambda ex: ("test", None)},
                           router_eval.load_examples(heldout))
    t, a = r["policies"]["table"], r["policies"]["always-test"]
    assert r["n"] == 4 and t["lanes"] == {"e1": "proof", "e2": "test", "e3": "test", "e4": "test"}
    assert (t["lane_accuracy"], a["lane_accuracy"]) == (0.75, 0.5)
    assert t["unsafe_misses"] == {"count": 0, "of": 1, "rate": 0.0, "wilson95": [0.0, 0.7935]}
    assert a["unsafe_misses"] == {"count": 1, "of": 1, "rate": 1.0, "wilson95": [0.2065, 1.0]}
    assert (t["human_stops"], t["human_stop_rate"]) == (0, 0.0)
    assert (t["macro_f1"], a["macro_f1"]) == (0.6, 0.2222)  # (1 + 0.8 + 0) / 3 and (0 + 2/3 + 0) / 3
    # lane confidences 0.8, 0.9, 0.6, 0.95 with e3 wrong: (|1 - 0.8| + |2 - 1.85| + |0 - 0.6|) / 4
    assert t["ece"] == 0.2375 and a["ece"] is None
    assert t["confusion"]["human"] == {"proof": 0, "test": 1, "human": 0}
    assert r["mcnemar"] == [{"a": "table", "b": "always-test", "only_a_right": 1, "only_b_right": 0, "p_exact": 1.0}]
