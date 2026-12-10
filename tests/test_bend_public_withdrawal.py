"""Public resume with protected tickets and activations, never a live provider."""
import json
from types import SimpleNamespace

import pytest

from ontofactory import cli
from ontofactory.config import CONFIG_FILE, ConfigError
from ontofactory.lifecycle import bend_deploy, bend_release, bend_state, runner as lifecycle
from ontofactory.lifecycle.checkout_lease import checkout_lease
from test_bend_activation_recovery import destination_paths, retained, write_config
from test_bend_delivery_enrollment import paths, public_delivery
from test_bend_report import inputs, wire
from test_pdd_bend import git


def journal(repo):
    with bend_state.evidence_reader(repo, "SALE") as reader:
        return reader.delivery_checkpoint()


def test_reused_runner_cannot_withdraw_after_factory_moves(public_delivery, monkeypatch):
    repo, config, registry, _, _, events = public_delivery
    runner = lifecycle.Runner(repo, config)
    before = journal(repo)
    registry.write_text("{}")
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "8"*40)
    with pytest.raises(ValueError) as refused:
        runner.run("SALE")
    assert not events and journal(repo) == before
    assert "checkout moved" in str(refused.value)


def test_restored_toml_retries_exact_withdrawal_before_stale_runner_refusal(public_delivery, monkeypatch):
    repo, config, registry, gh, ticket, events = public_delivery
    runner = lifecycle.Runner(repo, config)
    registry.write_text("{}")
    withdrawal = (ticket["head"], ticket["run"], ticket["app"], None)

    def offline(*args):
        assert args == withdrawal
        raise TimeoutError("provider offline")

    with monkeypatch.context() as m:
        m.setattr(gh, "finish_bend_check", offline)
        with pytest.raises(TimeoutError, match="provider offline"):
            runner.run("SALE")
    pending = journal(repo)
    assert pending["revoking"] == ticket
    with (repo / CONFIG_FILE).open("a") as f:
        f.write('[pdd]\nbend_items = ["SALE"]\n')
    with monkeypatch.context() as m:
        m.setattr(lifecycle, "_default_commit", lambda: "8"*40)
        with pytest.raises(ValueError, match="checkout moved"):
            runner.run("SALE")
        assert not events and journal(repo) == pending
    for _ in range(2):
        with pytest.raises(ValueError, match="configuration changed"):
            runner.run("SALE")
    assert events == [withdrawal] and journal(repo)["revoking"] is None


@pytest.mark.parametrize("entry", ["stale-runner", "run", "plan"])
def test_live_multi_item_withdraws_before_stale_config_or_disabled_cell(public_delivery, capsys, entry):
    repo, config, _, _, ticket, events = public_delivery
    runner = lifecycle.Runner(repo, config)
    path = repo / CONFIG_FILE
    path.write_text(path.read_text().replace("cell = true", "cell = false") + '[pdd]\nbend_items = ["SALE", "LIMIT"]\n')
    record = runner.record_path.read_bytes()
    if entry == "stale-runner":
        with pytest.raises(ValueError):
            runner.run("SALE")
    else:
        assert cli.main([entry, "SALE", "--repo", str(repo)]) == 2
        assert "exactly one enrolled Bend item" in capsys.readouterr().err
    assert events == [(ticket["head"], ticket["run"], ticket["app"], None)]
    assert not any(journal(repo).get(k) for k in ("revoking", "attempt", "check", "ci"))
    assert runner.record_path.read_bytes() == record


def test_valid_ticket_with_disabled_cell_never_constructs_withdrawal_provider(public_delivery, monkeypatch, capsys):
    repo, _, _, _, _, events = public_delivery
    path = repo / CONFIG_FILE
    path.write_text(path.read_text().replace("cell = true", "cell = false"))
    before = journal(repo)
    monkeypatch.setattr(cli, "_runner", lambda *a: pytest.fail("unnecessary provider construction"))
    assert cli.main(["plan", "SALE", "--repo", str(repo)]) == 2
    assert "cell = true" in capsys.readouterr().err
    assert journal(repo) == before and not events


