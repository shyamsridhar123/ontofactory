"""Cold-site stage transitions with a real journal, scripted Bench, GitHub and CI data."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ontofactory.adapters.frappe import frappe_checkpoint as checkpoint, frappe_delivery, frappe_recovery
from ontofactory.lifecycle import bend_release as release
from ontofactory.lifecycle.model import Item
from ontofactory.lifecycle.runner import Runner
from test_frappe_checkpoint import cold, rehearsal, upgrade


@pytest.fixture
def delivery(cold):
    daemon, args, inputs = cold
    dest, profile, head, pins, binary = args
    with checkpoint.journal(*args, create=True) as store:
        result = frappe_recovery.rehearse(*inputs, python_upgrade=True, store=store, baseline_only=True)
        baseline = result["site_baseline_sha256"]
        assert baseline == store.active()[0]
    git = checkpoint.GitInputs(None, None, None)
    tree = git.tree(head)
    files = {name: git.blob(tree, name) for name in tree}
    index = {name: ["100644", release._sha(data)] for name, data in files.items()}
    assert release._sha(release._wire(index)) == profile.head_runtime_sha256
    blobs = {release._sha(data): data for data in [*files.values(), inputs[-1].binary]}
    d = release.Delivery.__new__(release.Delivery)
    d.repo, d.head, d.branch = profile.checkout, head, "factory/" + profile.item
    d.i = SimpleNamespace(id=profile.item, metrics={}, pr_url="fixture")
    d.p = SimpleNamespace(site_baseline_sha256=baseline, private_pilot_repository_id=12,
                          base_branch="pilot", destination=dest, reviewers={14}, app_id=23)
    d.gate = dict(version=2, application_backend="frappe-bench-v1", approval_sha256=pins[0],
                  spec_sha256=pins[1], binary_sha256=binary, application_profile_sha256=profile.sha256)
    d.context = dict(head=head, policy="1"*64, item=d.i.id)
    d.pin = "2"*64
    d.profile = Mock(return_value=profile)
    d.journal = dict(context=d.context, pr=11, check=17, ci="7"*64)
    d.lease = Mock(_repo=d.repo)
    d.lease.release_blob.side_effect = lambda kind, pin: blobs[pin]
    d.lease.delivery_checkpoint.side_effect = lambda: d.journal.copy()
    d.r, d.gh = Mock(), Mock()
    d.gh.bend_private_pilot.return_value = True
    d.gh.release_review.return_value = dict(id=13, user_id=14, commit=head, login="fixture")
    settings = d.repo / '.ontofactory'
    settings.mkdir()
    (settings / 'config.toml').write_text(f'[pdd]\nbend_items=["{profile.item}"]\n')
    d.r.config = release.load_config(d.repo)
    d.view = Mock(return_value=dict(merged=False, number=11))
    d.checked = Mock(return_value=dict(gate=d.gate, frappe_runtime=index))
    d.verify_merged = Mock()
    d.recheck_authority = Mock()
    d.gh.merge_bend_pr.side_effect = lambda *_: d.view.return_value.update(merged=True, merge_sha="8"*40)
    return d, args, daemon, blobs


def advance(d):
    assert d.approve()[0] == "passed"
    assert d.merge()[0] == "passed"
    assert d.deploy()[0] == "passed"
    return d.journal["release"]


def test_site_waits_for_review_then_deploys_and_confirms_only_the_restored_generation(delivery):
    d, args, daemon, _ = delivery
    review = d.gh.release_review.return_value
    d.gh.release_review.return_value = None
    assert d.approve()[0] == "waiting"
    assert d.merge()[0] == "waiting"
    d.gh.merge_bend_pr.assert_not_called()
    d.gh.release_review.return_value = review
    rid = advance(d)
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == d.p.site_baseline_sha256
        assert store.delivery()[2] == "pending"
        candidate = store.generation(rid)[0]
    assert candidate != d.p.site_baseline_sha256
    d.journal.pop("release")  # lost activation acknowledgement
    count = len(daemon.created)
    assert d.deploy()[0] == "passed" and len(daemon.created) == count
    assert d.smoke()[0] == "passed"
    assert d.i.metrics["bend_delivery"]["site_checkpoint"] == candidate
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == candidate and store.delivery()[2] == "passed"
    d.journal.pop("smoked")  # lost smoke acknowledgement
    release.abort_pending(d.lease)
    count = len(daemon.created)
    assert d.smoke()[0] == "passed" and len(daemon.created) == count
    witnesses = d.journal["site_witnesses"]
    assert frappe_delivery.release_status(d.repo, args[0], rid, candidate, witnesses) == "passed"
    for expected, observed in [(candidate, []), (d.p.site_baseline_sha256, witnesses)]:
        with pytest.raises(ValueError, match="differs"):
            frappe_delivery.release_status(d.repo, args[0], rid, expected, observed)
    assert d.gh.merge_bend_pr.call_count == 1
    assert not daemon.labels


@pytest.mark.parametrize("damage", ["missing-policy", "wrong-site", "wrong-package", "not-private", "reference"])
def test_site_rejects_mismatched_authority_before_merge(delivery, damage):
    d, _, _, _ = delivery
    if damage == "missing-policy":
        d.p.site_baseline_sha256 = None
    if damage == "wrong-site":
        d.p.site_baseline_sha256 = "7"*64
    if damage == "wrong-package":
        d.checked.return_value["frappe_runtime"].clear()
    if damage == "not-private":
        d.p.private_pilot_repository_id = None
    if damage == "reference":
        d.gate = dict(version=1)
    with pytest.raises(ValueError):
        d.merge()
    d.gh.merge_bend_pr.assert_not_called()
    assert not d.journal.get("intent")


def test_aborted_activation_leaves_previous_generation_and_never_replays(delivery):
    d, args, daemon, _ = delivery
    rid = advance(d)
    count = len(daemon.created)
    release.abort_pending(d.lease)
    release.abort_pending(d.lease)
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == d.p.site_baseline_sha256
    assert frappe_delivery.release_status(d.repo, args[0], rid, None, None) == "aborted"
    with pytest.raises(ValueError, match="consumed"):
        d.deploy()
    assert len(daemon.created) == count


@pytest.mark.parametrize("bad", ["app", "binary"])
def test_corrupt_ci_bytes_cannot_be_replaced_by_the_local_git_checkout(delivery, bad):
    d, args, daemon, blobs = delivery
    assert d.approve()[0] == d.merge()[0] == "passed"
    pin = args[-1] if bad == "binary" else d.checked.return_value["frappe_runtime"]["orders/adapter.py"][1]
    blobs[pin] = b"changed"
    count = len(daemon.created)
    with pytest.raises(ValueError):
        d.deploy()
    with checkpoint.journal(*args, create=False) as store:
        assert not store.delivery() and store.active()[0] == d.p.site_baseline_sha256
    assert len(daemon.created) == count


def test_bad_deployed_smoke_reboots_the_actual_original_package(delivery, monkeypatch):
    d, args, daemon, _ = delivery
    rid = advance(d)
    smoke = checkpoint._probe
    observed = []

    def fail_native(client, cid, *args):
        native = any("target=/opt/orders/discount," in value for value in daemon.created[cid])
        observed.append(native)
        if native:
            raise RuntimeError("synthetic failed smoke")
        return smoke(client, cid, *args)

    monkeypatch.setattr(checkpoint, "_probe", fail_native)
    with pytest.raises(RuntimeError, match="verified Python baseline restored"):
        d.smoke()
    assert observed == [True, False]
    assert not d.journal.get("smoked") and not daemon.labels
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == d.p.site_baseline_sha256
        assert store.delivery()[2] == "failed"
        assert d.journal["rollback_witnesses"] == store.active()[1]["witnesses"]
    assert d.journal["site_rollback"] == d.p.site_baseline_sha256
    assert frappe_delivery.release_status(d.repo, args[0], rid, None, None) == "failed"


def test_authorization_withdrawn_during_smoke_never_promotes(delivery):
    d, args, _, _ = delivery
    advance(d)
    d.recheck_authority.side_effect = ValueError("authorization withdrawn")
    with pytest.raises(ValueError, match="withdrawn"):
        d.smoke()
    release.abort_pending(d.lease)
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == d.p.site_baseline_sha256 and store.delivery()[2] == "aborted"


def test_unapproved_or_withdrawn_site_cannot_reach_merge(delivery, monkeypatch):
    d, _, _, _ = delivery
    del d.recheck_authority
    monkeypatch.setattr("ontofactory.config.bend_release_policy", lambda repo: None)
    with pytest.raises(ValueError, match="site authorization"):
        d.merge()
    d.gh.merge_bend_pr.assert_not_called()
    assert not d.journal.get("intent")


def test_smoke_refuses_a_changed_candidate_pin_without_booting(delivery):
    d, args, daemon, _ = delivery
    advance(d)
    d.journal["site_candidate"] = "4"*64
    count = len(daemon.created)
    with pytest.raises(ValueError, match="identity"):
        d.smoke()
    assert len(daemon.created) == count
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == d.p.site_baseline_sha256


def test_site_requires_the_deployed_hook_to_refuse_a_wrong_binary_pin(delivery):
    d, args, daemon, _ = delivery
    advance(d)
    daemon.fault = "bad-smoke"
    with pytest.raises(RuntimeError, match="verified Python baseline restored") as failure:
        d.smoke()
    assert "wrong-pin" in str(failure.value.__cause__)
    assert not d.journal.get("smoked") and not daemon.labels
    with checkpoint.journal(*args, create=False) as store:
        assert store.active()[0] == d.p.site_baseline_sha256 and store.delivery()[2] == "failed"


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_runner_retains_both_failed_steps_without_private_probe_text(delivery, monkeypatch, rollback_fails):
    d, args, daemon, _ = delivery
    advance(d)
    real_probe = checkpoint._probe

    def probe(client, cid, tag, pin, action):
        if action == "wrong-pin" or rollback_fails and action == "smoke" and not any(
                "target=/opt/orders/discount," in value for value in daemon.created[cid]):
            raise RuntimeError("private diagnostic")
        return real_probe(client, cid, tag, pin, action)

    monkeypatch.setattr(checkpoint, "_probe", probe)
    monkeypatch.setattr(release.gates, "refresh_stage", lambda *a, **kw: None)
    monkeypatch.setattr(release, "assert_current_issue", lambda *a: None)
    monkeypatch.setattr("ontofactory.config.bend_release_policy", lambda repo: d.p)
    monkeypatch.setattr(release, "Delivery", lambda *a: d)
    d.i = Item(d.i.id)
    runner = Mock(repo=d.repo, _bend_lease=d.lease, _git_seen=None, _stop=None)
    assert not Runner._run_stage(runner, d.i, "smoke")
    stage = d.i.stage("smoke")
    assert stage.status == "failed" and "wrong-pin" in stage.evidence
    assert "private diagnostic" not in stage.evidence
    if rollback_fails:
        assert "recovery unverified" in stage.evidence and "submission" in stage.evidence
        assert not d.journal.get("site_rollback")
    else:
        assert "verified Python baseline restored" in stage.evidence
        assert d.journal["site_rollback"] == d.p.site_baseline_sha256
