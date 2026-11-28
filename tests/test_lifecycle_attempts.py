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
              "premium_requests": 1, "model": "m", "copilot_cli": "1.0", "events": "factory-runs/events/x.jsonl",
              "events_sha256": "c" * 64, "prompts_sha256": "d" * 64, "brief_sha256": "e" * 64},
    "failed": {"kind": "agent", "stage": "verify", "role": "fix", "tokens": None, "premium_requests": None,
               "model": None, "copilot_cli": None, "events": None, "events_sha256": None, "prompts_sha256": "d" * 64,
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
    ("agent", {"events": None, "events_sha256": None}),  # Claude Code: no raw events, and no error
    ("agent", {"tokens": {"input": 7, "output": 1}}),  # Claude's token kinds
    ("agent", {"premium_requests": None}),  # no result event
    ("agent", {"brief_sha256": "brief"}),
    ("failed", {"tokens": {"input": 1}}),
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
