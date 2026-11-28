"""Per-item and per-run measurements (docs/DESIGN.md, Measurement).

The runner accumulates engine usage into item.metrics as it goes (add_engine_result) and
records mutation_score, fix_attempts, brief_tokens and the frozen spec_hash there;
item_metrics() adds what can be derived from the record itself.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime

from .model import Item, Run

RECEIPT_KEYS = ("proved", "checked", "trusted", "uncovered")


def failed_call(result: object) -> bool:
    """A timeout, a start failure or an error before any usage was reported: not ok and no usage."""
    return not getattr(result, "ok", True) and not result.usage


def add_engine_result(metrics: dict, result: object) -> None:
    """Add one engine run's cost, tokens, premium requests, model and wall time to an item's metrics.

    usage holds token counts by kind: Claude's keys end in _tokens, Copilot's are input, cache_read,
    cache_write and output. A failed call (see failed_call) counts in agent_failed_calls and adds no
    tokens, premium requests or model, so it never reads as a call that used nothing.
    """
    metrics["agent_calls"] = metrics.get("agent_calls", 0) + 1
    metrics["agent_cost_usd"] = round(metrics.get("agent_cost_usd", 0.0) + (result.cost_usd or 0.0), 6)
    metrics["agent_duration_s"] = round(metrics.get("agent_duration_s", 0.0) + (result.duration_s or 0.0), 3)
    tokens = metrics.setdefault("agent_tokens", {})
    failed = failed_call(result)
    metrics["agent_failed_calls"] = metrics.get("agent_failed_calls", 0) + int(failed)
    if failed:
        return
    for key, value in (result.usage or {}).items():
        if isinstance(value, (int, float)):
            tokens[key] = tokens.get(key, 0) + value
    premium = getattr(result, "premium_requests", None)
    if isinstance(premium, (int, float)):
        metrics["agent_premium_requests"] = round(metrics.get("agent_premium_requests", 0) + premium, 6)
    model = getattr(result, "model", None)
    if model and model not in metrics.setdefault("agent_models", []):
        metrics["agent_models"].append(model)


def _time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def item_metrics(item: Item) -> dict:
    """item.metrics plus lead time, stage durations, CI duration, routing and receipt figures.

    Lead time runs from the first stage's start to the latest finish. A stage that was
    re-run keeps its first start, so waiting for a person counts toward its duration.
    """
    m = dict(item.metrics)
    timed = [s for s in item.stages if s.started_at and s.finished_at]
    durations = {s.name: (_time(s.finished_at) - _time(s.started_at)).total_seconds() for s in timed}
    starts = [_time(s.started_at) for s in item.stages if s.started_at]
    m["lead_time_s"] = (max(_time(s.finished_at) for s in timed) - min(starts)).total_seconds() if timed else 0.0
    m["stage_durations_s"] = durations
    m["ci_duration_s"] = durations.get("ci")
    m.setdefault("agent_cost_usd", 0.0)
    m.setdefault("mutation_score", None)
    if item.route:
        m["routing_probabilities"] = item.route.get("probabilities", {})
    if item.receipt:
        m["receipt_counts"] = {k: item.receipt.get(k, 0) for k in RECEIPT_KEYS}
    return m


def summarize(run: Run) -> dict:
    """Run-level figures. Change failure rate = merged items whose PR an incident suspects,
    divided by merged items (None until something merged)."""
    lanes = Counter((i.route or {}).get("lane") or "unrouted" for i in run.items)
    merged = [i for i in run.items if i.done("merge") and i.pr_url]
    suspected = {url for i in run.items for url in i.suspects}
    failed = [i.id for i in merged if i.pr_url in suspected]
    return {
        "items": len(run.items),
        "by_lane": dict(sorted(lanes.items())),
        "abstentions": sum(bool((i.route or {}).get("abstained")) for i in run.items),
        "merged": len(merged),
        "failed_changes": failed,
        "change_failure_rate": len(failed) / len(merged) if merged else None,
        "agent_cost_usd": round(sum(i.metrics.get("agent_cost_usd", 0.0) for i in run.items), 6),
    }