@pytest.mark.parametrize("live_multi", [True, False], ids=["live-disqualification", "cached-only"])
def test_only_live_multi_item_inventory_aborts_pending_activation(retained, monkeypatch, live_multi):
    runner, _, dest, good, before = retained
    runner.config.pdd.bend_items = ["SALE"] if live_multi else ["SALE", "LIMIT"]
    live = ["SALE", "LIMIT"] if live_multi else ["SALE"]
    write_config(runner.repo, f"[pdd]\nbend_items = {json.dumps(live)}\n")
    monkeypatch.setattr(runner, "_bound_release_policy", lambda: pytest.fail("contacted provider for local abort"))
    with pytest.raises(ValueError):
        runner.run("SALE")
    rid = before["activation"]["id"]
    assert bend_deploy.release_status(dest, rid) == ("aborted" if live_multi else "pending")
    assert bend_deploy.active_release(dest) == (good if live_multi else rid)
    assert journal(runner.repo) == before


@pytest.mark.parametrize("invalid", ["malformed", "unreadable", "factory-moved"])
def test_audit_requires_trusted_factory_and_readable_candidate_before_new_withdrawal(public_delivery, inputs, invalid, monkeypatch):
    repo, config, _, _, _, events = public_delivery
    # This case reaches the profile preflight. Supply the v1 evidence behind the fixture's issued check.
    _, gate, kernel = inputs
    with bend_state.item_lease(repo, "SALE") as lease:
        saved = lease.delivery_checkpoint()
        assert lease._store("kernel", wire(kernel)) == gate["kernel_sha256"]
        saved["context"]["gate"] = lease._store("application", wire(gate))
        lease.save_delivery(saved)
    path = repo / CONFIG_FILE
    git(repo, "add", CONFIG_FILE.as_posix())
    git(repo, "commit", "-qm", "Valid authoring configuration")
    git(repo, "checkout", "-qb", "factory/SALE")
    if invalid == "malformed":
        path.write_text("[pdd\n")
    elif invalid == "unreadable":
        path.unlink()
        path.mkdir()
        (path / "not-a-file").touch()
    else:
        with path.open("a") as f:
            f.write('[pdd]\nbend_items = ["SALE", "LIMIT"]\n')
    git(repo, "add", "-A", "--", CONFIG_FILE.as_posix())
    git(repo, "commit", "-qm", "Invalid candidate configuration")
    git(repo, "checkout", "-q", "main")
    before = journal(repo)
    runner = lifecycle.Runner(repo, config, engine=SimpleNamespace(cell=True))
    if invalid == "factory-moved":
        checkout = runner._checkout

        def move_factory_after_checkout(item):
            branch = checkout(item)
            monkeypatch.setattr(lifecycle, "_default_commit", lambda: "8"*40)
            return branch

        monkeypatch.setattr(runner, "_checkout", move_factory_after_checkout)
    with pytest.raises({"malformed": ConfigError, "unreadable": OSError, "factory-moved": ValueError}[invalid]) as error:
        runner.run("SALE")
    assert git(repo, "branch", "--show-current").strip() == b"factory/SALE"
    assert not events and journal(repo) == before
    if invalid == "factory-moved":
        assert "checkout moved" in str(error.value)


def test_audit_can_retry_preexisting_exact_ticket_but_still_refuses_bad_toml(public_delivery, monkeypatch):
    repo, config, _, _, ticket, events = public_delivery
    runner = lifecycle.Runner(repo, config)
    with checkout_lease(repo), bend_state.item_lease(repo, "SALE") as lease:
        runner._bend_lease, runner._bend_transport_policy = lease, runner._bound_release_policy()
        pending = {**lease.delivery_checkpoint(), "check": None, "ci": None, "attempt": None, "revoking": ticket}
        lease.save_delivery(pending)
        write_config(repo, "[pdd\n")
        with monkeypatch.context() as m:
            m.setattr(lifecycle, "_default_commit", lambda: "8"*40)
            with pytest.raises(ValueError, match="checkout moved"):
                bend_release.check_delivery_enrollment(runner, "SALE", lease.delivery_checkpoint())
            assert not events and lease.delivery_checkpoint() == pending
        with pytest.raises(ConfigError):
            bend_release.check_delivery_enrollment(runner, "SALE", lease.delivery_checkpoint())
        assert events == [(ticket["head"], ticket["run"], ticket["app"], None)]
        assert lease.delivery_checkpoint() == {**pending, "revoking": None, "review": None}
