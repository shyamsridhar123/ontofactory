"""Delivery enrollment interlocks with real local receipts/ledger and no provider or compiler."""
import json
import shutil
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ontofactory.lifecycle import bend_release, bend_state
from ontofactory.pdd import bend_manifest
from test_bend_receipt_authority import checked, publish
from test_bend_state import paths, verdict


@pytest.fixture
def delivery(checked, monkeypatch):
    repo, config, _, gate, _, _ = checked
    _, head = publish(checked)
    config.project.github = "test/store"
    config.project.github_app = True
    registry = repo.parent / "enrollments.json"
    registry.write_text(json.dumps({str(repo.resolve()): ["SALE"]}))
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", registry)
    events = []
    token = lambda: pytest.fail("requested live credentials")
    token.app_id, token.repo = 57, config.project.github
    gh = SimpleNamespace(
        repo=config.project.github, token=token,
        branch_head=lambda _: gate["base"],
        release_pr=lambda n: dict(number=n, state="open", merged=False, head_repo="test/store",
            base_repo="test/store", head_ref="factory/SALE", base_ref="main", head_sha=head, base_sha=gate["base"]),
        bend_branch_protected=lambda *a: True,
        start_bend_check=lambda *a: 421,
        finish_bend_check=lambda *a: events.append(("finish", a)),
        bend_check_matches=lambda *a: True,
        release_review=lambda *a, **k: dict(id=812, user_id=7, commit=head, login="fixture"),
        merge_bend_pr=lambda *a: events.append(("merge", a)),
    )
    policy = SimpleNamespace(repository=gh.repo, base_branch="main", app_id=57,
                             sha256="f"*64, reviewers={7})
    with bend_state.item_lease(repo, "SALE") as lease:
        runner = SimpleNamespace(repo=repo, config=config, github=gh, _bend_lease=lease,
                                 _bend_transport_policy=policy, commit="9"*40, _log=lambda *a, **k: None)
        item = SimpleNamespace(id="SALE", metrics={}, pr_url="https://github.com/test/store/pull/42")
        d = bend_release.Delivery(runner, item, policy)
        d.journal = {"context": d.context, "pr": 42}
        d.save()

        @contextmanager
        def remote(*a, **k):
            yield repo

        monkeypatch.setattr(bend_release.bend_transport, "remote_checkout", remote)
        # The receipt fixture's base contains only a README; control-file checks have separate coverage.
        monkeypatch.setattr(bend_release, "guard_controls", lambda *a: None)
        yield d, registry, events


def enroll_limit(d, registry, *, missing=False):
    spec = d.repo / "specs/LIMIT"
    shutil.copytree(d.repo / "specs/SALE", spec)
    manifest = json.loads((spec / "bend.json").read_bytes())
    manifest.update(item="LIMIT", proof="proofs/LIMIT/PROOF.bend")
    (spec / "bend.json").write_text(json.dumps(manifest))
    assert manifest["subject"] == bend_manifest.load_manifest(d.repo, "specs", "SALE").subject
    registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
    if missing:
        (spec / "bend.json").unlink()


def issued_ci(d):
    """Reconstruct an already-issued single-item CI checkpoint, not a new verification."""
    check = verdict(d.repo, revision=d.head)
    check = replace(check, evidence=replace(check.evidence, identity=replace(
        check.evidence.identity, toolchain_sha256=d.gate["toolchain_sha256"])))
    kernel = check.evidence.to_bytes()
    gate = {**d.gate, "revision": d.head, "kernel_sha256": bend_release._sha(kernel)}
    ci = dict(context=d.context, pr=42, tree=bend_release.tree_id(d.repo, d.head), gate=gate,
              diagnostics=check.evidence.diagnostics_sha256, glue={})
    payload = bend_release._wire(ci)
    pin = bend_release._sha(payload)
    d.save(blobs=[("ci-gate", pin, payload), ("kernel", gate["kernel_sha256"], kernel),
                  ("diagnostics", ci["diagnostics"], check.diagnostics)],
           ci=pin, check=421, attempt=dict(repository="test/store", head=d.head, run=421, app=57))
    assert d.checked() == ci
    return ci


@pytest.mark.parametrize("missing", [False, True], ids=["shared-source", "removed-manifest"])
def test_release_ci_refuses_multiple_protected_items_before_single_item_check(delivery, monkeypatch, missing):
    d, registry, events = delivery
    enroll_limit(d, registry, missing=missing)

    def native(*a, **k):
        pytest.fail("CI reached the SALE-only kernel check despite the protected LIMIT obligation")

    monkeypatch.setattr(bend_release, "check_bend", native)
    with pytest.raises(ValueError, match="exactly one enrolled Bend item.*LIMIT, SALE"):
        d.ci()
    assert not d.lease.delivery_checkpoint().get("check")
    assert not any(kind == "finish" and args[-1] is not None for kind, args in events)


def test_pr_refuses_multiple_items_even_with_an_already_issued_local_gate(delivery, monkeypatch):
    d, registry, _ = delivery
    enroll_limit(d, registry)
    monkeypatch.setattr(bend_release.bend_transport, "push_head",
                        lambda *a: pytest.fail("published a multi-enrollment candidate"))
    with pytest.raises(ValueError, match="exactly one enrolled Bend item"):
        d.pr()


