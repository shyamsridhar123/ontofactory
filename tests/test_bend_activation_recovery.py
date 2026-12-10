"""Resume after a protected activation using a temporary destination and no provider."""
import json
from types import SimpleNamespace

import pytest

from ontofactory import cli
from ontofactory.config import CONFIG_FILE, ConfigError, load_config
from ontofactory.lifecycle import bend_deploy, bend_state, runner as lifecycle
from ontofactory.lifecycle.checkout_lease import CheckoutBusy, checkout_lease
from ontofactory.lifecycle.model import STAGES, Item, Stage, save_items
from ontofactory.pdd import bend_manifest
from test_bend_delivery_enrollment import paths, public_delivery
from test_bend_deploy import history, paths as destination_paths, request as release_request


@pytest.fixture
def retained(destination_paths, monkeypatch, request):
    dest, repo = destination_paths
    home = repo.parent / "operator"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    registry = home / "enrollments.json"
    registry.write_text(json.dumps({str(repo): ["SALE"]}))
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", registry)
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "f"*40)
    runner = lifecycle.Runner(repo, engine=object(), github=object())
    assert bend_manifest.requires_bend(repo, runner.config.pdd, "SALE")

    monkeypatch.setattr(bend_deploy, "run_discount_smoke", lambda *args: None)
    good = bend_deploy.deploy(dest, **release_request(1, item="BASELINE"))
    bend_deploy.smoke(dest, good, repo=repo)
    args = release_request(2)
    rid = bend_deploy.release_id_for(**args)
    head, ci = args["receipt_head"], args["ci_sha256"]
    journal = dict(context=dict(version=1, item="SALE", repository=args["repository"], head=head,
                                base="a"*40, policy="b"*64, gate=args["gate_sha256"], factory=runner.commit),
                   pr=42, ci=ci, check=421, attempt=dict(repository=args["repository"], head=head, run=421, app=57),
                   review=dict(id=812, user_id=7, login="reviewer", commit=head),
                   intent=dict(ci=ci, check=421, review=812), merged=args["merge_sha"],
                   activation=dict(id=rid, destination=str(dest)))
    deploy_recorded = getattr(request, "param", True)
    with bend_state.item_lease(repo, "SALE") as lease:
        lease.save_delivery(journal)
        assert bend_deploy.deploy(dest, **args) == rid
        if deploy_recorded:
            journal["release"] = rid
            lease.save_delivery(journal)
    next_stage = "smoke" if deploy_recorded else "deploy"
    stages = [Stage(s, "passed") for s in STAGES[:STAGES.index(next_stage)]]
    save_items(runner.record_path, [Item(id="SALE", stages=stages)])
    return runner, registry, dest, good, journal


def require_abort_leases(repo, monkeypatch):
    abort = bend_deploy.abort_if_pending

    def abort_under_leases(*args, **kwargs):
        with pytest.raises(CheckoutBusy), checkout_lease(repo):
            pytest.fail("checkout lease released before abort")
        with pytest.raises(TimeoutError, match="item lease"), bend_state.item_lease(repo, "SALE"):
            pytest.fail("item lease released before abort")
        return abort(*args, **kwargs)

    monkeypatch.setattr(bend_deploy, "abort_if_pending", abort_under_leases)


