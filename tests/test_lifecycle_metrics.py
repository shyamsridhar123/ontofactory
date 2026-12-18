from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ontofactory.engine.claude import parse_stream
from ontofactory.lifecycle import runner
from ontofactory.lifecycle.metrics import (
    add_engine_result, counted, escaped_defects, failed_call, fingerprints, item_metrics, summarize,
)
from ontofactory.lifecycle.model import Item, Run, Stage

ENGINE_FIXTURES = Path(__file__).parent / "fixtures" / "engine"
R1_TOKENS = {"input": 4, "cache_read": 9071, "cache_write": 876, "output": 88}


def stream(name, returncode=0):
    """The EngineResult ClaudeEngine.run builds from this recorded stdout."""
    return parse_stream((ENGINE_FIXTURES / f"claude_stream_{name}.jsonl").read_bytes(), returncode, "")


def stage(name, start, end, status="passed"):
    return Stage(name, status, f"2026-11-26T09:{start}+00:00", f"2026-11-26T09:{end}+00:00" if end else None, "")


def merged_item(item_id, pr, lane="proof", abstained=False):
    return Item(id=item_id, type="feature", pr_url=pr,
                route={"lane": lane, "abstained": abstained, "probabilities": {}},
                stages=[stage("merge", "00:00", "00:01")])


def test_failed_call_is_not_counted():
    """One test decides counted against failed, the one the runner logs agent lines by: integer counts for the four
    token kinds, a numeric cost_usd and raw events as bytes, whatever ok or the subtype says."""
    ok = stream("ok")
    assert counted(ok) and not failed_call(ok) and runner.counted is counted
    assert counted(stream("max_turns")) and not stream("max_turns").ok  # a turn cap after the record is counted
    failed = [stream("token_failure", 1), stream("unreachable", 1), stream("partial"), stream("zeroed"),
              replace(ok, events=None), replace(ok, events=b""), replace(ok, events=ok.events.decode()),
              replace(ok, cost_usd=None), replace(ok, cost_usd=True), replace(ok, usage={**R1_TOKENS, "output": 88.0}),
              replace(ok, usage={k: v for k, v in R1_TOKENS.items() if k != "cache_write"}),
              SimpleNamespace(text="", usage=dict(R1_TOKENS), cost_usd=0.1, duration_s=1.0, ok=True, error=None)]
    assert [counted(r) for r in failed] == [False] * len(failed)
    assert all(failed_call(r) for r in failed)


def test_claude_token_kinds_cost_and_model_are_kept():
    """A counted call adds its four token kinds, its cost and its model; a failed call counts in agent_failed_calls and
    adds no tokens or model, so it never reads as a call that used nothing."""
    metrics = {}
    for result in (stream("ok"), stream("ok"), stream("two_models"), stream("token_failure", 1), stream("partial")):
        result.duration_s = 10.0
        add_engine_result(metrics, result)
    assert (metrics["agent_calls"], metrics["agent_failed_calls"], metrics["agent_duration_s"]) == (5, 2, 50.0)
    assert metrics["agent_tokens"] == {"input": 22, "cache_read": 27213, "cache_write": 2828, "output": 294}
    assert metrics["agent_cost_usd"] == pytest.approx(0.0122305 * 2 + 0.0125805, abs=2e-6)
    assert metrics["agent_models"] == ["claude-opus-5", "claude-haiku-4-5,claude-opus-5"]
    assert "agent_premium_requests" not in metrics


def test_item_metrics_derives_times_routing_and_receipt():
    item = Item(
        id="LFS-1",
        route={"lane": "proof", "probabilities": {"lane": {"proof": 0.9, "test": 0.1}}},
        receipt={"proved": 4, "checked": 1, "trusted": 2, "uncovered": 0, "refuted": 0},
        metrics={"agent_cost_usd": 1.5, "mutation_score": 0.8, "spec_hash": "abc"},
        stages=[stage("intake", "00:00", "00:10"), stage("ci", "05:00", "07:30"),
                stage("approve", "08:00", None, "running")],
    )
    m = item_metrics(item)
    assert m["lead_time_s"] == 450.0  # first start 09:00:00 to latest finish 09:07:30
    assert m["stage_durations_s"] == {"intake": 10.0, "ci": 150.0}
    assert m["ci_duration_s"] == 150.0
    assert m["routing_probabilities"] == {"lane": {"proof": 0.9, "test": 0.1}}
    assert m["receipt_counts"] == {"proved": 4, "checked": 1, "trusted": 2, "uncovered": 0}
    assert (m["agent_cost_usd"], m["mutation_score"], m["spec_hash"]) == (1.5, 0.8, "abc")


