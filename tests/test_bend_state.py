"""Host state tests. All operator actions target disposable, local fixture stores."""
import ast
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from ontofactory.lifecycle import bend_state as state
from ontofactory.lifecycle.integrity import check_digest
from ontofactory.pdd.bend import BendCheck
from ontofactory.pdd.bend_evidence import BendEvidence, BendIdentity, BendOutcome
from ontofactory.pdd.bend_manifest import load_manifest
from ontofactory.pdd.intent import spec_dir_hash


ITEM = "SALE"
IMAGE = "1" * 64
HEAD = "a" * 40


@pytest.fixture
def paths(tmp_path):
    repo = tmp_path / "checkout"
    shutil.copytree(Path(__file__).parents[1] / "examples/bend_discount", repo)
    spec = repo / "specs" / ITEM
    (spec / "decision-cards.md").write_text("## D1: Apply the threshold?\nRequirement: R1\n"
                                           "Context: See policy.\nOptions:\n- A. Yes\n- B. No\n"
                                           "Answer:\nApproved by:\n", encoding="utf-8")
    freeze_checks(repo)
    return repo, tmp_path / "operator"


def freeze_checks(repo):
    files = load_manifest(repo, "specs", ITEM).boundary_files
    data = {"checks": {p: check_digest((repo / p).read_bytes()) for p in files}}
    (repo / "specs/SALE/checks.json").write_text(json.dumps(data), encoding="utf-8")


def review(repo, store):
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        lease.invalidate_review()
        lease.record_review(*state.review_pins(repo, ITEM))


def grant(repo, store, **kw):
    native, frozen = state.contract_pins(repo, ITEM)
    return state.operator_approve(repo, ITEM, **{
        "state_dir": store, "native_sha256": native, "spec_sha256": frozen, "max_repairs": 2, **kw,
    })


def approve(repo, store, **kw):
    review(repo, store)
    return grant(repo, store, **kw)


def verdict(repo, outcome=BendOutcome.KERNEL_ACCEPTED, revision=HEAD):
    manifest = load_manifest(repo, "specs", ITEM)
    identity = BendIdentity(backend="bend", item=ITEM, subject=manifest.subject, entrypoint=manifest.entrypoint,
                            approval_sha256=manifest.approval_digest(repo), snapshot_sha256=manifest.candidate_digest(repo),
                            toolchain_sha256=IMAGE, required_laws=manifest.required_laws)
    notes = json.dumps([{"commit": revision}, {"stderr": "private-fixture-marker"}]).encode()
    evidence = BendEvidence(version=1, producer="host-verifier", identity=identity, outcome=outcome,
                            accepted_laws=identity.required_laws if outcome == BendOutcome.KERNEL_ACCEPTED else (),
                            diagnostics_sha256=hashlib.sha256(notes).hexdigest())
    return BendCheck(evidence, notes)


def begin(lease, approval, check, revision=HEAD):
    lease.begin_check(approval, revision=revision, snapshot_sha256=check.evidence.identity.snapshot_sha256,
                      toolchain_sha256=IMAGE)


