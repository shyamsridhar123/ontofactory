"""Per-item and per-run measurements (docs/DESIGN.md, Measurement).

The runner accumulates engine usage into item.metrics as it goes (add_engine_result) and
records mutation_score, fix_attempts, brief_tokens and the frozen spec_hash there;
item_metrics() adds what can be derived from the record itself.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime

from ..pdd.bend_report import REQUIREMENT_STATUSES, SCHEMA as BEND_RECEIPT_SCHEMA
from .attempts import APPROVER_KINDS, TOKENS, hex64, number, whole
from .model import Item, Run

RECEIPT_KEYS = ("proved", "checked", "trusted", "uncovered")


def counted(result: object) -> bool:
    """A call mission gate version 2 recounts from its raw events (check 8): an integer for each of the four token
    kinds, a numeric cost_usd and the events as non-empty bytes, whatever ok or the subtype says. A turn cap, a budget
    stop, a timeout or a crash after the call's accounting record is counted; a refusal, a start failure, a call cut
    off before its first record and an engine that kept no events are not."""
    usage, events = getattr(result, "usage", None), getattr(result, "events", None)
    return (isinstance(usage, dict) and all(whole(usage.get(kind)) for kind in TOKENS)
            and number(getattr(result, "cost_usd", None)) and isinstance(events, bytes) and bool(events))


def failed_call(result: object) -> bool:
    """A call that is not counted: the factory log's failed (unmetered) call."""
    return not counted(result)


def add_engine_result(metrics: dict, result: object) -> None:
    """Add one engine run's cost, tokens, model and wall time to an item's metrics.

    usage holds the four token kinds of the call's last accounting record (input, cache_read, cache_write and
    output). A failed call (see failed_call) counts in agent_failed_calls and adds no tokens or model, so it
    never reads as a call that used nothing.
    """
    metrics["agent_calls"] = metrics.get("agent_calls", 0) + 1
    metrics["agent_cost_usd"] = round(metrics.get("agent_cost_usd", 0.0) + (result.cost_usd or 0.0), 6)
    metrics["agent_duration_s"] = round(metrics.get("agent_duration_s", 0.0) + (result.duration_s or 0.0), 3)
    tokens = metrics.setdefault("agent_tokens", {})
    failed = failed_call(result)
    metrics["agent_failed_calls"] = metrics.get("agent_failed_calls", 0) + int(failed)
    if failed:
        return
    for kind in TOKENS:
        tokens[kind] = tokens.get(kind, 0) + result.usage[kind]
    model = getattr(result, "model", None)
    if model and model not in metrics.setdefault("agent_models", []):
        metrics["agent_models"].append(model)


