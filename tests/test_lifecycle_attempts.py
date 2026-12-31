"""The factory log refuses, before writing, any line the mission gate's log reader would refuse
(gates/mission_gate.py, log, _shape and check 8): one such line in larkspur-erp's append-only log would fail
every check that reads the log, for good."""

import pytest

from ontofactory.lifecycle import attempts

TEXT = "Approval before big discounts\n\nAbove 10% needs a Sales Manager."
EVERY = {"ts": "2026-11-28T09:00:00+00:00", "item": "LFS-1", "sha": "a" * 40, "ontofactory_commit": "1" * 40}
GOOD = {
    "stage": {"kind": "stage", "stage": "plan", "status": "waiting"},
    "route": {"kind": "decision", "rule": "route", "verdict": "proof", "acted": True, "rule_version": 1, "issue": 1,
              "base": "a" * 40, "backend": "local", "lane_source": "router", "issue_text": TEXT,
              "issue_sha256": attempts.sha256(TEXT)},
    "check": {"kind": "decision", "rule": "B1", "verdict": "fail", "acted": False, "rule_version": 1,
              "base": "a" * 40, "head": "b" * 40},
    "agent": {"kind": "agent", "stage": "plan", "role": "plan", "tokens": dict.fromkeys(attempts.TOKENS, 7),
              "cost_usd": 0.0122305, "model": "claude-opus-5", "claude_cli": "2.1.295",
              "events": "factory-runs/events/x.jsonl", "events_sha256": "c" * 64, "prompts_sha256": "d" * 64,
              "brief_sha256": "e" * 64},
    "failed": {"kind": "agent", "stage": "verify", "role": "fix", "tokens": None, "cost_usd": None, "model": None,
               "claude_cli": None, "events": None, "events_sha256": None, "prompts_sha256": "d" * 64,
               "brief_sha256": "e" * 64, "error": "timed out after 3600s", "commit": None},
    "human": {"kind": "human", "action": "lane", "approver_kind": "person", "active_minutes": 4.5},
    "push": {"kind": "push", "head": "b" * 40, "pr": 3},
    "ci": {"kind": "ci", "head": "b" * 40, "passed": False},
    "end": {"kind": "end", "outcome": "infra"},
}
BAD = [
    ("stage", {"status": "running"}),
    ("stage", {"stage": "review"}),
    ("route", {"issue_sha256": "f" * 64}),  # not the sha256 of the text
    ("route", {"lane_source": "model"}),
    ("route", {"acted": "yes"}),
    ("check", {"head": "HEAD"}),
    ("agent", {"events": None, "events_sha256": None}),  # no raw events, and no error
    ("agent", {"tokens": {"input_tokens": 7, "output_tokens": 1}}),  # the API's usage keys, not the four kinds
    ("agent", {"tokens": {**dict.fromkeys(attempts.TOKENS, 7), "output": 7.0}}),  # a float count
    ("agent", {"cost_usd": None}),  # no accounting record
    ("agent", {"cost_usd": True}),
    ("agent", {"brief_sha256": "brief"}),
    ("failed", {"tokens": {"input": 1}}),
    ("failed", {"cost_usd": 0.5}),  # a failed call carries no cost
    ("failed", {"events": "factory-runs/events/x.jsonl"}),  # events without their sha256
    ("agent", {"role": "fix"}),  # a fix line names its commit, or null
    ("human", {"approver_kind": "boss"}),
    ("human", {"active_minutes": -1}),
    ("human", {"action": "review"}),
    ("push", {"pr": "3"}),
    ("ci", {"passed": None}),
    ("end", {"outcome": "done"}),
]


def test_append_writes_every_kind_of_line_the_gate_reads(tmp_path):
    log = tmp_path / "attempts.jsonl"
    for fields in GOOD.values():
        attempts.append(log, {**EVERY, **fields})
    assert len(attempts.read(log)) == len(GOOD)


@pytest.mark.parametrize("kind, change", BAD, ids=[f"{k}-{'-'.join(c)}" for k, c in BAD])
def test_append_refuses_a_line_the_gate_would_reject(tmp_path, kind, change):
    log = tmp_path / "attempts.jsonl"
    attempts.append(log, {**EVERY, **GOOD["stage"]})
    before = log.read_bytes()
    with pytest.raises(ValueError, match="refusing"):
        attempts.append(log, {**EVERY, **GOOD[kind], **change})
    assert log.read_bytes() == before


@pytest.mark.parametrize("change", [{"ts": "2026-11-28T09:00:00"}, {"sha": "HEAD"}, {"item": ""},
                                    {"ontofactory_commit": None}, {"kind": "note"}])
def test_append_refuses_a_line_without_the_fields_every_line_has(tmp_path, change):
    with pytest.raises(ValueError, match="refusing"):
        attempts.append(tmp_path / "attempts.jsonl", {**EVERY, **GOOD["stage"], **change})
    assert not (tmp_path / "attempts.jsonl").exists()


def test_problems_wants_cost_usd_and_claude_cli():
    """Mission gate version 2 (KIND_KEYS, _shape and check 8): an agent line names cost_usd and claude_cli where version
    1 named premium_requests and copilot_cli, a counted line has four integer token counts and a numeric cost, and a
    failed line has null tokens, cost_usd, model and claude_cli."""
    line = {**EVERY, **GOOD["agent"]}
    assert attempts.problems(line) == [] and attempts.problems({**EVERY, **GOOD["failed"]}) == []
    v1 = {k: v for k, v in line.items() if k not in ("cost_usd", "claude_cli")} | {"premium_requests": 1,
                                                                                    "copilot_cli": "1.0.115-3"}
    assert attempts.problems(v1) == ["a agent line needs cost_usd, claude_cli"]
    for key in ("tokens", "cost_usd", "model", "claude_cli"):
        found = attempts.problems({**EVERY, **GOOD["failed"], key: GOOD["agent"][key]})
        assert found and "null tokens, cost_usd, model and claude_cli" in found[0]
    assert attempts.problems({**line, "cost_usd": None}) == [
        "a counted call needs integer input, cache_read, cache_write, output tokens and a numeric cost_usd"]


def test_read_reports_a_deeply_nested_line_as_a_broken_hash_chain(tmp_path):
    """#108: a line nested deeper than json.loads can decode is a broken hash chain, not a RecursionError."""
    log = tmp_path / "attempts.jsonl"
    log.write_text("[" * 100_000 + "]" * 100_000 + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"line 1: the hash chain is broken"):
        attempts.read(log)
