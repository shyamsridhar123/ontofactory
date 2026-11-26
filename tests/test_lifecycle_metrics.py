from types import SimpleNamespace

from ontofactory.lifecycle.metrics import add_engine_result, item_metrics, summarize
from ontofactory.lifecycle.model import Item, Run, Stage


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
