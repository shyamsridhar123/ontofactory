import json
import os
from types import SimpleNamespace

import pytest

from ontofactory.lifecycle import model
from ontofactory.lifecycle.model import Item, Run, Stage, load, route_record, save, save_items

ITEM_KEYS = {"id", "type", "title", "issue_url", "route", "stages", "pr_url", "receipt", "metrics", "suspects"}
STAGE_KEYS = {"name", "status", "started_at", "finished_at", "evidence"}


def sample(item_id="LFS-1", status="passed") -> Item:
    return Item(
        id=item_id, type="feature", title="Discount approval", issue_url="https://github.com/o/r/issues/1",
        route={"lane": "proof", "work_type": "feature", "load_graph": True, "abstained": False,
               "backend": "local", "probabilities": {"lane": {"proof": 0.91, "test": 0.07, "human": 0.02}}},
        stages=[Stage("intake", "passed", "2026-11-26T09:00:00+00:00", "2026-11-26T09:00:05+00:00", "read #1"),
                Stage("route", status, "2026-11-26T09:00:05+00:00", None, "")],
        pr_url=None, receipt={"proved": 5, "checked": 1, "trusted": 2, "uncovered": 0},
        metrics={"lead_time_s": 5.0, "agent_cost_usd": 0.0, "mutation_score": None},
    )


def test_round_trip_keeps_the_fixed_field_names(tmp_path):
    path = tmp_path / "factory-runs" / "lifecycle.json"
    save(Run(repo="o/r", items=[sample()]), path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {"version", "repo", "items"} and raw["version"] == 1 and raw["repo"] == "o/r"
    assert set(raw["items"][0]) == ITEM_KEYS
    assert all(set(s) == STAGE_KEYS for s in raw["items"][0]["stages"])
    assert raw["items"][0]["route"]["probabilities"]["lane"]["proof"] == 0.91
    assert load(path) == Run(repo="o/r", items=[sample()])


def test_save_items_merges_by_id_so_runs_append_and_update(tmp_path):
    path = tmp_path / "lifecycle.json"
    save_items(path, [sample("LFS-1", "running")], repo="o/r")
    save_items(path, [sample("LFS-2")])  # another run appends its own item
    save_items(path, [sample("LFS-1", "passed")])  # the first run resumes and updates in place
    run = load(path)
    assert [i.id for i in run.items] == ["LFS-1", "LFS-2"]
    assert run.item("LFS-1").stage("route").status == "passed"
    assert run.repo == "o/r"


def test_failed_replace_leaves_the_old_file_and_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "lifecycle.json"
    save(Run(items=[sample("LFS-1")]), path)
    before = path.read_bytes()

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(model.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        save(Run(items=[sample("LFS-1"), sample("LFS-2")]), path)
    assert path.read_bytes() == before
    assert os.listdir(tmp_path) == ["lifecycle.json"]


def test_load_of_missing_file_is_an_empty_run(tmp_path):
    assert load(tmp_path / "nope.json") == Run()


def test_bad_records_are_rejected():
    with pytest.raises(ValueError, match="status must be one of"):
        Stage("intake", "done")
    with pytest.raises(ValueError, match="unknown stage"):
        Stage("review", "passed")
    with pytest.raises(ValueError, match="version"):
        Run.from_dict({"version": 2, "items": []})
    with pytest.raises(ValueError, match="'LFS-9'.*colour"):
        Item.from_dict({"id": "LFS-9", "colour": "red"})


def test_item_stage_lookup_and_done():
    item = sample(status="waiting")
    assert item.stage("intake").evidence == "read #1"
    assert item.done("intake") and not item.done("route") and not item.done("plan")
    assert item.stage("plan") is None


def test_route_record_uses_only_documented_decision_fields():
    answer = lambda probs, backend: SimpleNamespace(probabilities=probs, backend=backend)  # noqa: E731
    decision = SimpleNamespace(
        lane="proof", work_type="feature", load_graph=1, abstained=False,
        answers={"lane": answer({"proof": 0.912345, "test": 0.05, "human": 0.037655}, "local"),
                 "work_type": answer({"feature": 0.8, "bug": 0.2}, "local")})
    record = route_record(decision)
    assert record == {"lane": "proof", "work_type": "feature", "load_graph": True, "abstained": False,
                      "backend": "local",
                      "probabilities": {"lane": {"proof": 0.9123, "test": 0.05, "human": 0.0377},
                                        "work_type": {"feature": 0.8, "bug": 0.2}}}
    decision.answers["lane"].backend = "md1"
    assert route_record(decision)["backend"] == "mixed"