@pytest.mark.parametrize("file", ["decision-cards.md", "checks.json", "LAWS.bend"])
def test_only_operator_can_start_an_epoch_for_current_pins(paths, file):
    repo, store = paths
    spec = repo / "specs" / ITEM
    pins = state.contract_pins(repo, ITEM)
    manifest = load_manifest(repo, "specs", ITEM)
    boundaries = {name: hashlib.sha256((repo / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                  for name in manifest.boundary_files}
    frozen = hashlib.sha256(json.dumps(["bend-freeze/v2", spec_dir_hash(spec), boundaries],
                                      sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert pins == (manifest.approval_digest(repo), frozen)
    (spec / "approved.sha256").write_text(pins[1])
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*pins) is None  # candidate-written legacy approval never authorizes
    old = approve(repo, store)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*pins) == old and old.by.strip()
        assert lease.consume_repair(old) == 1
    assert approve(repo, store, max_repairs=100) == old  # cannot top up by replay
    if file == "checks.json":
        test = repo / load_manifest(repo, "specs", ITEM).boundary_files[0]
        with test.open("ab") as out:
            out.write(b"# amended check\n")
        freeze_checks(repo)
    else:
        with (spec / file).open("ab") as out:
            out.write(b"changed\n")
    new_pins = state.contract_pins(repo, ITEM)
    assert (new_pins[0] == pins[0]) == (file != "LAWS.bend")
    assert new_pins[1] != pins[1]
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*new_pins) is None
    with pytest.raises(ValueError):
        approve(repo, store, native_sha256=pins[0], spec_sha256=pins[1])
    new = approve(repo, store)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert new.epoch != old.epoch and lease.approval(*pins) is None
        assert lease.checkpoint(new).repairs_used == 0
        with pytest.raises(ValueError):
            lease.consume_repair(old)


@pytest.mark.parametrize("kwargs", [
    {"approver_kind": "simulated"}, {"approver_kind": "agent"}, {"by": "agent"}, {"by": "simulated"},
    {"by": "   "}, {"by": "not-the-host-principal"}, {"max_repairs": True}, {"max_repairs": -1},
])
def test_no_agent_or_freeform_operator_identity(paths, kwargs):
    repo, store = paths
    with pytest.raises(ValueError):
        approve(repo, store, **kwargs)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*state.contract_pins(repo, ITEM)) is None


def test_debit_cannot_be_rolled_back_by_failure_or_new_candidate(paths):
    repo, store = paths
    a = approve(repo, store)
    with pytest.raises(RuntimeError, match="call interrupted"):
        with state.item_lease(repo, ITEM, state_dir=store) as lease:
            assert lease.consume_repair(a) == 1
            raise RuntimeError("call interrupted")
    (repo / "proofs/SALE/PROOF.bend").write_bytes(b"new attempt\n")
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*state.contract_pins(repo, ITEM)) == a
        assert lease.consume_repair(a) == 2
        with pytest.raises(state.RepairLimitReached):
            lease.consume_repair(a)
        assert lease.checkpoint(a).repairs_used == 2
    with pytest.raises(RuntimeError):
        lease.consume_repair(a)


def test_new_check_invalidates_even_same_candidate_pin_before_call(paths):
    repo, store = paths
    a = approve(repo, store)
    accepted = verdict(repo)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        begin(lease, a, accepted)
        ck = lease.finish_check(a, accepted)
        assert ck.record_sha256 == hashlib.sha256(accepted.evidence.to_bytes()).hexdigest()
        assert ck.diagnostics_sha256 == hashlib.sha256(accepted.diagnostics).hexdigest()
        assert ck.status == BendOutcome.KERNEL_ACCEPTED
        assert ck.revision == HEAD and ck.toolchain_sha256 == IMAGE
        assert ck.snapshot_sha256 == accepted.evidence.identity.snapshot_sha256
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.checkpoint(a) == ck
        begin(lease, a, accepted)  # process ends without publishing
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.checkpoint(a).record_sha256 is None
        with pytest.raises(ValueError):
            lease.finish_check(a, accepted)  # no in-flight check owned by this lease
        for outcome in [BendOutcome.TIMEOUT, BendOutcome.STALE, BendOutcome.INVALID_OR_INCOMPLETE]:
            begin(lease, a, accepted)
            ck = lease.finish_check(a, verdict(repo, outcome))
            assert ck.status == outcome and ck.record_sha256 is None and ck.repairs_used == 0
        begin(lease, a, accepted)
        with pytest.raises(ValueError):
            lease.finish_check(a, replace(accepted, diagnostics=b"wrong bytes"))
        assert lease.checkpoint(a).record_sha256 is None
    assert all(b"private-fixture-marker" not in p.read_bytes() for p in store.rglob("*") if p.is_file())


def test_checkpoint_rejects_mismatched_host_results(paths):
    repo, store = paths
    a = approve(repo, store)
    accepted = verdict(repo)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        for change in ({"snapshot_sha256": "9" * 64}, {"approval_sha256": "8" * 64},
                       {"toolchain_sha256": "7" * 64}, {"item": "OTHER"}):
            begin(lease, a, accepted)
            ev = replace(accepted.evidence, identity=replace(accepted.evidence.identity, **change))
            with pytest.raises(ValueError):
                lease.finish_check(a, replace(accepted, evidence=ev))
            assert lease.checkpoint(a).record_sha256 is None
        begin(lease, a, accepted)
        with pytest.raises(ValueError):
            lease.finish_check(a, verdict(repo, revision="b" * 40))


