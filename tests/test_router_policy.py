import dataclasses
import hashlib
import json
import os

import pytest

from ontofactory.router import features, local, policy
from ontofactory.router.contract import Thresholds
from ontofactory.router.md1 import ENV_API_KEY, ENV_DEPLOYMENT, ENV_ENDPOINT, ENV_TIMEOUT

ITEM = {"id": "WI-7", "title": "Refund rounding", "body": "Refunds are off by a cent.", "labels": ["bug"]}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No real decision endpoint and no shared in-process model cache."""
    for name in (ENV_ENDPOINT, ENV_DEPLOYMENT, ENV_API_KEY, ENV_TIMEOUT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(policy, "_MODELS", {})


def spread(top: str, p: float, labels: list[str]) -> dict[str, float]:
    rest = (1 - p) / (len(labels) - 1)
    return {label: p if label == top else rest for label in labels}


def probs(wt="bug", wt_p=0.9, lane="proof", lane_p=0.9, graph=0.9, money=0.95):
    return {"work_type": spread(wt, wt_p, policy.LABEL_SETS["work_type"]),
            "lane": spread(lane, lane_p, policy.LABEL_SETS["lane"]),
            "needs_code_graph": {"yes": graph, "no": 1 - graph},
            "touches_money_or_access": {"yes": money, "no": 1 - money}}


class StubModel:
    def __init__(self, p):
        self.p, self.calls = p, []

    def predict_proba(self, work_item, concept_hits=()):
        self.calls.append((work_item, list(concept_hits)))
        return self.p


class FakeClient:
    def __init__(self, answers, error=None):
        self.answers, self.error, self.states = answers, error, []

    def ask(self, state, questions):
        self.states.append(state)
        return {q.name: self.answers.get(q.name) for q in questions}, self.error


def route(p, **kw):
    return policy.route(ITEM, backend="local", model=StubModel(p), **kw)


def test_confident_proof_route_passes_concept_ids_to_the_model():
    stub = StubModel(probs())
    d = policy.route(ITEM, [("DocType:Sales Invoice", 0.7)], backend="local", model=stub)
    assert (d.lane, d.work_type, d.load_graph, d.abstained) == ("proof", "bug", True, False)
    assert d.work_item_id == "WI-7" and d.backend == "local"
    assert stub.calls[0][1] == ["DocType:Sales Invoice"]


def test_undecided_lane_abstains_to_human():
    d = route(probs(lane="test", lane_p=0.6, money=0.05))
    assert (d.lane, d.abstained) == ("human", True)
    assert "lane undecided; abstain to human" in d.reasons


def test_undecided_money_abstains_even_when_the_lane_is_decided():
    d = route(probs(lane="test", lane_p=0.95, money=0.5))
    assert (d.lane, d.abstained) == ("human", True)
    assert "touches_money_or_access undecided; abstain to human" in d.reasons


def test_money_yes_escalates_test_to_proof():
    d = route(probs(lane="test", lane_p=0.95, money=0.9))
    assert (d.lane, d.abstained) == ("proof", False)
    assert "touches_money_or_access=yes escalates lane test to proof" in d.reasons


def test_decided_human_lane_is_not_an_abstention():
    d = route(probs(lane="human", lane_p=0.9, money=0.9))
    assert (d.lane, d.abstained) == ("human", False)


def test_load_graph_follows_needs_code_graph():
    assert route(probs(graph=0.1)).load_graph is False
    d = route(probs(graph=0.5))
    assert d.load_graph is True and "needs_code_graph undecided; loading graph context" in d.reasons


def test_undecided_work_type_uses_the_best_guess():
    d = route(probs(wt="incident", wt_p=0.5))
    assert d.work_type == "incident" and not d.answers["work_type"].decided
    assert "work_type undecided; using best guess incident" in d.reasons


def test_thresholds_are_configurable():
    p = probs(lane="test", lane_p=0.6, money=0.3)
    assert route(p).lane == "human"
    d = route(p, thresholds=Thresholds(choice=0.5, yes=0.8, no=0.35))
    assert (d.lane, d.abstained) == ("test", False)


def test_reasons_describe_every_answer():
    d = route(probs())
    assert "lane: proof (top proof p=0.90, local)" in d.reasons
    assert "touches_money_or_access: yes (p_yes=0.95, local)" in d.reasons


def test_route_records_what_replay_needs_to_recompute_the_decision():
    """The factory log's route line carries this: the labels and concept hits the model read, the
    thresholds, the feature and policy versions, a digest of the question wording, the training data
    digest and which backend answered each question."""
    item = {**ITEM, "labels": ["bug", "lane:proof", "Type:bug"]}
    d = policy.route(item, [("DocType:Sales Invoice", 0.7)], backend="local", model=StubModel(probs()),
                     thresholds=Thresholds(0.75, 0.85, 0.15))
    p = d.provenance
    assert (p["labels"], p["concepts"]) == (["bug"], [["DocType:Sales Invoice", 0.7]])
    assert p["thresholds"] == {"choice": 0.75, "yes": 0.85, "no": 0.15}
    assert (p["feature_version"], p["rule_version"]) == (features.FEATURE_VERSION, policy.RULE_VERSION)
    wording = json.dumps([dataclasses.asdict(q) for q in policy.QUESTIONS], sort_keys=True)
    assert p["questions_sha256"] == hashlib.sha256(wording.encode("utf-8")).hexdigest()
    assert p["answered_by"] == dict.fromkeys(policy.LABEL_SETS, "local")
    assert p["train_sha256"] is None  # this stand-in model records no training digest
    assert json.loads(json.dumps(p)) == p


def test_md1_answers_with_per_question_local_fallback():
    client = FakeClient({"lane": {"proof": 0.85, "test": 0.1, "human": 0.05},
                         "work_type": spread("feature", 0.8, policy.LABEL_SETS["work_type"])})
    stub = StubModel(probs())
    d = policy.route(ITEM, ["Role:Sales Manager"], backend="md1", model=stub, client=client)
    assert {n: a.backend for n, a in d.answers.items()} == {
        "work_type": "md1", "lane": "md1", "needs_code_graph": "local", "touches_money_or_access": "local"}
    assert d.backend == "mixed" and d.route_record()["backend"] == "mixed"
    assert d.work_type == "feature" and len(stub.calls) == 1
    assert "Role:Sales Manager" in client.states[0] and "Refund rounding" in client.states[0]
    assert d.reasons[0] == "md1 gave no usable answer for needs_code_graph, touches_money_or_access; local answered"


def test_full_md1_answer_never_touches_the_local_model():
    full = probs(wt="feature")
    stub = StubModel(probs())
    d = policy.route(ITEM, backend="auto", model=stub, client=FakeClient(full))
    assert d.backend == "md1" and d.work_type == "feature" and stub.calls == []


def test_md1_failure_falls_back_to_local_without_putting_its_error_in_the_reasons():
    stub = StubModel(probs())
    d = policy.route(ITEM, backend="md1", model=stub, client=FakeClient({}, error="Md1Error: az exited 1 AADSTS700082"))
    assert d.backend == "local" and len(stub.calls) == 1
    assert d.reasons[0] == "md1 unavailable; local model answered every question"  # reasons go on the issue
    assert not any("AADSTS" in r for r in d.reasons)


def test_auto_builds_the_client_from_the_environment(monkeypatch):
    made = []

    def fake_from_env(cls, env=None, **kw):
        made.append(True)
        return FakeClient({}, error="URLError: offline")

    monkeypatch.setattr(policy.Md1Client, "from_env", classmethod(fake_from_env))
    d = policy.route(ITEM, backend="auto", model=StubModel(probs()))
    assert made and d.backend == "local" and d.reasons[0].startswith("md1 unavailable")


def test_auto_without_an_endpoint_is_local_only():
    d = policy.route(ITEM, backend="auto", model=StubModel(probs()))
    assert d.backend == "local" and not any(r.startswith("md1") for r in d.reasons)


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


def test_state_text():
    text = policy.state_text({"id": "WI-1", "title": "T", "body": "B" * 9000, "labels": [{"name": "bug"}]},
                             ["DocType:Item"])
    assert text.startswith("Software work item WI-1: T\nLabels: bug\nOntology concepts matched: DocType:Item\n\nB")
    assert len(text) == policy.STATE_MAX_CHARS


def test_questions_match_the_design():
    assert [(q.name, q.type, q.labels) for q in policy.QUESTIONS] == [
        ("work_type", "choice", ["feature", "bug", "incident", "question", "chore"]),
        ("lane", "choice", ["proof", "test", "human"]),
        ("needs_code_graph", "noul", ["no", "yes"]),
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
    assert a["targets"] == {"work_type": "bug", "lane": "test", "needs_code_graph": "no",
                            "touches_money_or_access": "yes"}
    assert (a["labels"], a["concepts"]) == (["bug"], ["DocType:Item"])
    assert (b["title"], b["body"], b["labels"]) == ("t2", "b2", ["ui"])
    assert b["targets"] == {"work_type": "feature", "needs_code_graph": "yes", "touches_money_or_access": "no"}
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