@pytest.mark.parametrize("retained,registry_text,reason", [
    (True, "{}", "unfinished protected delivery"), (False, "[]", "invalid Bend operator registry"),
], indirect=["retained"], ids=["unenrolled-after-deploy", "invalid-registry-after-pointer-switch"])
def test_unenrollment_aborts_pending_before_refusal(retained, monkeypatch, registry_text, reason):
    runner, registry, dest, good, journal = retained
    rid = journal["activation"]["id"]
    saved = runner.record_path.read_bytes()
    registry.write_text(registry_text)
    require_abort_leases(runner.repo, monkeypatch)
    with pytest.raises(ValueError) as refused:
        runner.run("SALE")
    assert bend_deploy.release_status(dest, rid) == "aborted"
    assert bend_deploy.active_release(dest) == good
    assert reason in str(refused.value)
    with pytest.raises(ValueError, match=reason):
        runner.run("SALE")
    with bend_state.evidence_reader(runner.repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == journal
    assert runner.record_path.read_bytes() == saved


@pytest.mark.parametrize("enrolled_id", ["SALE", "sale"], ids=["original-spelling", "new-spelling"])
def test_case_alias_cannot_abort_another_items_activation(retained, enrolled_id):
    runner, registry, dest, _, journal = retained
    registry.write_text(json.dumps({str(runner.repo): [enrolled_id]}))
    runner.config.engine.cell = True
    runner.engine = SimpleNamespace(cell=True)
    before = history(dest)
    with pytest.raises(ValueError) as refused:
        runner.run("sale")
    assert history(dest) == before
    assert bend_deploy.active_release(dest) == journal["activation"]["id"]
    assert "mismatched enrollment" in str(refused.value)
    with bend_state.evidence_reader(runner.repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == journal


def test_matching_enrollment_leaves_pending_activation_for_smoke(retained):
    runner, _, dest, _, journal = retained
    assert cli._authoring_enrollment(runner.repo, runner.config, "SALE")
    assert bend_deploy.release_status(dest, journal["activation"]["id"]) == "pending"


@pytest.mark.parametrize("checkpoint", ["pr-only", "issued-check", "revoking"])
def test_reenrolled_alias_cannot_reach_preflight_with_an_unfinished_journal(public_delivery, monkeypatch, checkpoint):
    repo, config, registry, _, ticket, events = public_delivery
    with bend_state.item_lease(repo, "SALE") as lease:
        journal = lease.delivery_checkpoint()
        if checkpoint == "pr-only":
            journal = {key: journal[key] for key in ("context", "pr")}
        elif checkpoint == "revoking":
            journal.update(ci=None, check=None, attempt=None, revoking=ticket)
        lease.save_delivery(journal)
    # Routing SALE itself would consume an outstanding withdrawal before the alias is tested.
    assert bend_manifest.requires_bend(repo, config.pdd, "SALE")
    registry.write_text(json.dumps({str(repo): ["sale"]}))
    runner = lifecycle.Runner(repo, config, engine=SimpleNamespace(cell=True))
    monkeypatch.setattr(runner, "_bound_release_policy", lambda: pytest.fail("alias reached delivery preflight"))
    with pytest.raises(ValueError, match="mismatched enrollment"):
        runner.run("sale")
    with bend_state.evidence_reader(repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == journal
    assert not events


@pytest.mark.parametrize("superseded", [False, True], ids=["already-confirmed", "another-item-pending"])
def test_stale_activation_cannot_change_confirmed_or_newer_release(retained, superseded):
    runner, registry, dest, _, journal = retained
    current = journal["activation"]["id"]
    bend_deploy.smoke(dest, current, repo=runner.repo)
    if superseded:
        current = bend_deploy.deploy(dest, **release_request(3, item="OTHER"))
    before = history(dest)
    registry.write_text("{}")
    with pytest.raises(ValueError, match="unfinished protected delivery"):
        runner.run("SALE")
    assert history(dest) == before
    assert bend_deploy.active_release(dest) == current
    with bend_state.evidence_reader(runner.repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == journal


def write_config(repo, text):
    path = repo / CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("live_items", [["SALE"], []], ids=["cached-absence", "cached-presence"])
def test_stale_runner_cannot_decide_activation_from_cached_enrollment(retained, live_items, monkeypatch):
    runner, registry, dest, good, journal = retained
    registry.write_text("{}")
    runner.config.pdd.bend_items = [] if live_items else ["SALE"]
    runner.config.engine.cell = True
    runner.engine = SimpleNamespace(cell=True)
    write_config(runner.repo, f"[pdd]\nbend_items = {json.dumps(live_items)}\n")
    monkeypatch.setattr(runner, "_run_item", lambda *a: pytest.fail("ran stages with stale enrollment"))
    monkeypatch.setattr(runner, "_bound_release_policy", lambda: pytest.fail("used stale config for delivery"))
    with pytest.raises(ValueError):
        runner.run("SALE")
    rid = journal["activation"]["id"]
    assert bend_deploy.release_status(dest, rid) == ("pending" if live_items else "aborted")
    assert bend_deploy.active_release(dest) == (rid if live_items else good)
    with bend_state.evidence_reader(runner.repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == journal


@pytest.mark.parametrize("live", [True, False], ids=["live-only", "injected-only"])
def test_either_bend_inventory_blocks_an_unrelated_legacy_run(tmp_path, monkeypatch, live):
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "f"*40)
    runner = lifecycle.Runner(tmp_path, engine=object(), github=object())
    if live:
        write_config(tmp_path, '[pdd]\nbend_items = ["SALE"]\n')
    else:
        runner.config.pdd.bend_items = ["SALE"]
    monkeypatch.setattr(runner, "_run_item", lambda *a: pytest.fail("ran legacy stages in a Bend checkout"))
    with pytest.raises(ValueError, match="isolated legacy"):
        runner.run("OTHER")


@pytest.mark.parametrize("command,text", [
    ("run", '[pdd]\nbend_items = ["SALE", "sale"]\n'), ("plan", "[pdd\n"),
], ids=["run-invalid-enrollment", "plan-malformed-toml"])
def test_public_cli_config_error_aborts_only_its_pending_activation(retained, monkeypatch, capsys, command, text):
    runner, _, dest, good, journal = retained
    repo, rid = runner.repo, journal["activation"]["id"]
    write_config(repo, text)
    with pytest.raises(ConfigError) as original:
        load_config(repo)
    require_abort_leases(repo, monkeypatch)
    monkeypatch.setattr(cli, "_runner", lambda *a: pytest.fail("constructed a runner with invalid config"))
    record = runner.record_path.read_bytes()

    def refused(*args):
        assert cli.main([*args, "--repo", str(repo)]) == 2
        assert capsys.readouterr().err.strip() == f"ontofactory {args[0]}: {original.value}"

    refused(command, "sale")
    refused("run", "--incident", "SALE")
    assert bend_deploy.active_release(dest) == rid
    with bend_state.item_lease(repo, "SALE"):
        refused(command, "SALE")
        assert bend_deploy.active_release(dest) == rid
    refused(command, "SALE")
    assert bend_deploy.release_status(dest, rid) == "aborted"
    assert bend_deploy.active_release(dest) == good
    with bend_state.evidence_reader(repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == journal
    assert runner.record_path.read_bytes() == record


def test_cli_config_error_cannot_revoke_a_ticket_or_provision_another_checkout(public_delivery, monkeypatch, capsys):
    repo, _, _, _, _, events = public_delivery
    with bend_state.evidence_reader(repo, "SALE") as reader:
        before = reader.delivery_checkpoint()
    store = repo.parent / "operator/.ontofactory/bend-state"
    files = set(store.iterdir())
    monkeypatch.setattr(cli, "_runner", lambda *a: pytest.fail("attempted remote recovery"))
    for root in (repo, repo.with_name("another-checkout")):
        write_config(root, "[pdd\n")
        assert cli.main(["run", "SALE", "--repo", str(root)]) == 2
        assert str(root / CONFIG_FILE) in capsys.readouterr().err
    assert not events and set(store.iterdir()) == files
    with bend_state.evidence_reader(repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == before
