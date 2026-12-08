import hashlib
import json
import subprocess

import pytest

from ontofactory.pdd.bend import check_bend as check_commit
from ontofactory.pdd.bend_cell import CellResult
from ontofactory.pdd.bend_evidence import BendOutcome
from ontofactory.pdd.bend_manifest import load_manifest
from test_bend_manifest import ITEM, LAW, PROOF, SUBJECT, snapshot


IMAGE = "sha256:" + "1" * 64


def git(root, *args):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=",
                                    "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                    "-C", str(root), *args], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def check_bend(root, m, **kwargs):
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Fixture")
    return check_commit(root, m, revision=git(root, "rev-parse", "HEAD").decode().strip(), **kwargs)


@pytest.mark.parametrize(("exitcode", "stdout", "stderr", "outcome"), [
    (0, b"ALL PROOFS CHECK\n", b"", BendOutcome.KERNEL_ACCEPTED),
    (0, b"ALL PROOFS CHECK\r\n", b"", BendOutcome.KERNEL_ACCEPTED),
    (1, b"ALL PROOFS CHECK\n", b"", BendOutcome.PROTOCOL_ERROR),
    (0, b"", b"ALL PROOFS CHECK", BendOutcome.PROTOCOL_ERROR),
    (0, b"ALL PROOFS CHECK\nUse --verdict for mathematical validity.\n", b"", BendOutcome.PROTOCOL_ERROR),
    (0, b"ALL PROOFS CHECK\n", b"unexpected", BendOutcome.PROTOCOL_ERROR),
    (1, b"", b"SOME PROOFS FAIL\nbad proof\n", BendOutcome.INVALID_OR_INCOMPLETE),
    (1, b"", b"SOME PROOFS FAIL\nBendTT infrastructure: in a rejected input\n", BendOutcome.INVALID_OR_INCOMPLETE),
    (1, b"", b"Error: BendTT infrastructure: kernel unavailable\n", BendOutcome.UNAVAILABLE),
])
def test_only_independent_kernel_result_can_accept(snapshot, exitcode, stdout, stderr, outcome):
    root, _ = snapshot
    m = load_manifest(root, "custom/specs", ITEM)
    calls = []

    def cell(work, image, action):
        assert image == IMAGE
        assert work != root and not (work / ".git").exists()
        assert (work / SUBJECT).read_bytes() == (root / SUBJECT).read_bytes()
        inputs = json.loads((work / "verify-input.json").read_bytes())
        assert inputs["laws"] == LAW and inputs["proof"] == PROOF
        assert LAW in (work / "CHECK.bend").read_text() and PROOF in (work / "CHECK.bend").read_text()
        calls.append(action)
        if action == "inspect":
            return CellResult(returncode=0, stdout=b'{"version":1,"laws":["threshold"]}\n', stderr=b"", error=None)
        return CellResult(returncode=exitcode, stdout=stdout, stderr=stderr, error=None)

    result = check_bend(root, m, expected_approval=m.approval_digest(root), image=IMAGE, cell=cell)
    assert calls == ["inspect", "verdict"]
    assert result.evidence.outcome == outcome
    assert result.evidence.accepted_laws == (("threshold",) if outcome is BendOutcome.KERNEL_ACCEPTED else ())
    assert result.evidence.identity.snapshot_sha256 == m.candidate_digest(root)
    assert result.evidence.diagnostics_sha256 == hashlib.sha256(result.diagnostics).hexdigest()


@pytest.mark.parametrize("error,outcome", [("unavailable", BendOutcome.UNAVAILABLE),
                                          ("timeout", BendOutcome.TIMEOUT), ("cancelled", BendOutcome.CANCELLED),
                                          ("protocol-error", BendOutcome.PROTOCOL_ERROR)])
