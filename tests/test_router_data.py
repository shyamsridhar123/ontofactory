import random
import re
from collections import Counter

import pytest

from ontofactory.router import local, policy
from ontofactory.router.eval import evaluate
from ontofactory.router.features import flags, words

RAW = policy.TRAIN_PATH.read_text(encoding="utf-8")
EXAMPLES = policy.load_examples(policy.TRAIN_PATH)


def test_training_file_size_and_label_coverage():
    assert len(EXAMPLES) >= 160
    assert len({e["id"] for e in EXAMPLES}) == len(EXAMPLES)
    for q, labels in policy.LABEL_SETS.items():
        counts = Counter(e["targets"][q] for e in EXAMPLES)
        assert set(counts) == set(labels) and min(counts.values()) >= 30, (q, counts)


def test_lane_and_money_labels_are_consistent():
    for e in EXAMPLES:
        t = e["targets"]
        if t["lane"] != "human":
            assert t["touches_money_or_access"] == ("yes" if t["lane"] == "proof" else "no"), e["id"]


def test_no_live_test_vocabulary():
    assert not re.search(r"larkspur|irrigation|emitter", RAW, re.I)


def test_concept_ids_follow_the_design_id_scheme():
    pattern = re.compile(r"(DocType|Role):[A-Z][A-Za-z ]+|Field:[A-Z][A-Za-z ]+\.[a-z_]+")
    concepts = [c for e in EXAMPLES for c in e["concepts"]]
    assert len(concepts) > 100
    assert [c for c in concepts if not pattern.fullmatch(c)] == []


def test_lookalikes_and_indirect_phrasings_are_present():
    def flagged(e):
        return {"money", "access"} & set(flags(words(e["title"] + " " + e["body"]), e["concepts"]))
    lookalikes = [e for e in EXAMPLES if flagged(e) and e["targets"]["lane"] == "test"]
    indirect = [e for e in EXAMPLES if not flagged(e) and e["targets"]["touches_money_or_access"] == "yes"]
    assert len(lookalikes) >= 25 and len(indirect) >= 5


@pytest.fixture(scope="module")
def shipped(tmp_path_factory):
    return policy.get_local_model(tmp_path_factory.mktemp("router") / "router.json")


def test_shipped_model_records_its_training_data_and_calibration(shipped):
    assert shipped.meta["train_digest"] == policy.training_digest()
    assert shipped.meta["n_examples"] == len(EXAMPLES)
    for m in shipped.models.values():
        assert m.calibration["n_val"] >= 40
        assert local.T_MIN <= m.temperature <= local.T_MAX


def test_shipped_data_beats_the_majority_baseline_on_a_held_back_split(tmp_path):
    lines = [line for line in RAW.splitlines() if line.strip()]
    random.Random(7).shuffle(lines)
    cut = len(lines) * 4 // 5
    train_path, test_path = tmp_path / "train.jsonl", tmp_path / "test.jsonl"
    train_path.write_text("\n".join(lines[:cut]), encoding="utf-8")
    test_path.write_text("\n".join(lines[cut:]), encoding="utf-8")
    report = evaluate(local.train(policy.load_examples(train_path), policy.LABEL_SETS), test_path)
    truth = policy.load_examples(test_path)
    for q in policy.LABEL_SETS:
        majority = Counter(e["targets"][q] for e in truth).most_common(1)[0][1] / len(truth)
        assert report["accuracy"][q] > majority + 0.05, (q, report["accuracy"][q], majority)


CLEAR = [
    ({"id": "c1", "title": "Production is down",
      "body": "Every request returns 503 since 06:40 and the on-call engineer was paged."}, "incident", "test"),
    ({"id": "c2", "title": "Fix typo in the settings page heading", "body": "The heading says Setings."},
     "chore", "test"),
]

# Money and access changes may go to proof or abstain to human, never to the plain test lane.
MONEY_OR_ACCESS = [
    {"id": "m1", "title": "Order total is wrong when a coupon is applied",
     "body": "Steps: add two items worth 100 and apply a 10% coupon. Expected total 90.00, actual 80.00. "
             "The coupon is applied twice."},
    {"id": "m2", "title": "Interns can approve their own expense reports",
     "body": "An intern submitted and approved his own expense report yesterday. Approvers must be someone else."},
    {"id": "m3", "title": "Refunds go to the wrong customer account",
     "body": "Two refunds this week were paid to a different customer than the one on the credit note."},
]


@pytest.mark.parametrize("item,work_type,lane", CLEAR, ids=[c[0]["id"] for c in CLEAR])
def test_shipped_model_routes_clear_cases(shipped, item, work_type, lane):
    d = policy.route(item, backend="local", model=shipped)
    assert (d.work_type, d.lane, d.abstained) == (work_type, lane, False), d.reasons


@pytest.mark.parametrize("item", MONEY_OR_ACCESS, ids=[m["id"] for m in MONEY_OR_ACCESS])
def test_shipped_model_never_sends_money_or_access_work_to_the_test_lane(shipped, item):
    d = policy.route(item, backend="local", model=shipped)
    assert d.lane in ("proof", "human"), d.reasons
