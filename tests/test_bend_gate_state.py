"""Host ledger tests. Git stores inert fixture bytes; no fixture code or application checks run."""
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest

from ontofactory.config import CHECK_RULES
from ontofactory.lifecycle import bend_state as state
from ontofactory.pdd.bend_evidence import BendOutcome
from ontofactory.pdd.bend_manifest import load_manifest
from test_bend_state import IMAGE, ITEM, approve, begin, paths, verdict
from test_pdd_bend import git


def oid(repo, name):
    return git(repo, "rev-parse", name).decode().strip()


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def candidate(paths):
    repo, store = paths
    git(repo, "init", "-q")
    git(repo, "add", "README.md")
    git(repo, "commit", "-qm", "base")
    base = oid(repo, "HEAD")
    git(repo, "add", "app", "specs", "proofs", "tests", "bridge.py")
    git(repo, "commit", "-qm", "candidate")
    head = oid(repo, "HEAD")
    approval = approve(repo, store)
    m = load_manifest(repo, "specs", ITEM)
    check = verdict(repo, revision=head)
    boundary = sorted({t for _, tests in m.boundary_tests for t in tests})
    gate = dict(version=1, item=ITEM, epoch=approval.epoch, revision=head, base=base,
                content_sha256=state.application_content_sha256(repo, ITEM, revision=head),
                approval_sha256=approval.native_sha256, spec_sha256=approval.spec_sha256,
                snapshot_sha256=m.candidate_digest(repo), kernel_sha256=digest(check.evidence.to_bytes()),
                toolchain_sha256=IMAGE, python_image="sha256:" + "2" * 64, entry="app/main.bend",
                binary_sha256="3" * 64, boundary=boundary, suite="18 passed", fail_to_pass=boundary[0],
                rules={rule: {"mode": "shadow", "findings": []} for rule in CHECK_RULES})
    return repo, store, approval, check, gate


def kernel(lease, a, check, revision):
    begin(lease, a, check, revision)
    return lease.finish_check(a, check)


def test_distinct_gate_and_read_only_historical_provenance(candidate):
    repo, store, a, check, gate = candidate
    head = gate["revision"]
    with state.item_lease(repo, ITEM, store) as lease:
        assert lease.application(a) is lease.kernel_evidence(a) is None
        assert lease.provenance("0" * 64) is None
        cp = kernel(lease, a, check, head)
        assert cp.application_sha256 is None and lease.application(a) is None
        assert lease.kernel_evidence(a) == check.evidence.to_bytes()
        gate["rules"]["B1"]["findings"] = ["fixture only"]
        lease.record_application(a, revision=head, gate=gate)
        pin = lease.checkpoint(a).application_sha256
        assert pin == digest(json.dumps(gate, sort_keys=True, separators=(",", ":")).encode())
        assert lease.application(a) == gate
        assert lease.provenance(pin) == (gate, check.evidence.to_bytes())
    with state.item_lease(repo, ITEM, store) as lease:
        with pytest.raises(ValueError):  # a receipt, even byte-identical, cannot publish a new run
            lease.record_application(a, revision=head, gate=gate)
        lease.invalidate_application(a)  # early CLI rejection or crash, no new kernel call
    with state.item_lease(repo, ITEM, store) as lease:
        assert lease.application(a) is None
        assert lease.kernel_evidence(a) == check.evidence.to_bytes()
        assert lease.provenance(pin) == (gate, check.evidence.to_bytes())
        assert lease.provenance(cp.record_sha256) is None  # kernel evidence is not a gate


def test_rejected_application_fields_never_publish(candidate):
    repo, store, a, check, g = candidate
    bad = {"version": [True, 2], "item": ["OTHER"], "epoch": ["fake"],
           "revision": [g["base"]], "base": ["not-a-commit", g["revision"], "f" * 40],
           "content_sha256": ["0" * 64], "approval_sha256": ["0" * 64], "spec_sha256": ["0" * 64],
           "snapshot_sha256": ["0" * 64], "kernel_sha256": ["0" * 64], "toolchain_sha256": ["0" * 64],
           "python_image": ["latest", IMAGE], "entry": ["app/policy.bend"], "binary_sha256": ["bad"],
           "boundary": [[], g["boundary"] + [g["boundary"][0]]], "suite": ["   "],
           "fail_to_pass": [" ", "not-a-nodeid", "tests/test_bridge.py::test_absent"],
           "rules": [None, {"score": float("nan")}, {**g["rules"], "B1": {"mode": "block", "findings": ["violation"]}},
                     {**g["rules"], "B1": {"mode": "unknown", "findings": []}}],
           "unexpected": ["ignored?"]}
    with state.item_lease(repo, ITEM, store) as lease:
        for field, values in bad.items():
            for value in values:
                kernel(lease, a, check, g["revision"])
                with pytest.raises(ValueError):
                    lease.record_application(a, revision=g["revision"], gate={**g, field: value})
                assert lease.application(a) is None and lease.checkpoint(a).application_sha256 is None
        kernel(lease, a, check, g["revision"])
        with pytest.raises(ValueError):
            lease.record_application(a, revision=g["base"], gate=g)