def test_item_metrics_of_a_fresh_item():
    m = item_metrics(Item(id="LFS-2"))
    assert m["lead_time_s"] == 0.0 and m["ci_duration_s"] is None
    assert m["agent_cost_usd"] == 0.0 and m["mutation_score"] is None


def test_compact_bend_receipt_counts_requirements_not_legacy_clauses_and_resets_cleanly():
    counts = {"bend-proved": 1, "runtime-tested": 2}
    pin = "a" * 64
    item = Item(id="SALE", receipt={"schema": "ontofactory.bend-receipt/v1",
                                    "gate_sha256": pin, "requirements": counts},
                metrics={"receipt_counts": {"proved": 999}})
    item.metrics = item_metrics(item)
    assert item.metrics["bend_receipt_counts"] == counts
    assert "receipt_counts" not in item.metrics
    item.metrics["bend_gate_sha256"] = "b" * 64
    assert "bend_receipt_counts" not in item_metrics(item)
    item.receipt = {"proved": 2}
    item.metrics = item_metrics(item)
    assert item.metrics["receipt_counts"]["proved"] == 2 and "bend_receipt_counts" not in item.metrics
    item.receipt = None
    assert "receipt_counts" not in item_metrics(item)


@pytest.mark.parametrize("change", [
    {"schema": "ontofactory.bend-receipt/v2"}, {"gate_sha256": "not-a-pin"},
    {"requirements": {"proved": 7}}, {"requirements": {"bend-proved": True, "runtime-tested": 0}},
    {"requirements": {"bend-proved": 1, "runtime-tested": -1}},
])
def test_unknown_or_malformed_native_summaries_do_not_reuse_either_counter(change):
    receipt = {"schema": "ontofactory.bend-receipt/v1", "gate_sha256": "a" * 64,
               "requirements": {"bend-proved": 3, "runtime-tested": 0}, **change}
    m = item_metrics(Item("SALE", receipt=receipt, metrics={"bend_receipt_counts": {}, "receipt_counts": {}}))
    assert not {"bend_receipt_counts", "receipt_counts"} & m.keys()


def test_summary_missing_its_schema_is_not_a_legacy_receipt():
    receipt = {"gate_sha256": "a" * 64, "requirements": {"bend-proved": 1, "runtime-tested": 2}}
    m = item_metrics(Item("SALE", receipt=receipt))
    assert not {"bend_receipt_counts", "receipt_counts"} & m.keys()


@pytest.mark.parametrize("status", ["running", "failed", "waiting", "skipped"])
def test_unverified_retry_suppresses_prior_native_counts(status):
    counts = {"bend-proved": 1, "runtime-tested": 2}
    receipt = {"schema": "ontofactory.bend-receipt/v1", "gate_sha256": "a" * 64, "requirements": counts}
    item = Item("SALE", receipt=receipt, stages=[Stage("verify", status)], metrics={"bend_receipt_counts": counts})
    assert "bend_receipt_counts" not in item_metrics(item)
    item.stage("verify").status = "passed"
    assert item_metrics(item)["bend_receipt_counts"] == counts


def test_summary_change_failure_rate_counts_merged_prs_an_incident_suspects():
    pr1, pr2 = "https://github.com/o/r/pull/3", "https://github.com/o/r/pull/4"
    incident = Item(id="INC-9", type="incident", suspects=[pr1],
                    route={"lane": "human", "abstained": True, "probabilities": {}})
    unmerged = Item(id="LFS-3", route={"lane": "test", "abstained": False}, pr_url="https://github.com/o/r/pull/5",
                    stages=[stage("merge", "00:00", "00:01", "failed")])
    run = Run(items=[merged_item("LFS-1", pr1), merged_item("LFS-2", pr2, lane="test"), incident, unmerged,
                     Item(id="LFS-4", metrics={"agent_cost_usd": 2.0})])
    s = summarize(run)
    assert s["items"] == 5
    assert s["by_lane"] == {"human": 1, "proof": 1, "test": 2, "unrouted": 1}
    assert s["abstentions"] == 1
    assert s["merged"] == 2
    assert s["failed_changes"] == ["LFS-1"]
    assert s["change_failure_rate"] == 0.5
    assert s["agent_cost_usd"] == 2.0


def test_summary_without_merges_has_no_failure_rate():
    assert summarize(Run(items=[Item(id="LFS-1")]))["change_failure_rate"] is None


