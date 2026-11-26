import json
import math
import random
import time

import pytest

from ontofactory.router import local
from ontofactory.router.features import featurize

TOPICS = {
    "money": ["invoice", "price", "tax", "refund", "discount"],
    "ui": ["button", "layout", "color", "font", "screen"],
    "ops": ["disk", "server", "deploy", "latency", "memory"],
}
FILLER = ["please", "the", "page", "team", "today", "users", "report", "again"]
LABEL_SETS = {"topic": ["money", "ui", "ops"], "flag": ["no", "yes"]}


def make_examples(n_per: int, seed: int = 3) -> list[dict]:
    rng = random.Random(seed)
    out = []
    for label, vocab in TOPICS.items():
        for _ in range(n_per):
            out.append({
                "title": " ".join(rng.sample(vocab, 2) + rng.sample(FILLER, 2)),
                "body": " ".join(rng.choice(vocab + FILLER) for _ in range(12)),
                "labels": [], "concepts": [],
                "targets": {"topic": label, "flag": "yes" if label == "money" else "no"},
            })
    return out


@pytest.fixture(scope="module")
def model():
    return local.train(make_examples(12), LABEL_SETS)


def test_train_softmax_fits_separable_data():
    exs = make_examples(10)
    X = [featurize(e) for e in exs]
    y = [LABEL_SETS["topic"].index(e["targets"]["topic"]) for e in exs]
    m = local.train_softmax(X, y, LABEL_SETS["topic"])
    preds = [max(m.proba(x).items(), key=lambda kv: kv[1])[0] for x in X]
    assert preds == [e["targets"]["topic"] for e in exs]
    assert m.weights and all(w[-1] == 0.0 for w in m.weights.values())  # reference class


def test_model_generalises_to_unseen_items(model):
    probs = model.predict_proba({"title": "refund on invoice", "body": "the tax and price are off"})
    assert max(probs["topic"], key=probs["topic"].get) == "money"
    assert probs["flag"]["yes"] > 0.5
    probs = model.predict_proba({"title": "server disk", "body": "latency after deploy"})
    assert max(probs["topic"], key=probs["topic"].get) == "ops"
    assert math.isclose(sum(probs["topic"].values()), 1.0)


def test_training_is_deterministic(model):
    again = local.train(make_examples(12), LABEL_SETS)
    for name, m in model.models.items():
        assert again.models[name].weights == m.weights
        assert again.models[name].bias == m.bias
        assert again.models[name].temperature == m.temperature


def test_calibration_record(model):
    cal = model.models["topic"].calibration
    assert cal["n_val"] == 6  # floor(12 * 0.2) per label, three labels
    assert local.T_MIN <= cal["temperature"] <= local.T_MAX
    assert cal["val_nll_after"] <= cal["val_nll_before"]
    assert model.models["topic"].temperature == cal["temperature"]


def test_save_load_round_trip(model, tmp_path):
    path = model.save(tmp_path / "sub" / "m.json")
    loaded = local.LocalModel.load(path)
    item = {"title": "price of the refund", "body": "invoice tax"}
    want, got = model.predict_proba(item), loaded.predict_proba(item)
    for name in want:
        assert got[name] == pytest.approx(want[name], abs=1e-4)
    assert loaded.meta == model.meta and loaded.dim == model.dim
    assert [p.name for p in tmp_path.joinpath("sub").iterdir()] == ["m.json"]  # no temp files left


def test_load_rejects_foreign_or_stale_files(model, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": "something/else"}), encoding="utf-8")
    with pytest.raises(ValueError):
        local.LocalModel.load(bad)
    data = json.loads(model.save(tmp_path / "m.json").read_text(encoding="utf-8"))
    data["meta"]["feature_version"] = -1
    bad.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        local.LocalModel.load(bad)


def test_fit_temperature_softens_overconfident_logits():
    logits = [[4.0, 0.0]] * 6 + [[0.0, 4.0]] * 4  # label 0 is right 6 times out of 10
    y = [0] * 10
    t = local.fit_temperature(logits, y)
    assert t > 1.0
    assert local.nll(logits, y, t) < local.nll(logits, y)


def test_fit_temperature_sharpens_underconfident_logits():
    logits = [[0.3, 0.0]] * 10
    y = [0] * 10
    assert local.fit_temperature(logits, y) < 1.0


def test_temperature_softens_predictions():
    m = local.Softmax(["a", "b"], [0.0, 0.0], {1: [2.0, 0.0]})
    sharp = m.proba({1: 1.0})["a"]
    m.temperature = 2.0
    assert 0.5 < m.proba({1: 1.0})["a"] < sharp


def test_expected_calibration_error_known_values():
    assert local.expected_calibration_error([0.95, 0.95, 0.65, 0.65], [True, False, True, True]) == pytest.approx(0.4)
    assert local.expected_calibration_error([1.0], [True]) == pytest.approx(0.0)
    assert local.expected_calibration_error([], []) == 0.0


def test_stratified_split():
    y = [0] * 10 + [1] * 5 + [2] * 4
    train, val = local.stratified_split(y, 0.2, seed=0)
    assert sorted(train + val) == list(range(len(y)))
    assert [y[i] for i in val].count(0) == 2 and [y[i] for i in val].count(1) == 1
    assert 2 not in [y[i] for i in val]
    assert (train, val) == local.stratified_split(y, 0.2, seed=0)


def test_train_rejects_non_featurize_vectors():
    with pytest.raises(ValueError):
        local.train_softmax([{1: 0.5, 2: 0.1}], [0], ["a", "b"])


def test_examples_without_a_target_are_skipped_and_empty_question_fails():
    exs = make_examples(6)
    for e in exs[::2]:
        del e["targets"]["flag"]
    m = local.train(exs, LABEL_SETS)
    assert set(m.models) == {"topic", "flag"}
    with pytest.raises(ValueError):
        local.train(exs, {"missing": ["a", "b"]})


def test_training_200_examples_with_four_questions_under_5_cpu_seconds():
    # Pseudo-words give about 385 features per example, three times the shipped data's average.
    rng = random.Random(4)
    vocab = ["".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rng.randint(3, 10)))
             for _ in range(3000)]
    label_sets = {"work_type": ["feature", "bug", "incident", "question", "chore"],
                  "lane": ["proof", "test", "human"],
                  "needs_code_graph": ["no", "yes"], "touches_money_or_access": ["no", "yes"]}
    exs = [{"title": " ".join(rng.choices(vocab, k=10)), "body": " ".join(rng.choices(vocab, k=40)),
            "labels": [], "concepts": [],
            "targets": {q: rng.choice(labels) for q, labels in label_sets.items()}} for _ in range(200)]
    start = time.process_time()
    m = local.train(exs, label_sets)
    assert time.process_time() - start < 5.0
    assert m.meta["n_examples"] == 200 and set(m.models) == set(label_sets)
