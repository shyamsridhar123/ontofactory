"""Delivery enrollment interlocks with real local receipts/ledger and no provider or compiler."""
import json
import shutil
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ontofactory import cli, config as factory_config
from ontofactory.engine.github import GitHub
from ontofactory.lifecycle import bend_release, bend_state, runner as lifecycle
from ontofactory.lifecycle.checkout_lease import CheckoutBusy, checkout_lease
from ontofactory.lifecycle.metrics import summarize
from ontofactory.lifecycle.model import STAGES, Item, Run, Stage, WorkItem, load, save_items
from ontofactory.pdd import bend_manifest
from test_bend_receipt_authority import checked, publish
from test_bend_state import paths, verdict
from test_pdd_bend import git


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


def test_approve_logs_the_release_review_as_a_person_approval_that_metrics_counts(delivery):
    """The approval line of a release review makes the merged Bend item count as person in metrics."""
    d, _, _ = delivery
    issued_ci(d)
    logged = []
    d.r._log = lambda item, kind, **fields: logged.append(dict(item=item.id, kind=kind, **fields))
    assert d.approve() == ("passed", "current-head review 812 by fixture")
    assert logged == [dict(item="SALE", kind="human", action="approval", approver_kind="person", active_minutes=0,
                           by="fixture", review_id=812, head=d.head)]
    merged = Item(id="SALE", pr_url=d.i.pr_url, stages=[Stage("merge", "passed")])
    assert summarize(Run(items=[merged]), logged)["merged_by_approver"]["person"] == 1


def test_pilot_refuses_item_branch_as_base_before_publication(delivery, monkeypatch):
    from ontofactory.lifecycle.bend_gate import base_commit

    d, _, events = delivery
    d.p.private_pilot_repository_id = 321
    d.p.base_branch = d.r.config.project.default_branch = d.branch
    monkeypatch.setenv("ONTOFACTORY_BEND_BASE", d.base)
    assert base_commit(d.repo, d.r.config, d.head) == d.base
    d.gh.bend_private_pilot = lambda *_: True
    d.journal = {"context": d.context, "pr": None}
    monkeypatch.setattr(bend_release.bend_transport, "push_head", lambda *_: pytest.fail("pushed to the base"))
    d.gh.pr_create = lambda *_: pytest.fail("attempted a same-branch PR")
    with pytest.raises(ValueError, match="item branch"):
        d.pr()
    assert not events


def test_protection_lookup_failure_never_selects_pilot_mode(delivery):
    from ontofactory.engine.github import GhError

    d, _, events = delivery
    d.gh.bend_private_pilot = lambda *_: pytest.fail("inferred a pilot from a denied lookup")

    def denied(*_):
        raise GhError("HTTP 403")

    d.gh.bend_branch_protected = denied
    with pytest.raises(GhError, match="403"):
        d.pr()
    assert not events


def test_pilot_mode_requires_current_ci_and_review_before_every_merge(delivery):
    d, _, events = delivery
    d.p.private_pilot_repository_id = 321
    d.gh.bend_private_pilot = lambda *args: args == ("main", 321)
    d.gh.bend_branch_protected = lambda *_: pytest.fail("queried branch protection")
    issued_ci(d)
    d.gh.bend_check_matches = lambda *_: False
    with pytest.raises(ValueError, match="App check"):
        d.approve()
    d.gh.bend_check_matches = lambda *_: True
    assert d.approve()[0] == "passed"
    d.gh.release_review = lambda *a, **kw: None
    assert d.merge()[0] == "waiting"
    assert not d.lease.delivery_checkpoint().get("review")
    assert not any(kind == "merge" for kind, _ in events)


def test_private_repository_must_still_match_after_the_review(delivery):
    d, _, events = delivery
    d.p.private_pilot_repository_id = 321
    d.gh.bend_private_pilot = lambda *_: True
    issued_ci(d)
    review = d.gh.release_review

    def changed(*args, **kwargs):
        d.gh.bend_private_pilot = lambda *_: False
        return review(*args, **kwargs)

    d.gh.release_review = changed
    with pytest.raises(ValueError, match="private pilot"):
        d.merge()
    assert not d.lease.delivery_checkpoint().get("intent")
    assert not any(kind == "merge" for kind, _ in events)


