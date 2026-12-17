"""Reconcile private fixture files. No external provider, billing system or reviewer is contacted."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.engine import claude
from ontofactory.engine.cell import gateway
from ontofactory.lifecycle import attempts
from test_cell_gateway import call, cell, metered, messages, COUNTS, COST, DEPLOYMENT, METERED

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/bend_authoring.py"
PRIVATE = "private fixture text must not be printed"
TOKENS = dict(input=1000, cache_read=30000, cache_write=2000, output=400)


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec = importlib.util.spec_from_file_location("bend_authoring", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_call(repo, message, *, item="ORDER", role="implement_bend", seconds=7.25, failed=False, change=None):
    data = dict(type="assistant", message=dict(id=message, model=DEPLOYMENT,
                                              content=[dict(type="text", text=PRIVATE)]))
    totals = {key: TOKENS[k] for k, key in claude.TOKENS.items()}
    result = dict(type="result", total_cost_usd=0.05, subtype="success", is_error=False,
                  modelUsage={DEPLOYMENT: totals})
    raw = b"".join(json.dumps(event).encode() + b"\n" for event in (data, data, result))
    if item != "ORDER":
        raw = b'{"type":"system","subtype":"init","session_id":"other-session"}\n' + raw
    pin = attempts.sha256(raw)
    name = f"factory-runs/events/{item}/{pin[:16]}.jsonl"
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_bytes(raw)
    rec = dict(kind="agent", item=item, ts="2026-12-16T10:00:00Z", sha="1"*40, ontofactory_commit="2"*40,
               role=role, stage="verify" if role == "fix_bend" else "implement", duration_s=seconds, tokens=TOKENS,
               cost_usd=0.05, model=DEPLOYMENT, claude_cli="fixture", events=name, events_sha256=pin,
               prompts_sha256="3"*64, brief_sha256="4"*64)
    if failed:
        rec.update(error=PRIVATE, tokens=None, cost_usd=None, model=None, claude_cli=None, events=None,
                   events_sha256=None)
    rec.update(change or {})
    attempts.append(repo / "factory-runs/attempts.jsonl", rec)
    return repo / name


def meter_row(ident):
    return dict(message_id_sha256=gateway.message_digest(ident), status=200, method="POST", path=gateway.PATH,
                usage=COUNTS, cost_usd=COST, request_sha256="a"*64, response_sha256="b"*64)


def export(tmp_path, *rows):
    path = tmp_path / "meter.jsonl"
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    return path


def test_two_roles_reconcile_by_reply_not_time_or_log_order(driver, tmp_path):
    repo = tmp_path / "repo"
    add_call(repo, "first")
    add_call(repo, "second", role="fix_bend", seconds=5)
    for kind in ("simulated", "agent", "person"):
        attempts.append(repo / "factory-runs/attempts.jsonl", dict(
            kind="human", item="ORDER", ts="2026-12-16T10:00:00Z", sha="1"*40, ontofactory_commit="2"*40,
            action="approval", approver_kind=kind, active_minutes=0, by=PRIVATE,
            **(dict(head="1"*40, review_id=57) if kind == "person" else {})))
    path = export(tmp_path, dict(meter_row("second"), cost_usd=0.01), meter_row("first"))
    result = driver.report(repo, "ORDER", "scripted", path)
    assert result["declared_source"] == "scripted" and not result["live_acceptance"]
    assert result["engine_elapsed_s"] == 12.25 and result["repair_calls"] == 1
    assert result["repair_elapsed_s"] == 5 and result["repair_meter_usd"] == 0.01
    assert result["cli_estimate_usd"] == 0.1 and result["billed_usd"] is None
    assert result["matched_meter_usd"] == pytest.approx(0.01 + COST)
    assert [c["matched_meter_usd"] for c in result["calls"]] == [COST, 0.01]
    assert [c["messages"] for c in result["calls"]] == [1, 1]
    assert [a["recorded_kind"] for a in result["approval_events"]] == ["simulated", "agent", "person"]
    assert [a["review_reference"] for a in result["approval_events"]] == [False, False, True]
    assert PRIVATE not in json.dumps(result)


def test_multiple_messages_count_once_each_and_reused_events_cannot_bill_two_items(driver, tmp_path):
    repo = tmp_path / "repo"
    file = add_call(repo, "first")
    first, _, last = file.read_bytes().splitlines()
    second = first.replace(b"first", b"other")
    raw = b"\n".join([first, first, second, last, b""])
    digest = attempts.sha256(raw)
    replacement = file.with_name(digest[:16] + ".jsonl")
    replacement.write_bytes(raw)
    log = repo / "factory-runs/attempts.jsonl"
    row = json.loads(log.read_bytes())
    row.update(events_sha256=digest, events=replacement.relative_to(repo).as_posix())
    log.write_bytes(json.dumps(row).encode() + b"\n")
    half = {k: n//2 for k, n in COUNTS.items()}
    meter = export(tmp_path, *(dict(meter_row(ident), usage=half) for ident in ("first", "other")))
    report = driver.report(repo, "ORDER", "scripted", meter)
    assert report["matched_meter_usd"] == pytest.approx(2*COST)
    assert report["calls"][0]["messages"] == 2
    other = {k: v for k, v in row.items() if k not in ("prev", "seq")}
    attempts.append(log, {**other, "item": "SECOND"})
    assert driver.report(repo, "ORDER", "scripted", meter)["matched_meter_usd"] is None


def test_shared_response_in_different_event_files_prices_neither_item(driver, tmp_path):
    repo = tmp_path / "repo"
    first = add_call(repo, "shared")
    second = add_call(repo, "shared", item="SECOND", role="fix_bend")
    assert first.read_bytes() != second.read_bytes()
    meter = export(tmp_path, meter_row("shared"))
    for item in ("ORDER", "SECOND"):
        result = driver.report(repo, item, "scripted", meter)
        assert result["matched_meter_usd"] is None and result["repair_meter_usd"] is None
        assert result["calls"][0]["matched_meter_usd"] is None


def test_other_item_does_not_claim_an_unrelated_meter_row(driver, tmp_path):
    repo = tmp_path / "repo"
    add_call(repo, "first")
    add_call(repo, "other", item="SECOND")
    meter = export(tmp_path, meter_row("first"))
    assert driver.report(repo, "ORDER", "scripted", meter)["matched_meter_usd"] == COST
    mixed = export(tmp_path, meter_row("first"), meter_row("other"))
    result = driver.report(repo, "ORDER", "scripted", mixed)
    assert result["unattributed_gateway_rows"] == 1 and result["matched_meter_usd"] is None


@pytest.mark.parametrize("other", ["failed", "partial", "missing"])
def test_unresolved_other_stream_cannot_make_a_shared_response_unique(driver, tmp_path, other):
    repo = tmp_path / "repo"
    add_call(repo, "shared")
    path = add_call(repo, "shared", item="SECOND")
    log = repo / "factory-runs/attempts.jsonl"
    first, last = log.read_bytes().splitlines()
    row = json.loads(last)
    row.update(error="not counted", tokens=None, cost_usd=None, model=None, claude_cli=None)
    if other == "partial":
        data = path.read_bytes() + b'{"type":'
        row["events_sha256"] = attempts.sha256(data)
        path = path.with_name(row["events_sha256"][:16] + ".jsonl")
        path.write_bytes(data)
        row["events"] = path.relative_to(repo).as_posix()
    elif other == "missing":
        path.unlink()
    log.write_bytes(first + b"\n" + json.dumps(row).encode() + b"\n")
    result = driver.report(repo, "ORDER", "scripted", export(tmp_path, meter_row("shared")))
    assert result["matched_meter_usd"] is result["calls"][0]["matched_meter_usd"] is None
    assert result["cli_estimate_usd"] == 0.05


def test_real_loopback_gateway_and_scripted_upstream_match(driver, tmp_path, metered):
    base, upstream, gw = metered
    upstream.chunks = [METERED[0].replace(b'"message":{', b'"message":{"id":"scripted-id",'), *METERED[1:]]
    assert call(base + gateway.PATH, messages())[0] == 200
    add_call(tmp_path / "repo", "scripted-id")
    result = driver.report(tmp_path / "repo", "ORDER", "scripted", gw.log_file)
    assert result["matched_meter_usd"] == pytest.approx(COST)
    assert not result["live_acceptance"] and result["billed_usd"] is None


@pytest.mark.parametrize("fault", [
    "absent", "old-format", "partial", "refused", "cut", "wrong-tokens", "negative", "extra", "duplicate",
    "no-price", "reused", "uncounted", "boolean",
])
def test_incomplete_or_ambiguous_meter_never_becomes_an_item_cost(driver, tmp_path, fault):
    repo = tmp_path / "repo"
    add_call(repo, "same", failed=fault == "uncounted", seconds=0)
    row = meter_row("same")
    if fault == "reused":
        add_call(repo, "same", role="fix_bend")
    if fault == "old-format":
        row.pop("message_id_sha256")
    row.update({
        "partial": {"usage": {}}, "refused": {"status": 402}, "cut": {"error": "IncompleteRead"},
        "wrong-tokens": {"usage": dict(COUNTS, output_tokens=1)}, "negative": {"cost_usd": -1},
        "no-price": {"cost_usd": None}, "boolean": {"cost_usd": True},
    }.get(fault, {}))
    rows = [row] + {"extra": [meter_row("elsewhere")], "duplicate": [row]}.get(fault, [])
    result = driver.report(repo, "ORDER", "operator-run", None if fault == "absent" else export(tmp_path, *rows))
    assert result["engine_elapsed_s"] is None and result["matched_meter_usd"] is None
    assert result["billed_usd"] is None and result["live_acceptance"] is False
    if fault == "uncounted":
        assert result["cli_estimate_usd"] is None


@pytest.mark.parametrize("fault", ["chain", "truncated", "events", "path", "role", "estimate", "usage", "missing"])
def test_changed_or_missing_inputs_refuse_the_report(driver, tmp_path, fault):
    repo = tmp_path / "repo"
    changed = {"role": {"role": "other"}, "path": {"events": "../file"},
               "estimate": {"cost_usd": 10}, "usage": {"tokens": dict(TOKENS, input=0)}}
    file = add_call(repo, "first", change=changed.get(fault))
    log = repo / "factory-runs/attempts.jsonl"
    if fault == "chain":
        add_call(repo, "second")
        log.write_bytes(log.read_bytes().replace(b"7.25", b"9.25", 1))
    elif fault == "truncated":
        log.write_bytes(log.read_bytes()[:-1])
    elif fault == "events":
        file.write_bytes(b"{}\n")
    with pytest.raises(ValueError):
        driver.report(repo, "OTHER" if fault == "missing" else "ORDER", "scripted")


def test_cli_does_not_print_event_bodies_or_follow_log_paths(tmp_path):
    repo = tmp_path / "repo"
    file = add_call(repo, "sensitive-id")
    args = [sys.executable, "-I", "-B", str(SCRIPT), "--repo", str(repo), "--item", "ORDER", "--source", "scripted"]
    for expected in (0, 2):
        result = subprocess.run(args, capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert result.returncode == expected
        assert all(s.encode() not in result.stdout + result.stderr for s in (PRIVATE, "sensitive-id", str(tmp_path)))
        if not expected:
            assert json.loads(result.stdout)["matched_meter_usd"] is None
            file.write_bytes(b"unexpected\n")