def _time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def item_metrics(item: Item) -> dict:
    """item.metrics plus lead time, stage durations, CI duration, routing and receipt figures.

    Lead time runs from the first stage's start to the latest finish. A stage that was
    re-run keeps its first start, so waiting for a person counts toward its duration.
    bend_receipt_counts measures native requirements, not legacy clauses or individual tests.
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
    # _save persists these derived figures. Never carry counts across a reset or receipt format change.
    m.pop("receipt_counts", None)
    m.pop("bend_receipt_counts", None)
    receipt = item.receipt
    if not isinstance(receipt, dict) or not receipt:
        return m
    if "schema" not in receipt and "gate_sha256" not in receipt:
        m["receipt_counts"] = {k: receipt.get(k, 0) for k in RECEIPT_KEYS}
    elif receipt.get("schema") == BEND_RECEIPT_SCHEMA:
        counts, pin = receipt.get("requirements"), receipt.get("gate_sha256")
        verify = item.stage("verify")
        if ((verify is None or verify.status == "passed") and hex64(pin) and pin == m.get("bend_gate_sha256", pin)
                and isinstance(counts, dict) and set(counts) == set(REQUIREMENT_STATUSES)
                and all(whole(n) and n >= 0 for n in counts.values())):
            m["bend_receipt_counts"] = counts.copy()
    return m


def summarize(run: Run, log: Iterable[dict] = ()) -> dict:
    """Run-level figures. Change failure rate = merged items whose PR an incident suspects,
    divided by merged items (None until something merged). Escaped defects come from the record's own
    items only (their suspects); escaped_defects takes follow-up issues and review findings too.
    merged_by_approver counts each merged item once, by the approver_kind of its last approval line in log, the
    factory log's lines. A merged item with no approval line, or whose last one names no APPROVER_KINDS kind, counts
    as unknown. Only attempts.append checks a line's fields, so this reads a line's fields with get."""
    lanes = Counter((i.route or {}).get("lane") or "unrouted" for i in run.items)
    merged = [i for i in run.items if i.done("merge") and i.pr_url]
    suspected = {url for i in run.items for url in i.suspects}
    failed = [i.id for i in merged if i.pr_url in suspected]
    approved = {r["item"]: r.get("approver_kind") for r in log
                if r.get("kind") == "human" and r.get("action") == "approval" and isinstance(r.get("item"), str)}
    approvers = Counter(kind if (kind := approved.get(i.id)) in APPROVER_KINDS else "unknown" for i in merged)
    return {
        "items": len(run.items),
        "by_lane": dict(sorted(lanes.items())),
        "abstentions": sum(bool((i.route or {}).get("abstained")) for i in run.items),
        "merged": len(merged),
        "merged_by_approver": {kind: approvers[kind] for kind in (*APPROVER_KINDS, "unknown")},
        "failed_changes": failed,
        "change_failure_rate": len(failed) / len(merged) if merged else None,
        "escaped_defects": escaped_defects(run.items),
        "agent_cost_usd": round(sum(i.metrics.get("agent_cost_usd", 0.0) for i in run.items), 6),
    }


def fingerprints(lines: Iterable[dict]) -> dict:
    """Per fingerprint on the fix lines of the factory log, most attempts first: how many fix lines name it
    (attempts) and how many items those lines belong to (items). A verify that gave up had one more failed attempt,
    which no fix line names; its stage evidence counts it. A fix line without an item id or a fingerprint text counts
    nowhere."""
    found: dict[str, list[str]] = {}
    for rec in lines:
        if (rec.get("kind") == "agent" and rec.get("role") == "fix" and isinstance(rec.get("item"), str)
                and isinstance(fingerprint := rec.get("fingerprint"), str) and fingerprint):
            found.setdefault(fingerprint, []).append(rec["item"])
    return {fp: {"attempts": len(items), "items": len(set(items))}
            for fp, items in sorted(found.items(), key=lambda kv: -len(kv[1]))}


def escaped_defects(items: Sequence[Item], follow_ups: Iterable[dict] = (), findings: Iterable[dict] = ()) -> dict:
    """Defects found in code after it merged (gates/MISSION.md, phase 2), per merged item: incidents and follow-up
    issues that name its PR (an item whose suspects list the PR counts as an incident when its type is incident,
    else as a follow-up; follow_ups adds issues the record lacks, as {"issue", "pr"}), and confirmed review findings
    on its PR ({"pr", "ref", "confirmed": True}). Each issue or finding counts once per PR. A PR that never merged
    has no escaped defect: whatever was found there was caught before merge. rate is the share of merged items with
    at least one."""
    merged = {i.pr_url: i.id for i in items if i.done("merge") and i.pr_url}
    found: dict[str, dict[str, str]] = {}  # item id -> {ref: source}

    def add(pr: object, ref: object, source: str) -> None:
        if pr in merged and ref:
            found.setdefault(merged[pr], {}).setdefault(str(ref), source)

    for item in items:
        for pr in item.suspects:
            add(pr, item.issue_url or item.id, "incident" if item.type == "incident" else "follow-up")
    for issue in follow_ups:
        add(issue.get("pr"), issue.get("issue"), "follow-up")
    for finding in findings:
        if finding.get("confirmed") is True:
            add(finding.get("pr"), finding.get("ref"), "review")
    per_item = {i: [{"source": s, "ref": r} for r, s in refs.items()] for i, refs in sorted(found.items())}
    return {"merged": len(merged), "defects": sum(map(len, per_item.values())), "with_defects": len(per_item),
            "rate": len(per_item) / len(merged) if merged else None, "items": per_item}
