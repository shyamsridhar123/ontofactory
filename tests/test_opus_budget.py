"""Real gateway and SQLite ledger, synthetic messages on loopback only."""
import json
import threading

import pytest
from test_cell_gateway import COUNTS, DEPLOYMENT, METERED, PRICES, call, cell, logged, messages
from test_engine_cell import cell as engine_cell, checkout

from ontofactory.engine import claude
from ontofactory.engine.cell import gateway


@pytest.fixture
def campaign(cell, tmp_path):
    _, upstream, _, token = cell
    log = tmp_path / "gateway.jsonl"
    key = "a" * 64
    ledger = gateway.OpusBudget(log.parent, key)
    ledger.create(20)
    gw = gateway.Gateway(upstream.url, [DEPLOYMENT], token, log, PRICES, 20, campaign=key)
    server = gateway.serve(gw, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    upstream.body = json.dumps(dict(type="message", id="msg_fixture", usage=COUNTS)).encode()
    yield f"http://127.0.0.1:{server.server_port}{gateway.PATH}", upstream, gw, ledger
    server.shutdown()
    server.server_close()


def test_operator_budget_is_checkout_specific_and_replaces_the_extra_ten(engine_cell, tmp_path, monkeypatch):
    repo = checkout(tmp_path)
    monkeypatch.setattr(claude, "CELL_HOME", tmp_path / "operator")
    monkeypatch.setattr(claude, "CELL_LOG", tmp_path / "operator/log")
    key = claude.provision_opus_budget(repo, 20)
    with pytest.raises(FileExistsError):
        claude.provision_opus_budget(repo, 20)
    engine_cell.up_error = "test stop before credentials"
    engine = claude.ClaudeEngine(model=DEPLOYMENT, cell=True, day_cap_usd=20, usd_per_mtok=PRICES)
    engine.run("test", repo, [])
    assert engine_cell.gateway == (20, PRICES, key)
    engine.run("test", tmp_path, [])
    assert engine_cell.gateway == (30, PRICES)
    for field, value in [("cell", False), ("model", "different"), ("usd_per_mtok", (1, 1, 1, 1))]:
        with monkeypatch.context() as patch:
            patch.setattr(engine, field, value)
            assert "campaign" in engine.run("test", repo, []).error
    gateway.OpusBudget(claude.CELL_LOG, key).path.unlink()
    assert "campaign" in engine.run("test", repo, []).error
    assert "token" not in engine_cell.steps


def test_json_and_stream_settle_across_restart_and_midnight(campaign, monkeypatch):
    url, upstream, gw, ledger = campaign
    request = dict(messages(), max_tokens=1000, stream=False)
    assert call(url, request)[0] == 200
    assert ledger.balance() == (20_000_000, 42_500, 0)
    monkeypatch.setattr(gateway, "_today", lambda: "2099-01-01")
    upstream.body = None
    upstream.chunks = [METERED[0].replace(b'"message":{', b'"message":{"id":"msg_other",'), *METERED[1:]]
    assert call(url, dict(request, stream=True))[0] == 200
    reopened = gateway.OpusBudget(gw.log_file.parent, "a" * 64)
    assert reopened.balance() == (20_000_000, 85_000, 0)
    assert all(line["cost_usd"] == 0.0425 for line in logged(gw))


def test_cannot_overcommit_even_with_concurrent_or_restarted_gateways(campaign):
    url, upstream, gw, ledger = campaign
    ledger.reserve(10_000_000)
    other = gateway.OpusBudget(gw.log_file.parent, "a" * 64)
    with pytest.raises(gateway.Refused):
        other.reserve(1)
    assert call(url, messages())[0] == 402 and not upstream.requests
    ledger.settle(10_000_000, 10_000_000)
    other.reserve(10_000_000)
    other.settle(10_000_000, 10_000_000)
    assert ledger.balance() == (20_000_000, 20_000_000, 0)
    assert call(url, messages())[0] == 402 and not upstream.requests


@pytest.mark.parametrize("short", [0, 1])
def test_full_reservation_must_fit_to_the_last_microdollar(campaign, short):
    url, upstream, _, ledger = campaign
    previous = 20_000_000 - 6_578_600 + short
    ledger.reserve(previous)
    ledger.settle(previous, previous)
    upstream.body = json.dumps(dict(type="message", id="msg_round", usage=dict(COUNTS, input_tokens=1000,
                               cache_creation_input_tokens=1, cache_read_input_tokens=0, output_tokens=2))).encode()
    status = call(url, dict(messages(), stream=False, max_tokens=1000))[0]
    assert status == (402 if short else 200)
    assert len(upstream.requests) == 1 - short
    assert ledger.balance()[1:] == (previous + (0 if short else 5057), 0)


def test_campaign_cannot_reprice_retarget_or_create_a_new_balance_at_startup(campaign):
    _, upstream, gw, ledger = campaign
    for model, rates, limit in [("wrong", PRICES, 20), (DEPLOYMENT, (), 20), (DEPLOYMENT, PRICES, 30)]:
        with pytest.raises(ValueError):
            gateway.Gateway(upstream.url, [model], gw.token_file, gw.log_file, rates, limit, campaign=ledger.key)
    with pytest.raises(gateway.Refused):
        gateway.Gateway(upstream.url, [DEPLOYMENT], gw.token_file, gw.log_file, PRICES, 20, campaign="b"*64)
    assert not gateway.OpusBudget(gw.log_file.parent, "b"*64).path.exists()


def test_too_many_reported_output_tokens_freeze_the_campaign(campaign):
    url, upstream, gw, ledger = campaign
    assert call(url, dict(messages(), stream=False))[0] == 200
    assert ledger.balance()[2] and logged(gw)[0]["error"] == "campaign charge unconfirmed"
    assert call(url, messages())[0] == 402 and len(upstream.requests) == 1


def test_pinned_cli_context_edit_is_not_a_paid_compaction(campaign):
    url, upstream, gw, ledger = campaign
    edit = {"type": "clear_thinking_20251015", "keep": "all"}
    request = dict(messages(), max_tokens=64_000, context_management={"edits": [edit]})
    upstream.body = None
    upstream.chunks = [METERED[0].replace(b'"message":{', b'"message":{"id":"msg_cli",'), *METERED[1:]]
    assert call(url, request)[0] == 200
    assert ledger.balance() == (20_000_000, 42_500, 0)
    edit["type"] = "compact_20260112"
    assert call(url, request)[0] == 400 and len(upstream.requests) == 1


@pytest.mark.parametrize("change", [
    {"max_tokens": True}, {"max_tokens": 0}, {"max_tokens": 200_000},
    {"speed": "fast"}, {"inference_geo": "us"}, {"tools": [{"type": "web_search_20250305"}]},
    {"cache_control": {"type": "ephemeral", "ttl": "1h"}},
])
def test_unpriced_or_unbounded_requests_do_not_leave_the_gateway(campaign, change):
    url, upstream, _, ledger = campaign
    assert call(url, {**messages(), **change})[0] == 400
    assert not upstream.requests and ledger.balance()[1:] == (0, 0)


@pytest.mark.parametrize("problem", ["cut", "partial", "missing", "duplicate", "no-final-output"])
def test_uncertain_usage_keeps_reservation_and_stops_retries(campaign, problem):
    url, upstream, _, ledger = campaign
    upstream.body = None
    upstream.chunks = [METERED[0].replace(b'"message":{', b'"message":{"id":"msg_x",'), *METERED[1:]]
    if problem == "cut":
        upstream.cut = True
    if problem == "partial":
        upstream.chunks.pop()
    if problem == "missing":
        upstream.chunks[0] = upstream.chunks[0].replace(b'"input_tokens"', b'"other"')
    if problem == "duplicate":
        upstream.chunks[0] = upstream.chunks[0].replace(b'"id":', b'"id":"another","id":')
    if problem == "no-final-output":
        upstream.chunks.pop(-2)
    call(url, dict(messages(), max_tokens=1000))
    assert ledger.balance() == (20_000_000, 0, 6_578_600)
    assert call(url, messages())[0] == 402 and len(upstream.requests) == 1