@pytest.mark.parametrize("source", ["operator", "candidate-config", "runner-config"])
@pytest.mark.parametrize("stage", ["checked", "approve", "merge"])
def test_post_ci_enrollment_change_cannot_reuse_a_single_item_check(delivery, source, stage):
    d, registry, events = delivery
    issued_ci(d)
    if source == "operator":
        registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
    elif source == "candidate-config":
        (d.repo / ".ontofactory/config.toml").write_text('[pdd]\nbend_items = ["SALE", "LIMIT"]\n')
    else:
        d.r.config.pdd.bend_items.append("LIMIT")
    with pytest.raises(ValueError, match="exactly one enrolled Bend item.*LIMIT, SALE"):
        getattr(d, stage)()
    assert not any(kind == "merge" for kind, _ in events)
    assert not d.lease.delivery_checkpoint().get("check")
    assert ("finish", (d.head, 421, 57, None)) in events


def test_ci_uses_candidate_config_without_rebinding_protected_registry_to_remote_clone(delivery, monkeypatch, tmp_path):
    d, _, _ = delivery
    clean = tmp_path / "remote"
    shutil.copytree(d.repo, clean)
    (clean / ".ontofactory/config.toml").write_text('[pdd]\nbend_items = ["SALE", "LIMIT"]\n')

    @contextmanager
    def remote(*a, **k):
        yield clean

    monkeypatch.setattr(bend_release.bend_transport, "remote_checkout", remote)
    monkeypatch.setattr(bend_release, "check_bend",
                        lambda *a, **k: pytest.fail("ignored the remote candidate's added enrollment"))
    with pytest.raises(ValueError, match="exactly one enrolled Bend item.*LIMIT, SALE"):
        d.ci()


def test_merge_rechecks_inventory_after_reading_the_human_review(delivery):
    d, registry, events = delivery
    issued_ci(d)
    original = d.gh.release_review

    def reviewed(*args, **kwargs):
        registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
        return original(*args, **kwargs)

    d.gh.release_review = reviewed
    with pytest.raises(ValueError, match="exactly one enrolled Bend item"):
        d.merge()
    assert not any(kind == "merge" for kind, _ in events)
    assert not d.lease.delivery_checkpoint().get("check")


def test_completed_delivery_resume_rechecks_current_inventory(delivery):
    d, registry, events = delivery
    issued_ci(d)
    d.i.metrics.update(bend_receipt_commit=d.head, bend_gate_sha256=d.pin)
    d.i.done = lambda stage: stage in {"verify", "pr", "ci"}
    d.i.stage = lambda stage: SimpleNamespace(status="passed")
    bend_release.audit_progress(d.r, d.i)
    registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
    with pytest.raises(ValueError, match="exactly one enrolled Bend item"):
        bend_release.audit_progress(d.r, d.i)
    assert not d.lease.delivery_checkpoint().get("check")
    assert ("finish", (d.head, 421, 57, None)) in events


@pytest.mark.parametrize("change", ["enrollment", "test-image"])
def test_resume_reconciles_check_after_verify_rewind_and_retries_provider(delivery, monkeypatch, change):
    from ontofactory.lifecycle import runner as lifecycle
    from ontofactory.lifecycle.model import STAGES, Item, Stage, WorkItem, load, save_items

    d, _, events = delivery
    issued_ci(d)
    ticket = d.lease.delivery_checkpoint()["attempt"]
    issue = WorkItem(id=d.i.id, title="Reviewed discount")
    item = Item(id=issue.id, stages=[Stage(s, "passed") for s in STAGES[:STAGES.index("approve")]],
                metrics=dict(issue_sha=lifecycle._issue_sha(issue), bend_epoch=d.gate["epoch"],
                             bend_receipt_commit=d.head, bend_gate_sha256=d.pin))
    record = d.repo.parent / "history.json"
    save_items(record, [item])
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: d.r.commit)
    runner = lifecycle.Runner(d.repo, d.r.config, engine=SimpleNamespace(cell=True), github=d.gh, record_path=record)
    runner._bend_lease, runner._bend_transport_policy = d.lease, d.p
    monkeypatch.setattr(runner, "_route_lines", lambda _: [dict(verdict="proof")])
    monkeypatch.setattr(runner, "_work_item", lambda *a, **k: issue)
    if change == "enrollment":
        (d.repo / ".ontofactory/config.toml").write_text('[pdd]\nbend_items = ["SALE", "LIMIT"]\n')
    else:
        monkeypatch.setenv("ONTOFACTORY_BEND_PYTHON_IMAGE", "sha256:" + "5" * 64)
    finish = d.gh.finish_bend_check

    def offline(*args):
        assert args == (d.head, 421, 57, None)
        raise ConnectionError("provider offline")

    monkeypatch.setattr(d.gh, "finish_bend_check", offline)
    with pytest.raises(ConnectionError, match="provider offline"):
        runner._run_item(item.id, None, None, "implement", None, 0)
    rewound = load(record).item(item.id)
    assert rewound.done("implement") and not any(rewound.done(s) for s in ("verify", "pr", "ci"))
    pending = d.lease.delivery_checkpoint()
    assert not pending["check"] and pending["revoking"] == ticket

    # Restoring the inputs does not cancel an already-started revocation.
    if change == "enrollment":
        (d.repo / ".ontofactory/config.toml").write_text('[pdd]\nbend_items = ["SALE"]\n')
    else:
        monkeypatch.delenv("ONTOFACTORY_BEND_PYTHON_IMAGE")
    monkeypatch.setattr(d.gh, "finish_bend_check", finish)
    runner._run_item(item.id, None, None, "implement", None, 0)
    assert events == [("finish", (d.head, 421, 57, None))]
    assert not d.lease.delivery_checkpoint()["revoking"]