def test_superseded_app_check_during_review_cannot_reserve_a_merge(delivery):
    d, _, events = delivery
    d.p.private_pilot_repository_id = 321
    d.gh.bend_private_pilot = lambda *_: True
    issued_ci(d)
    original = d.gh.release_review

    def reviewed(*args, **kwargs):
        d.gh.bend_check_matches = lambda *_: False
        return original(*args, **kwargs)

    d.gh.release_review = reviewed
    with pytest.raises(ValueError, match="App check"):
        d.merge()
    assert not d.lease.delivery_checkpoint().get("intent")
    assert not any(kind == "merge" for kind, _ in events)


def test_switching_to_pilot_policy_cannot_reuse_a_protected_delivery(delivery):
    d, _, events = delivery
    issued_ci(d)
    policy = SimpleNamespace(**{**vars(d.p), "sha256": "e"*64, "private_pilot_repository_id": 321})
    updated = bend_release.Delivery(d.r, d.i, policy)
    with pytest.raises(ValueError, match="release policy"):
        updated.approve()
    assert not events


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


def resume_runner(d, monkeypatch, *, through="ci"):
    """Persist passed stages through the named stage; the caller owns the protected journal."""
    issue = WorkItem(id=d.i.id, title="Reviewed discount")
    item = Item(id=issue.id, route={"lane": "proof"},
                stages=[Stage(s, "passed") for s in STAGES[:STAGES.index(through) + 1]],
                metrics=dict(issue_sha=lifecycle._issue_sha(issue), bend_epoch=d.gate["epoch"],
                             bend_receipt_commit=d.head, bend_gate_sha256=d.pin))
    record = d.repo.parent / "history.json"
    save_items(record, [item])
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: d.r.commit)
    runner = lifecycle.Runner(d.repo, d.r.config, engine=SimpleNamespace(cell=True), github=d.gh, record_path=record)
    runner._bend_lease, runner._bend_transport_policy = d.lease, d.p
    monkeypatch.setattr(runner, "_route_lines", lambda _: [dict(verdict="proof")])
    monkeypatch.setattr(runner, "_work_item", lambda *a, **k: issue)
    return runner, item, issue


@pytest.mark.parametrize("failure_point", ["_checkout", "_anchor"])
def test_withdrawal_survives_local_failure_and_resumes_at_ci(delivery, monkeypatch, failure_point):
    d, registry, events = delivery
    issued_ci(d)
    runner, item, _ = resume_runner(d, monkeypatch)
    original_registry = registry.read_bytes()
    registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
    withdrawal = ("finish", (d.head, 421, 57, None))

    def resume():
        return runner._run_item(item.id, None, None, "ci", None, 0)

    def local_failure(*_):
        raise ValueError("local preflight unavailable")

    def offline(*args):
        assert ("finish", args) == withdrawal
        raise ConnectionError("provider offline")

    with monkeypatch.context() as broken:
        broken.setattr(runner, failure_point, local_failure)
        with monkeypatch.context() as disconnected:
            disconnected.setattr(d.gh, "finish_bend_check", offline)
            with pytest.raises(ConnectionError, match="provider offline"):
                resume()
        assert d.lease.delivery_checkpoint()["revoking"]["run"] == 421
        registry.write_bytes(original_registry)
        with pytest.raises(ValueError, match="local preflight unavailable"):
            resume()
        assert events == [withdrawal] and not d.lease.delivery_checkpoint()["revoking"]

    # The protected withdrawal was confirmed before the local failure. A later ordinary
    # resume of this unchanged candidate must enter CI, not accept or get stuck on history.
    def start_ci(_runner, work, name):
        assert work.done("pr") and work.stage("ci").status == "running"
        events.append((name, work.id))
        return "waiting", "fresh CI started"

    monkeypatch.setattr(bend_release, "run_stage", start_ci)
    monkeypatch.setattr(runner, "_anchor", lambda: None)
    assert resume().stage("ci").status == "waiting"
    assert events == [withdrawal, ("ci", item.id)]