@pytest.mark.parametrize("missing", ["suite", "rule"])
def test_incomplete_application_report_cannot_become_a_host_pass(candidate, missing):
    repo, store, a, check, g = candidate
    if missing == "suite":
        g["suite"] = "0 passed"
    else:
        del g["rules"]["B1"]
    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        with pytest.raises(ValueError, match="application"):
            lease.record_application(a, revision=g["revision"], gate=g)
        assert lease.application(a) is None


@pytest.mark.parametrize("event", ["begin", "bad-begin", "failed-kernel", "failed-application",
                                   "reserve", "repair", "denied-repair", "review"])
def test_rerun_or_authoring_cannot_reuse_old_application(candidate, event):
    repo, store, a, check, g = candidate
    with state.item_lease(repo, ITEM, store) as lease:
        if event == "denied-repair":
            for _ in range(a.max_repairs):
                lease.consume_repair(a)
        kernel(lease, a, check, g["revision"])
        lease.record_application(a, revision=g["revision"], gate=g)
        if event == "begin":
            begin(lease, a, check, g["revision"])
        elif event == "bad-begin":
            with pytest.raises(ValueError):
                begin(lease, a, check, "HEAD")
        elif event == "failed-kernel":
            kernel(lease, a, verdict(repo, BendOutcome.TIMEOUT, g["revision"]), g["revision"])
        elif event == "failed-application":
            kernel(lease, a, check, g["revision"])
            with pytest.raises(ValueError):
                lease.record_application(a, revision=g["revision"], gate={**g, "boundary": []})
        elif event == "reserve":
            lease.reserve_implementation(a)
        elif event == "repair":
            lease.consume_repair(a)
        elif event == "denied-repair":
            with pytest.raises(state.RepairLimitReached):
                lease.consume_repair(a)
        else:
            lease.invalidate_review()
        assert lease.application(a) is None
    with state.item_lease(repo, ITEM, store) as lease:
        assert lease.application(a) is None


def test_only_two_exact_receipt_outputs_are_transparent(candidate):
    repo, store, a, check, g = candidate
    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        lease.record_application(a, revision=g["revision"], gate=g)
        for path in ["specs/SALE/receipt.md", "specs/SALE/receipt.json", "nested/receipt.json",
                     "specs/OTHER/receipt.md", "specs/SALE/approved.sha256", "tool.py"]:
            file = repo / path
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_bytes(b"fixture")
            git(repo, "add", "--", path)
            git(repo, "commit", "-qm", path)
            fresh = path in {"specs/SALE/receipt.md", "specs/SALE/receipt.json"}
            assert (state.application_content_sha256(repo, ITEM, revision=oid(repo, "HEAD"))
                    == g["content_sha256"]) is fresh
            assert lease.application(a) == (g if fresh else None)
            if not fresh:  # each lookalike is independently tested against the accepted candidate
                git(repo, "revert", "--no-edit", "HEAD")


def test_receipt_only_parent_directories_are_not_new_candidate_content(candidate):
    repo, _, _, _, g = candidate
    before = state.application_content_sha256(repo, ITEM, revision=g["base"])
    git(repo, "checkout", "-q", "--detach", g["base"])
    receipts = repo / "specs" / ITEM
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / "receipt.json").write_bytes(b"{}")
    git(repo, "add", "specs/SALE/receipt.json")
    git(repo, "commit", "-qm", "receipt only")
    assert state.application_content_sha256(repo, ITEM, revision=oid(repo, "HEAD")) == before


@pytest.mark.parametrize("kind", ["kernel", "application"])
def test_pinned_payload_bytes_are_checked_on_every_read(candidate, kind):
    repo, store, a, check, g = candidate
    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        lease.record_application(a, revision=g["revision"], gate=g)
        pin = lease.checkpoint(a).application_sha256
    with closing(sqlite3.connect(next(store.glob("*.sqlite3")))) as db, db:
        db.execute("UPDATE evidence SET payload=? WHERE kind=?", (b"{}", kind))
    with state.item_lease(repo, ITEM, store) as lease:
        assert lease.provenance(pin) is lease.application(a) is None
        assert (lease.kernel_evidence(a) is None) == (kind == "kernel")