@pytest.mark.parametrize("order, kind", [(("simulated", "person"), "person"), (("person", "simulated"), "simulated")])
def test_summary_counts_a_merged_item_by_its_last_approval_line(order, kind):
    """An item with two approval lines of different kinds counts once, by the kind of the later line."""
    log = [{"item": "LFS-1", "kind": "human", "action": "approval", "approver_kind": k} for k in order]
    split = summarize(Run(items=[merged_item("LFS-1", "https://github.com/o/r/pull/3")]), log)["merged_by_approver"]
    assert split == {"person": 0, "simulated": 0, "agent": 0, "unknown": 0, kind: 1}


def test_summary_counts_an_approver_kind_that_is_no_text_as_unknown():
    """Only attempts.append checks a line's fields, so an approver_kind in the log can be a list or an object. Such an
    approval counts its item as unknown, and summarize never hashes the value, which would raise TypeError."""
    approval = {"kind": "human", "action": "approval"}
    log = [{**approval, "item": "LFS-1", "approver_kind": ["person"]},
           {**approval, "item": "LFS-2", "approver_kind": {"kind": "person"}},
           {**approval, "item": "LFS-3", "approver_kind": "agent"}]
    items = [merged_item(f"LFS-{n}", f"https://github.com/o/r/pull/{n}") for n in (1, 2, 3)]
    split = summarize(Run(items=items), log)["merged_by_approver"]
    assert split == {"person": 0, "simulated": 0, "agent": 1, "unknown": 2}


def test_escaped_defects_count_incidents_follow_up_issues_and_confirmed_review_findings_on_merged_code():
    """gates/MISSION.md, phase 2: an escaped defect is a defect found in code after it merged. Incidents and follow-up
    issues that name a merged item's PR count, the run's own items through their suspects and other issues through
    follow_ups, and so do review findings on a merged PR once confirmed. Each issue or finding counts once per PR, and
    nothing on a PR that never merged is an escape: it was caught before merge."""
    pr1, pr2, pr3 = (f"https://github.com/o/r/pull/{n}" for n in (3, 4, 5))
    issue = "https://github.com/o/r/issues/{}".format
    items = [merged_item("LFS-1", pr1), merged_item("LFS-3", pr2, lane="test"),
             Item(id="INC-9", type="incident", issue_url=issue(9), suspects=[pr2]),
             Item(id="LFS-4", type="bug", issue_url=issue(11), suspects=[pr1]),  # a follow-up the factory worked
             Item(id="LFS-5", pr_url=pr3, stages=[stage("merge", "00:00", "00:01", "failed")]),
             Item(id="INC-10", type="incident", issue_url=issue(12), suspects=[pr3])]
    follow_ups = [{"issue": issue(13), "pr": pr1}, {"issue": issue(9), "pr": pr2}]  # #9 is INC-9's issue
    findings = [{"pr": pr1, "ref": "lfs1-review#F2", "confirmed": True},
                {"pr": pr1, "ref": "lfs1-review#F3", "confirmed": False}, {"pr": pr3, "ref": "r#F1", "confirmed": True}]
    assert escaped_defects(items, follow_ups, findings) == {
        "merged": 2, "defects": 4, "with_defects": 2, "rate": 1.0,
        "items": {"LFS-1": [{"source": "follow-up", "ref": issue(11)}, {"source": "follow-up", "ref": issue(13)},
                            {"source": "review", "ref": "lfs1-review#F2"}],
                  "LFS-3": [{"source": "incident", "ref": issue(9)}]}}
    assert summarize(Run(items=items))["escaped_defects"]["defects"] == 2  # the run record holds suspects only
    assert escaped_defects([]) == {"merged": 0, "defects": 0, "with_defects": 0, "rate": None, "items": {}}


def test_fingerprints_count_the_fix_lines_and_items_of_each_most_attempts_first():
    """#57: a fix line written before fingerprints existed has none and counts nowhere."""
    fix = {"kind": "agent", "role": "fix"}
    tests, f2p = "repository-tests|tests/a.py::t|KeyError", "fail-to-pass"
    lines = [{**fix, "item": "LFS-1", "fingerprint": tests}, {**fix, "item": "LFS-2", "fingerprint": f2p},
             {**fix, "item": "LFS-3", "fingerprint": f2p}, {**fix, "item": "LFS-3", "fingerprint": f2p},
             {**fix, "item": "LFS-4", "commit": None}, {"kind": "stage", "item": "LFS-4", "stage": "verify"}]
    assert list(fingerprints(lines).items()) == [(f2p, {"attempts": 3, "items": 2}),
                                                 (tests, {"attempts": 1, "items": 1})]