def test_failed_inspection_cannot_advance(snapshot, error, outcome):
    root, _ = snapshot
    m = load_manifest(root, "custom/specs", ITEM)
    def cell(work, image, action):
        assert action == "inspect"
        return CellResult(returncode=None, stdout=b"", stderr=b"", error=error)
    assert check_bend(root, m, expected_approval=m.approval_digest(root),
                      image=IMAGE, cell=cell).evidence.outcome == outcome


def test_stale_approval_does_not_launch_checker(snapshot):
    root, _ = snapshot
    m = load_manifest(root, "custom/specs", ITEM)
    result = check_bend(root, m, expected_approval="e" * 64, image=IMAGE, cell=lambda *a: pytest.fail("launched"))
    assert result.evidence.outcome == BendOutcome.STALE


@pytest.mark.parametrize("reply", [b'{"version":1,"laws":[]}\n', b'{"version":1,"laws":["other"]}\n',
                                    b'{"version":1,"laws":["threshold","extra"]}\n'])
def test_incomplete_or_unexpected_law_inventory_stops_before_verdict(snapshot, reply):
    root, _ = snapshot
    m = load_manifest(root, "custom/specs", ITEM)
    def cell(work, image, action):
        assert action == "inspect"
        return CellResult(returncode=0, stdout=reply, stderr=b"", error=None)
    assert check_bend(root, m, expected_approval=m.approval_digest(root),
                      image=IMAGE, cell=cell).evidence.outcome == BendOutcome.PROTOCOL_ERROR


@pytest.mark.parametrize("rel", [SUBJECT, LAW, PROOF])
def test_record_never_accepts_a_different_head(snapshot, rel):
    root, _ = snapshot
    m = load_manifest(root, "custom/specs", ITEM)
    def cell(work, image, action):
        if action == "inspect":
            (root / rel).unlink()
            git(root, "add", "-u")
            git(root, "commit", "-qm", "Different candidate")
            return CellResult(returncode=0, stdout=b'{"version":1,"laws":["threshold"]}\n', stderr=b"", error=None)
        assert (work / rel).is_file()
        return CellResult(returncode=0, stdout=b"ALL PROOFS CHECK\n", stderr=b"", error=None)
    result = check_bend(root, m, expected_approval=m.approval_digest(root), image=IMAGE, cell=cell)
    assert result.evidence.outcome == BendOutcome.STALE and not result.evidence.accepted_laws


@pytest.mark.parametrize("untrusted", ["latest", "bend:2", "sha256:" + "A" * 64, "sha256:abc"])
def test_image_must_be_an_immutable_pin(snapshot, untrusted):
    root, _ = snapshot
    m = load_manifest(root, "custom/specs", ITEM)
    with pytest.raises(ValueError, match="SHA256"):
        check_bend(root, m, expected_approval=m.approval_digest(root), image=untrusted,
                   cell=lambda *a: pytest.fail("launched"))


def test_snapshot_is_raw_git_content_not_dirty_checkout_or_export_filters(snapshot):
    root, _ = snapshot
    (root / ".gitattributes").write_text("*.bend export-ignore\n")
    (root / LAW).write_bytes(b"approved raw bytes\n")
    m = load_manifest(root, "custom/specs", ITEM)
    pin = m.approval_digest(root)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Selected candidate")
    revision = git(root, "rev-parse", "HEAD").decode().strip()
    (root / LAW).write_bytes(b"uncommitted, not part of this verification\n")
    def cell(work, image, action):
        assert (work / LAW).read_bytes() == b"approved raw bytes\n"
        msg = b'{"version":1,"laws":["threshold"]}\n' if action == "inspect" else b"ALL PROOFS CHECK\n"
        return CellResult(returncode=0, stdout=msg, stderr=b"", error=None)
    result = check_commit(root, m, revision=revision, expected_approval=pin, image=IMAGE, cell=cell)
    assert result.evidence.outcome == BendOutcome.KERNEL_ACCEPTED
    assert json.loads(result.diagnostics)[0]["commit"] == revision