def test_parallel_process_dies_after_charge_and_kernel_releases_lease(paths):
    repo, store = paths
    a = approve(repo, store)
    child = """
import sys
from ontofactory.lifecycle.bend_state import item_lease, contract_pins
repo, store, item = sys.argv[1:]
with item_lease(repo, item, state_dir=store) as lease:
    approval = lease.approval(*contract_pins(repo, item))
    lease.reserve_implementation(approval)
    lease.consume_repair(approval)
    print("charged", flush=True)
    sys.stdin.read()
"""
    proc = subprocess.Popen([sys.executable, "-c", child, str(repo), str(store), ITEM], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        assert proc.stdout.readline().strip() == "charged"
        with pytest.raises(TimeoutError), state.item_lease(repo, ITEM, state_dir=store, timeout_s=0.05):
            pytest.fail("overlapping lease")
        with pytest.raises(TimeoutError), state.item_lease(repo, ITEM, state_dir=store.with_name("another-store")):
            pytest.fail("a different store must not bypass the runner lease")
        other_repo = store.parent / "other-checkout"
        other_repo.mkdir()
        for location, item in [(repo, "OTHER"), (other_repo, ITEM)]:
            with state.item_lease(location, item, state_dir=store) as other:
                assert other.approval(a.native_sha256, a.spec_sha256) is None
    finally:
        proc.kill()
        proc.communicate(timeout=10)
    with state.item_lease(repo, ITEM, state_dir=store, timeout_s=1) as lease:
        assert lease.checkpoint(a).repairs_used == 1
        assert lease.reserve_implementation(a) == 2  # the dead holder already spent its free call


@pytest.mark.parametrize("name", ["", "../oops", "bad/id"])
def test_reject_bad_item_or_overlap(paths, name):
    repo, store = paths
    with pytest.raises(ValueError), state.item_lease(repo, name, state_dir=store):
        pass
    for location in [repo, repo / ".state", repo / ".git" / "hidden"]:
        with pytest.raises(ValueError), state.item_lease(repo, ITEM, state_dir=location):
            pass
    assert not (repo / ".state").exists()


def test_linked_inputs_and_state_rejected(paths, tmp_path):
    repo, store = paths
    store.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(store, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    with pytest.raises(ValueError), state.item_lease(repo, ITEM, state_dir=alias / "sub"):
        pass
    (repo / "specs/SALE/extra").symlink_to(store, target_is_directory=True)
    with pytest.raises(ValueError):
        state.contract_pins(repo, ITEM)


def test_state_files_cannot_be_hard_linked_into_checkout(paths):
    repo, store = paths
    a = approve(repo, store)
    for p in list(store.rglob("*")):
        if not p.is_file():
            continue
        alias = repo / "link"
        os.link(p, alias)
        try:
            with pytest.raises(ValueError), state.item_lease(repo, ITEM, state_dir=store) as lease:
                lease.checkpoint(a)
        finally:
            alias.unlink()


def test_default_state_is_in_operator_home_not_candidate_environment(paths, monkeypatch):
    repo, _ = paths
    home = repo.parent / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("BEND_STATE_DIR", str(repo / "candidate-state"))
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-for-persistence-test")
    a = approve(repo, None)
    default = home / ".ontofactory/bend-state"
    with state.item_lease(repo, ITEM, state_dir=default) as lease:
        assert lease.approval(*state.contract_pins(repo, ITEM)) == a
    assert not (repo / "candidate-state").exists()
    assert all(b"fake-token-for-persistence-test" not in p.read_bytes() for p in default.iterdir() if p.is_file())


@pytest.mark.parametrize("changed", ["specs/SALE/decision-cards.md", "proofs/SALE/PROOF.bend"])
def test_inputs_changed_during_check_cannot_publish(paths, changed):
    repo, store = paths
    a = approve(repo, store)
    checked = verdict(repo)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        begin(lease, a, checked)
        (repo / changed).write_text("different input")
        with pytest.raises(ValueError, match="stale"):
            lease.finish_check(a, checked)
        if changed.startswith("specs/"):
            with pytest.raises(ValueError, match="stale"):
                lease.consume_repair(a)
        cp = lease.checkpoint(a)
        assert cp.status == "stale" and cp.record_sha256 is None and cp.repairs_used == 0


def test_return_to_identical_grant_cannot_replenish_attempts_or_restore_evidence(paths):
    repo, store = paths
    card = repo / "specs/SALE/decision-cards.md"
    original = card.read_bytes()
    first = approve(repo, store)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.reserve_implementation(first) == 0
        assert lease.reserve_implementation(first) == 1
        check = verdict(repo)
        begin(lease, first, check)
        assert lease.finish_check(first, check).record_sha256
    card.write_bytes(original.replace(b"threshold?", b"amended threshold?"))
    middle = approve(repo, store)
    card.write_bytes(original)
    again = approve(repo, store)
    assert first == again and middle.epoch != again.epoch
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        with pytest.raises(ValueError):
            lease.checkpoint(middle)
        cp = lease.checkpoint(again)
        assert cp.repairs_used == 1 and cp.implementation_reserved and cp.record_sha256 is None


def test_no_state_in_another_checkout_or_through_traversal(paths):
    repo, store = paths
    other = store.parent / "other-tree"
    other.mkdir()
    (other / ".git").write_text("gitdir: elsewhere")
    for bad in [other / "state", repo / ".." / "new-place"]:
        with pytest.raises(ValueError), state.item_lease(repo, ITEM, state_dir=bad):
            pass
        assert not bad.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_shared_state_directory_or_writable_ancestor_refused_before_writing(paths):
    repo, store = paths
    store.mkdir(mode=0o700)
    store.chmod(0o777)
    for bad in (store, store / "untrusted-child"):
        with pytest.raises(ValueError), state.item_lease(repo, ITEM, state_dir=bad):
            pass
    assert not list(store.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="NTFS permissions")
def test_windows_rejects_directory_or_ancestor_writable_by_other_accounts(paths):
    repo, store = paths
    store.mkdir(mode=0o700)
    # Only the empty directory in this test's private temp fixture gets an ACE.
    acl = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    subprocess.run([acl, str(store), "/grant", "*S-1-1-0:(OI)(CI)M"], check=True,
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    for bad in (store, store / "untrusted-child"):
        with pytest.raises(ValueError), state.item_lease(repo, ITEM, state_dir=bad):
            pass
    assert not list(store.iterdir())


def test_implementation_charge_survives_abandoned_calls_and_shares_repair_budget(paths):
    repo, store = paths
    a = approve(repo, store)
    with pytest.raises(RuntimeError, match="abandoned"), state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.reserve_implementation(a) == 0
        raise RuntimeError("abandoned initial authoring")
    (repo / "app/main.bend").write_bytes(b"partial authoring")
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.checkpoint(a).implementation_reserved
        assert lease.reserve_implementation(a) == 1
        assert lease.consume_repair(a) == 2
    review(repo, store)
    assert grant(repo, store, max_repairs=200) == a
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        for reserve in (lease.reserve_implementation, lease.consume_repair):
            with pytest.raises(state.RepairLimitReached):
                reserve(a)
        assert lease.checkpoint(a).repairs_used == 2


def test_zero_allowance_permits_exactly_the_first_implementation(paths):
    repo, store = paths
    a = approve(repo, store, max_repairs=0)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.reserve_implementation(a) == 0
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        with pytest.raises(state.RepairLimitReached):
            lease.reserve_implementation(a)


def test_grant_requires_completed_matching_host_review_even_for_a_noop_replan(paths):
    repo, store = paths
    pins = state.contract_pins(repo, ITEM)
    with pytest.raises(ValueError, match="review"):
        grant(repo, store)
    a = approve(repo, store)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.reserve_implementation(a) == 0
        lease.invalidate_review()  # crash or failed reviewer before publication
        assert lease.approval(*pins) is None
        with pytest.raises(ValueError):
            lease.reserve_implementation(a)
    with pytest.raises(ValueError, match="review"):
        grant(repo, store)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*pins) is None
        with pytest.raises(ValueError):
            lease.record_review(*state.review_pins(repo, ITEM))  # failed review belonged to another run
        lease.invalidate_review()
        lease.record_review(pins[0], "0" * 64)
        assert lease.approval(*pins) is None
    with pytest.raises(ValueError, match="review"):
        grant(repo, store)
    review(repo, store)
    assert grant(repo, store) == a
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.reserve_implementation(a) == 1


def test_answers_are_approval_bound_but_questions_and_options_are_review_bound(paths):
    repo, store = paths
    spec = repo / "specs/SALE"
    card = spec / "decision-cards.md"
    before = state.contract_pins(repo, ITEM)
    reviewed = state.review_pins(repo, ITEM)
    review(repo, store)
    card.write_text(card.read_text().replace("Answer:", "Answer: A.\nMore detail.").replace(
        "Approved by:", "Approved by: fixture user"))
    assert state.review_pins(repo, ITEM) == reviewed and state.contract_pins(repo, ITEM) != before
    a = grant(repo, store)
    answered = card.read_text()
    for edit in ["threshold?", "R1", "See policy.", "- B. No"]:
        card.write_text(answered.replace(edit, "different"))
        assert state.review_pins(repo, ITEM) != reviewed
        with pytest.raises(ValueError, match="review"):
            grant(repo, store)
    card.write_text(answered)
    (spec / "build-plan.md").write_text("different implementation plan")
    assert state.review_pins(repo, ITEM) != reviewed
    with pytest.raises(ValueError, match="review"):
        grant(repo, store)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*state.contract_pins(repo, ITEM)) is None
        with pytest.raises(ValueError):
            lease.reserve_implementation(a)


@pytest.mark.parametrize("bad", ["missing-freeze", "empty-map", "extra-file", "wrong-case", "extra-field",
                                 "duplicate-key", "bad-hash", "changed-file", "missing-file", "blank-file", "hardlink"])
def test_full_spec_and_review_require_exact_live_frozen_boundary_checks(paths, bad):
    repo, _ = paths
    freeze = repo / "specs/SALE/checks.json"
    model = json.loads(freeze.read_bytes())
    checks = model["checks"]
    path = next(iter(checks))
    file = repo / path
    if bad == "missing-freeze":
        freeze.unlink()
    elif bad == "duplicate-key":
        freeze.write_text('{"checks": {}, "checks": ' + json.dumps(checks) + "}")
    elif bad == "changed-file":
        file.write_text("changed after freeze")
    elif bad == "missing-file":
        file.unlink()
    elif bad == "blank-file":
        file.write_bytes(b"  \r\n")
        freeze_checks(repo)
    elif bad == "hardlink":
        os.link(file, repo.parent / "other-name")
    else:
        if bad == "empty-map":
            checks.clear()
        elif bad == "extra-file":
            checks["tests/extra.py"] = "0" * 64
        elif bad == "wrong-case":
            checks[path.upper()] = checks.pop(path)
        elif bad == "extra-field":
            model["other"] = []
        else:
            checks[path] = "bad"
        freeze.write_text(json.dumps(model))
    for func in (state.contract_pins, state.review_pins):
        with pytest.raises((ValueError, FileNotFoundError)):
            func(repo, ITEM)


def test_no_declared_boundaries_allow_only_absent_or_exact_empty_freeze(paths):
    repo, _ = paths
    spec = repo / "specs/SALE"
    manifest = json.loads((spec / "bend.json").read_bytes())
    manifest["boundary_tests"] = {}
    manifest["laws"]["R3"] = ["other_law"]
    (spec / "bend.json").write_text(json.dumps(manifest))
    freeze = spec / "checks.json"
    with pytest.raises(ValueError):
        state.contract_pins(repo, ITEM)
    freeze.unlink()
    assert state.review_pins(repo, ITEM)
    freeze.write_text('{"checks": {}}')
    assert state.contract_pins(repo, ITEM)


def test_refreezing_an_edited_boundary_file_does_not_reuse_the_host_review(paths):
    repo, store = paths
    boundary = repo / load_manifest(repo, "specs", ITEM).boundary_files[0]
    original = state.review_pins(repo, ITEM)
    review(repo, store)
    # The existing check digest deliberately ignores checkout line endings.
    boundary.write_bytes(boundary.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert state.review_pins(repo, ITEM) == original
    with boundary.open("ab") as out:
        out.write(b"# amended test\n")
    freeze_checks(repo)
    native, changed = state.review_pins(repo, ITEM)
    assert native == original[0] and changed != original[1]
    with pytest.raises(ValueError, match="review"):
        grant(repo, store)
    review(repo, store)
    assert grant(repo, store).native_sha256 == native


def test_boundary_literal_whitespace_cannot_reuse_review_or_approval(paths):
    repo, store = paths
    boundary = repo / load_manifest(repo, "specs", ITEM).boundary_files[0]
    original = (b'def test_payload_pin():\n    request = """1001 \n"""\n'
                b'    assert request != "1001 \\n"\n')
    edited = original.replace(b"1001 \n", b"1001\n")
    before, after = (ast.parse(source).body[0] for source in (original, edited))
    expected = before.body[1].test.comparators[0].value
    assert before.body[0].value.value == expected
    assert after.body[0].value.value != expected
    assert check_digest(original) == check_digest(edited)  # Legacy normalization loses this semantic change.
    prefix = boundary.read_bytes() + b"\n"
    boundary.write_bytes(prefix + original)
    freeze_checks(repo)
    pins, reviewed = state.contract_pins(repo, ITEM), state.review_pins(repo, ITEM)
    approval = approve(repo, store)
    boundary.write_bytes(prefix + edited)

    changed = state.contract_pins(repo, ITEM)
    assert changed != pins and state.review_pins(repo, ITEM) != reviewed
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*changed) is None
        with pytest.raises(ValueError, match="stale Bend contract pins"):
            begin(lease, approval, verdict(repo))
    with pytest.raises(ValueError, match="stale"):
        grant(repo, store, native_sha256=pins[0], spec_sha256=pins[1])
    assert approve(repo, store).epoch != approval.epoch


def test_native_repair_loop_uses_the_protected_spec_pin_not_the_legacy_marker(paths, monkeypatch):
    from types import SimpleNamespace
    from ontofactory.lifecycle import bend_workflow as workflow

    repo, store = paths
    approval = approve(repo, store)
    assert approval.spec_sha256 != spec_dir_hash(repo / "specs/SALE")
    runner = SimpleNamespace(
        repo=repo, config=SimpleNamespace(pdd=SimpleNamespace(specs_dir="specs")),
        _git=lambda *args: HEAD,
        _check_frozen=lambda *args: pytest.fail("native approval compared to a legacy marker"),
    )
    item = SimpleNamespace(id=ITEM, metrics={"bend_epoch": approval.epoch})
    monkeypatch.setattr(workflow, "assert_current_issue", lambda *args: None)
    monkeypatch.setattr(workflow, "CPU_IMAGE", "sha256:" + IMAGE)
    monkeypatch.setattr(workflow, "check_bend", lambda *args, **kwargs: verdict(repo))
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        checked, checkpoint = workflow.check_and_repair(runner, item, lease)
        assert checked.evidence.outcome == BendOutcome.KERNEL_ACCEPTED
        assert checkpoint.record_sha256 and checkpoint.status == "kernel-accepted"


def test_development_schema_migration_never_invents_a_review_or_free_attempt(paths):
    repo, store = paths
    a = approve(repo, store)
    pins = state.contract_pins(repo, ITEM)
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        lease.consume_repair(a)
    # Reconstruct the unversioned schema exactly as it existed before review binding.
    with closing(sqlite3.connect(next(store.glob("*.sqlite3")))) as db:
        db.executescript("BEGIN; DROP TABLE plan; ALTER TABLE checkpoint DROP COLUMN application; "
                         "DROP TABLE evidence; ALTER TABLE checkpoint DROP COLUMN implemented; "
                         "PRAGMA user_version=0; COMMIT;")
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        assert lease.approval(*pins) is None
    with pytest.raises(ValueError, match="review"):
        grant(repo, store)
    review(repo, store)
    assert grant(repo, store, max_repairs=100) == a
    with state.item_lease(repo, ITEM, state_dir=store) as lease:
        cp = lease.checkpoint(a)
        assert cp.implementation_reserved and cp.repairs_used == 1
        assert lease.reserve_implementation(a) == 2
        with pytest.raises(state.RepairLimitReached):
            lease.consume_repair(a)