@pytest.mark.parametrize("merge_requested", [False, True])
def test_restored_enrollment_restarts_publication_if_pr_closed_unmerged(delivery, monkeypatch, merge_requested):
    d, registry, events = delivery
    issued_ci(d)
    review = d.current_review()
    if merge_requested:
        d.save(intent=dict(check=d.journal["check"], ci=d.journal["ci"], review=review["id"]))
    runner, item, _ = resume_runner(d, monkeypatch, through="approve")
    old_pr = d.gh.release_pr(42)
    view = {**old_pr, "state": "closed" if merge_requested else "open"}
    monkeypatch.setattr(d.gh, "release_pr", lambda n: view)
    original_registry = registry.read_bytes()
    registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
    with pytest.raises(ValueError, match="exactly one enrolled Bend item"):
        runner._run_item(item.id, None, None, "verify", None, 0)
    registry.write_bytes(original_registry)
    if not merge_requested:
        saved = d.lease.delivery_checkpoint()
        view.update(state="closed", merged=True)
        with pytest.raises(ValueError, match="reconcile"):
            runner._run_item(item.id, None, None, "verify", None, 0)
        assert d.lease.delivery_checkpoint() == saved and load(runner.record_path).item(item.id).done("approve")
        view.update(merged=False)
    resumed = runner._run_item(item.id, None, None, "verify", None, 0)
    assert resumed.done("verify") and not resumed.stage("pr") and not resumed.stage("ci")
    assert not d.lease.delivery_checkpoint()["pr"]
    assert events == [("finish", (d.head, 421, 57, None))]


@pytest.mark.parametrize("during", ["verification-rewind", "ci-preflight"])
def test_closed_pr_recovers_if_local_stages_are_missing_or_replacement_ci_did_not_start(delivery, monkeypatch, during):
    d, registry, events = delivery
    issued_ci(d)
    runner, item, _ = resume_runner(d, monkeypatch)
    monkeypatch.setattr(factory_config, "bend_release_policy", lambda repo: d.p)
    monkeypatch.setattr(runner, "_anchor", lambda: None)
    view = d.gh.release_pr(42)

    def resume(through):
        return runner._run_item(item.id, None, None, through, None, 0)

    if during == "verification-rewind":
        with monkeypatch.context() as drift:
            drift.setenv("ONTOFACTORY_BEND_PYTHON_IMAGE", "sha256:" + "5" * 64)
            assert resume("implement").stage("pr") is None
    else:
        original = registry.read_bytes()
        registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
        with pytest.raises(ValueError, match="exactly one enrolled Bend item"):
            resume("ci")
        registry.write_bytes(original)
        lookups = iter([view, {**view, "state": "closed"}])
        monkeypatch.setattr(d.gh, "release_pr", lambda n: next(lookups))
        assert "closed" in resume("ci").stage("ci").evidence
    monkeypatch.setattr(d.gh, "release_pr", lambda n: {**view, "state": "closed"})
    assert resume("implement").stage("pr") is None
    assert d.lease.delivery_checkpoint()["pr"] is None
    assert events == [("finish", (d.head, 421, 57, None))]


@pytest.mark.parametrize("outage", [False, True], ids=["online", "provider-outage"])
def test_edited_issue_resume_withdraws_original_check_before_delivery(delivery, monkeypatch, outage):
    d, registry, events = delivery
    issued_ci(d)
    ticket = d.lease.delivery_checkpoint()["attempt"]
    withdrawal = (ticket["head"], ticket["run"], ticket["app"], None)
    runner, item, issue = resume_runner(d, monkeypatch)
    issue.body = "The discount requirements changed after intake."
    original_registry = registry.read_bytes()
    registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))

    def resume():
        return runner._run_item(item.id, None, None, None, None, 0)

    def no_delivery(_runner, _item, stage):
        pytest.fail(f"edited issue reached delivery stage {stage}")

    monkeypatch.setattr(bend_release, "run_stage", no_delivery)
    reason = "issue changed since intake|exactly one enrolled Bend item"
    if outage:
        def offline(*args):
            events.append(("offline", args))
            raise ConnectionError("provider offline")

        with monkeypatch.context() as m:
            m.setattr(d.gh, "finish_bend_check", offline)
            with pytest.raises(ConnectionError, match="provider offline"):
                resume()
        assert events == [("offline", withdrawal)]
        pending = d.lease.delivery_checkpoint()
        assert not pending.get("check") and pending["revoking"] == ticket
        registry.write_bytes(original_registry)
        # The retry must finish the withdrawal, not waive the still-stale issue.
        reason = "issue changed since intake"

    with pytest.raises((lifecycle.StageError, ValueError), match=reason):
        resume()
    expected = [("offline", withdrawal)] if outage else []
    assert events == [*expected, ("finish", withdrawal)]
    journal = d.lease.delivery_checkpoint()
    assert not any(journal.get(key) for key in ("check", "attempt", "revoking"))


