import subprocess
from pathlib import Path
from types import SimpleNamespace

from ontofactory.engine import copilot
from ontofactory.lifecycle.metrics import add_engine_result, escaped_defects, item_metrics, summarize
from ontofactory.lifecycle.model import Item, Run, Stage

ENGINE_FIXTURES = Path(__file__).parent / "fixtures" / "engine"


def copilot_result(name):
    return copilot.parse_events((ENGINE_FIXTURES / name).read_text(encoding="utf-8").splitlines())


def stage(name, start, end, status="passed"):
    return Stage(name, status, f"2026-11-26T09:{start}+00:00", f"2026-11-26T09:{end}+00:00" if end else None, "")


def merged_item(item_id, pr, lane="proof", abstained=False):
    return Item(id=item_id, type="feature", pr_url=pr,
                route={"lane": lane, "abstained": abstained, "probabilities": {}},
                stages=[stage("merge", "00:00", "00:01")])


def test_engine_results_accumulate_cost_tokens_and_calls():
    metrics = {}
    for cost in (0.25, None):
        add_engine_result(metrics, SimpleNamespace(
            cost_usd=cost, duration_s=10.0,
            usage={"input_tokens": 100, "output_tokens": 7, "cache_read_input_tokens": 50, "service_tier": "x"}))
    assert metrics["agent_calls"] == 2
    assert metrics["agent_cost_usd"] == 0.25
    assert metrics["agent_duration_s"] == 20.0
    assert metrics["agent_tokens"] == {"input_tokens": 200, "output_tokens": 14, "cache_read_input_tokens": 100}


def test_copilot_token_counts_premium_requests_and_model_are_kept():
    """Copilot names its token kinds input, cache_read, cache_write and output (copilot_ok.jsonl:4).
    Keeping only keys that end in _tokens left agent_tokens {} on every Larkspur item."""
    metrics = {}
    for _ in range(2):
        add_engine_result(metrics, copilot_result("copilot_ok.jsonl"))
    assert metrics["agent_calls"] == 2 and metrics["agent_failed_calls"] == 0
    assert metrics["agent_tokens"] == {"input": 6, "cache_read": 22234, "cache_write": 19392, "output": 10}
    assert metrics["agent_premium_requests"] == 2
    assert metrics["agent_models"] == ["gpt-6.1-sol"]


def test_failed_calls_are_recorded_as_failed_and_add_no_usage(monkeypatch, tmp_path):
    """A timeout, a start failure and an error before any usage checkpoint (copilot_error.jsonl, built
    from the event types Copilot writes) are failed calls: counted as failed, never as calls that used
    nothing, and their tokens, premium requests and model stay unknown."""
    monkeypatch.setattr(copilot.shutil, "which", lambda c: r"C:\Tools\copilot.EXE")
    failures = iter([subprocess.TimeoutExpired("copilot", 1), OSError("the system cannot find the file")])

    def fake_run(argv, **kw):
        raise next(failures)

    monkeypatch.setattr(copilot.subprocess, "run", fake_run)
    engine = copilot.CopilotEngine(timeout_s=1)
    results = [engine.run("x", cwd=tmp_path, allowed_tools=["Read"]) for _ in range(2)]
    results.append(copilot_result("copilot_error.jsonl"))  # its result event still reports premiumRequests 0
    assert [r.ok for r in results] == [False, False, False]

    metrics = {}
    for result in results:
        add_engine_result(metrics, result)
    assert metrics["agent_calls"] == 3 and metrics["agent_failed_calls"] == 3
    assert metrics["agent_tokens"] == {}
    assert "agent_premium_requests" not in metrics and "agent_models" not in metrics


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