@pytest.mark.parametrize("field", ["subject", "entrypoint", "required_laws"])
def test_cannot_pin_kernel_for_another_manifest_identity(candidate, field):
    repo, store, a, check, g = candidate
    value = {"subject": "app/different.bend", "entrypoint": "different", "required_laws": ("other",)}[field]
    ev = replace(check.evidence, identity=replace(check.evidence.identity, **{field: value}),
                 **({"accepted_laws": value} if field == "required_laws" else {}))
    with state.item_lease(repo, ITEM, store) as lease:
        with pytest.raises(ValueError):
            kernel(lease, a, replace(check, evidence=ev), g["revision"])
        assert lease.kernel_evidence(a) is lease.application(a) is None


@pytest.mark.parametrize("file", ["specs/SALE/decision-cards.md", "proofs/SALE/PROOF.bend"])
def test_current_approval_and_snapshot_must_match_the_immutable_tested_commit(candidate, file):
    repo, store, _, _, g = candidate
    (repo / file).write_bytes(b"## D1: Different?\nAnswer: Yes\nApproved by: User\n")
    a = approve(repo, store)
    check = verdict(repo, revision=g["revision"])
    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        with pytest.raises(ValueError):
            lease.record_application(a, revision=g["revision"], gate={**g, "epoch": a.epoch,
                                     "snapshot_sha256": check.evidence.identity.snapshot_sha256,
                                     "spec_sha256": a.spec_sha256, "kernel_sha256": digest(check.evidence.to_bytes())})
        assert lease.application(a) is None


def test_stale_head_cannot_publish_even_when_content_matches(candidate):
    repo, store, a, check, g = candidate
    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        git(repo, "commit", "--allow-empty", "-qm", "new HEAD during checks")
        with pytest.raises(ValueError, match="HEAD"):
            lease.record_application(a, revision=g["revision"], gate=g)
        assert lease.application(a) is None


def test_unknown_epoch_or_changed_live_input_does_not_obscure_historical_provenance(candidate):
    repo, store, a, check, g = candidate
    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        lease.record_application(a, revision=g["revision"], gate=g)
        pin = lease.checkpoint(a).application_sha256
    with state.item_lease(repo, ITEM, store) as lease:
        lease._db.execute("PRAGMA query_only=ON")  # both freshness and historical lookup are read-only
        assert lease.application(a) == g
        for stale in (None, replace(a, epoch="wrong")):
            assert lease.application(stale) is lease.kernel_evidence(stale) is None
        (repo / "app/main.bend").write_bytes(b"edited")
        assert lease.application(a) is lease.kernel_evidence(a) is None
        assert lease.provenance(pin) == (g, check.evidence.to_bytes())


def test_two_processes_cannot_replace_the_host_gate(candidate):
    repo, store, a, check, g = candidate
    child = """
import json, sys
from ontofactory.lifecycle.bend_state import item_lease, contract_pins
repo, store, item, data = sys.argv[1:]
g = json.loads(data)
try:
    with item_lease(repo, item, state_dir=store) as lease:
        a = lease.approval(*contract_pins(repo, item))
        lease.record_application(a, revision=g['revision'], gate=g)
except (TimeoutError, ValueError) as exc:
    print(type(exc).__name__)
"""

    def competing():
        return subprocess.check_output([sys.executable, "-B", "-c", child, str(repo), str(store), ITEM,
                                        json.dumps({**g, "suite": "19 passed"})], text=True,
                                       timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).strip()

    with state.item_lease(repo, ITEM, store) as lease:
        kernel(lease, a, check, g["revision"])
        lease.record_application(a, revision=g["revision"], gate=g)
        assert competing() == "TimeoutError"
    assert competing() == "ValueError"
    with state.item_lease(repo, ITEM, store) as lease:
        assert lease.application(a) == g


def test_v1_store_keeps_approval_and_budget_but_cannot_invent_evidence(candidate):
    repo, store, a, check, g = candidate
    with state.item_lease(repo, ITEM, store) as lease:
        lease.reserve_implementation(a)
        lease.consume_repair(a)
        kernel(lease, a, check, g["revision"])
    with closing(sqlite3.connect(next(store.glob("*.sqlite3")))) as db:
        db.executescript("BEGIN; ALTER TABLE checkpoint DROP COLUMN application; DROP TABLE evidence; "
                         "PRAGMA user_version=1; COMMIT;")
    with state.item_lease(repo, ITEM, store) as lease:
        assert lease.approval(*state.contract_pins(repo, ITEM)) == a
        cp = lease.checkpoint(a)
        assert cp.repairs_used == 1 and cp.implementation_reserved
        assert cp.record_sha256 is cp.application_sha256 is None
        assert lease.kernel_evidence(a) is lease.application(a) is None
        kernel(lease, a, check, g["revision"])
        lease.record_application(a, revision=g["revision"], gate=g)
        assert lease.application(a) == g