def test_republishing_new_receipt_on_same_pr_keeps_withdrawal_until_ci(delivery, monkeypatch):
    d, _, events = delivery
    runner, item, _ = resume_runner(d, monkeypatch, through="verify")
    old_head = d.gate["revision"]
    # A previous receipt used the same PR. The replacement receipt differs from the old journal.
    d.save(context={**d.context, "head": old_head, "gate": "7"*64}, ci="8"*64, check=420,
           attempt=dict(repository=d.p.repository, head=old_head, app=d.p.app_id, run=420))
    d.revoke_check()
    view = d.gh.release_pr(42)
    monkeypatch.setattr(d.gh, "release_pr", lambda n: view)
    monkeypatch.setattr(d.gh, "pr_edit", lambda *a: None, raising=False)
    monkeypatch.setattr(d.r, "_pr_body", lambda *a: "replacement receipt", raising=False)
    monkeypatch.setattr(bend_release.bend_transport, "push_head", lambda *a: None)
    d.i = item
    assert d.pr()[0] == "passed"
    item.stages.append(Stage("pr", "passed"))
    runner._save(item)
    monkeypatch.setattr(runner, "_unlogged_pushes", lambda _: None)  # fixture publication has no remote log
    view["state"] = "closed"
    with pytest.raises(ValueError, match="closed"):
        d.ci()  # closed after republication, before a replacement check was started
    resumed = runner._run_item(item.id, None, None, "verify", None, 0)
    assert resumed.done("verify") and not resumed.stage("pr")
    assert d.lease.delivery_checkpoint()["pr"] is None
    assert events == [("finish", (old_head, 420, d.p.app_id, None))]


@pytest.mark.parametrize("transferred", [False, True], ids=["before-transfer", "ack-lost"])
def test_ordinary_resume_reconciles_both_heads_of_replacement_push(delivery, monkeypatch, transferred):
    d, _, events = delivery
    runner, item, _ = resume_runner(d, monkeypatch, through="verify")
    old = d.gate["revision"]
    d.save(context={**d.context, "head": old, "gate": "7"*64}, ci="8"*64, check=420,
           attempt=dict(repository=d.p.repository, head=old, app=d.p.app_id, run=420))
    d.revoke_check()
    view = {**d.gh.release_pr(42), "head_sha": old}
    pushes, edits = [], []

    def push(repo, policy, github, branch, head, **kw):
        assert branch == "factory/SALE" and head == d.head
        assert kw == {"expected_head": old}
        pushes.append(head)
        if len(pushes) == 1:
            if transferred:
                view["head_sha"] = head
            raise ConnectionError("publication interrupted")
        view["head_sha"] = head

    monkeypatch.setattr(bend_release.bend_transport, "push_head", push)
    monkeypatch.setattr(factory_config, "bend_release_policy", lambda repo: d.p)
    monkeypatch.setattr(d.gh, "release_pr", lambda n: view)
    monkeypatch.setattr(d.gh, "pr_edit", lambda n, body: edits.append(n), raising=False)
    monkeypatch.setattr(runner, "_pr_body", lambda *a: "replacement receipt")
    monkeypatch.setattr(runner, "_anchor", lambda: None)

    def resume():
        return runner._run_item(item.id, None, None, "pr", None, 0)

    assert "publication interrupted" in resume().stage("pr").evidence
    pending = d.lease.delivery_checkpoint()
    current = view["head_sha"]
    for wrong in ({"head_sha": "a"*40}, {"number": 43}, {"head_repo": "other/store"},
                  {"head_ref": "factory/OTHER"}, {"state": "closed"}, {"merged": True, "state": "closed"}):
        with monkeypatch.context() as m:
            m.setattr(d.gh, "release_pr", lambda n: {**view, **wrong})
            with pytest.raises(ValueError, match="reconcile"):
                resume()
        assert d.lease.delivery_checkpoint() == pending and view["head_sha"] == current
        assert pushes == [d.head] and not edits
    with monkeypatch.context() as m:
        def offline(_):
            raise ConnectionError("status unavailable")
        m.setattr(d.gh, "release_pr", offline)
        with pytest.raises(ConnectionError, match="status unavailable"):
            resume()
    assert d.lease.delivery_checkpoint() == pending
    assert resume().done("pr") and edits == [42]
    assert len(pushes) == (1 if transferred else 2)
    saved = d.lease.delivery_checkpoint()
    assert saved["context"]["head"] == d.head and saved["pr"] == 42 and not saved.get("check")
    assert events == [("finish", (old, 420, d.p.app_id, None))]


@pytest.mark.parametrize("change", ["enrollment", "test-image"])
def test_resume_reconciles_check_after_verify_rewind_and_retries_provider(delivery, monkeypatch, change):
    d, _, events = delivery
    issued_ci(d)
    ticket = d.lease.delivery_checkpoint()["attempt"]
    runner, item, _ = resume_runner(d, monkeypatch)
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
    history = load(runner.record_path).item(item.id)
    if change == "enrollment":
        assert history.done("ci")  # Withdrawal precedes all candidate work, including a local rewind.
    else:
        assert history.done("implement") and not any(history.done(s) for s in ("verify", "pr", "ci"))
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


@pytest.fixture
def public_delivery(paths, monkeypatch):
    """A registry-only item with an issued check, an edited issue, and no held lease."""
    repo, home = paths
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    git(repo, "init", "-qb", "main")
    (repo / ".ontofactory/config.toml").write_text(
        '[project]\ngithub = "test/store"\ngithub_app = true\n[engine]\ncell = true\n')
    config = factory_config.load_config(repo)
    registry = repo.parent / "enrollments.json"
    registry.write_text(json.dumps({str(repo): ["SALE"]}))
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", registry)
    assert bend_manifest.requires_bend(repo, config.pdd, "SALE")

    issue = WorkItem(id="SALE", title="Reviewed discount")
    item = Item(id=issue.id, route={"lane": "proof"}, metrics={"issue_sha": lifecycle._issue_sha(issue)},
                stages=[Stage(s, "passed") for s in STAGES[:STAGES.index("approve")]])
    save_items(repo / lifecycle.RECORD_FILE, [item])
    issue.body = "The discount requirements changed after intake."
    ticket = dict(repository="test/store", head="b"*40, run=421, app=57)
    policy = SimpleNamespace(repository="test/store", base_branch="main", app_id=57, sha256="f"*64)
    with bend_state.item_lease(repo, issue.id) as lease:
        lease.save_delivery(dict(context=dict(repository=policy.repository, item=issue.id, policy=policy.sha256,
                                              head=ticket["head"], base="a"*40),
                                 pr=42, check=ticket["run"], ci="e"*64, attempt=ticket))

    events = []
    token = lambda: pytest.fail("requested live credentials")
    token.repo, token.app_id = policy.repository, policy.app_id
    gh = GitHub(policy.repository, token=token)
    bound = []
    monkeypatch.setattr(gh, "bind_checkout", bound.append)

    def finish(*args):
        assert bound[-1] == repo
        events.append(args)

    monkeypatch.setattr(gh, "finish_bend_check", finish)
    monkeypatch.setattr(factory_config, "bend_release_policy", lambda root: policy if root == repo else None)
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "9"*40)
    monkeypatch.setattr(lifecycle, "_default_github", lambda config: gh)
    monkeypatch.setattr(lifecycle.Runner, "_work_item", lambda *a, **k: issue)
    monkeypatch.setattr(lifecycle.Runner, "_route_lines", lambda *a: [dict(verdict="proof")])
    monkeypatch.setattr(lifecycle.Runner, "_run_stage", lambda *a: pytest.fail("entered a lifecycle stage"))
    return repo, config, registry, gh, ticket, events


@pytest.mark.parametrize("manifest", [True, False], ids=["manifest-present", "manifest-removed"])
def test_public_run_reconciles_removed_operator_enrollment_before_edited_issue(public_delivery, manifest):
    repo, config, registry, _, ticket, events = public_delivery
    registry.write_text("{}")
    if not manifest:
        (repo / "specs/SALE/bend.json").unlink()
    reason = "missing or mismatched enrollment" if manifest else "unfinished protected delivery"
    with pytest.raises(ValueError, match=reason):
        lifecycle.Runner(repo, config).run("SALE")
    assert events == [(ticket["head"], ticket["run"], ticket["app"], None)]
    with bend_state.evidence_reader(repo, "SALE") as reader:
        journal = reader.delivery_checkpoint()
    assert not any(journal.get(key) for key in ("check", "ci", "attempt", "revoking"))


@pytest.mark.parametrize("command,drop_manifest", [
    (("run", "SALE"), False), (("run", "SALE", "--lane", "test", "--by", "operator"), True),
    (("plan", "SALE", "--replan"), True)])
def test_cli_retries_exact_removed_enrollment_ticket(public_delivery, monkeypatch, capsys, command, drop_manifest):
    repo, _, registry, gh, ticket, events = public_delivery
    registry.write_text("{}")
    withdrawal = (ticket["head"], ticket["run"], ticket["app"], None)
    history = (repo / lifecycle.RECORD_FILE).read_bytes()

    def offline(*args):
        events.append(args)
        with pytest.raises(CheckoutBusy), checkout_lease(repo):
            pytest.fail("withdrawal lacked the checkout lock")
        with pytest.raises(TimeoutError, match="item lease"), bend_state.item_lease(repo, "SALE"):
            pytest.fail("withdrawal lacked the item lock")
        raise TimeoutError("provider unavailable")

    def refused(message):
        assert cli.main([*command, "--repo", str(repo)]) == 2
        assert message in capsys.readouterr().err

    with monkeypatch.context() as m:
        m.setattr(gh, "finish_bend_check", offline)
        refused("provider unavailable")
    with bend_state.evidence_reader(repo, "SALE") as reader:
        pending = reader.delivery_checkpoint()
    assert events == [withdrawal]
    assert not pending["check"] and not pending["attempt"] and pending["revoking"] == ticket

    if drop_manifest:
        (repo / "specs/SALE/bend.json").unlink()
    reason = "unfinished protected delivery" if drop_manifest else "missing or mismatched enrollment"
    refused(reason)
    refused(reason)  # The PR is still open; do not enter legacy after withdrawal.
    assert events == [withdrawal, withdrawal]
    assert (repo / lifecycle.RECORD_FILE).read_bytes() == history
    with bend_state.evidence_reader(repo, "SALE") as reader:
        assert not reader.delivery_checkpoint()["revoking"]


@pytest.mark.parametrize("refusal,reason", [("alias", "mismatched enrollment"), ("wrong-app", "GitHub App"),
                                           ("no-policy", "original repository and App"), ("merge-intent", "reconcile")])
def test_public_run_preserves_ticket_on_wrong_identity_or_unknown_merge(public_delivery, monkeypatch, refusal, reason):
    repo, config, registry, gh, _, events = public_delivery
    with bend_state.item_lease(repo, "SALE") as lease:
        before = lease.delivery_checkpoint()
        if refusal == "merge-intent":
            before.update(review={"id": 812}, intent={"ci": before["ci"], "check": before["check"], "review": 812})
            lease.save_delivery(before)
            gh.release_pr = lambda n: dict(number=n, state="open", merged=False, head_repo=gh.repo, base_repo=gh.repo,
                                           base_ref="main", head_ref="factory/SALE", head_sha=before["context"]["head"],
                                           base_sha=before["context"]["base"])
    if refusal != "alias":
        registry.write_text("{}")
    if refusal == "wrong-app":
        gh.token.app_id += 1
    if refusal == "no-policy":
        monkeypatch.setattr(factory_config, "bend_release_policy", lambda repo: None)
    with pytest.raises(ValueError, match=reason):
        lifecycle.Runner(repo, config).run("sale" if refusal == "alias" else "SALE")
    with bend_state.evidence_reader(repo, "SALE") as reader:
        assert reader.delivery_checkpoint() == before
    assert not events


def test_public_run_without_bend_state_never_provisions_it(tmp_path, monkeypatch):
    repo, home = tmp_path / "legacy", tmp_path / "operator"
    repo.mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "9"*40)
    runner = lifecycle.Runner(repo, engine=object(), github=object())
    monkeypatch.setattr(runner, "_run_item", lambda item, *args: item)
    assert runner.run("LEGACY") == "LEGACY"
    with pytest.raises(ValueError, match="invalid portable repository path"):
        runner.run("../LEGACY")
    (repo / "specs/STRAY").mkdir(parents=True)
    (repo / "specs/STRAY/bend.json").touch()
    with pytest.raises(ValueError, match="missing or mismatched enrollment"):
        runner.run("STRAY")
    assert not (home / ".ontofactory").exists()


def test_public_run_does_not_open_another_checkouts_ticket(public_delivery, monkeypatch):
    repo, config, _, _, _, events = public_delivery
    store = repo.parent / "operator/.ontofactory/bend-state"
    original = set(store.iterdir())
    other = repo.with_name("another-checkout")
    other.mkdir()
    runner = lifecycle.Runner(other, config)
    monkeypatch.setattr(runner, "_run_item", lambda item, *args: item)
    assert runner.run("SALE") == "SALE"
    assert not events and set(store.iterdir()) == original
