"""Publish and authenticate readable receipts. Only the independent gate writes verification evidence."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path

from ..pdd.bend_app_snapshot import GitInputs
from ..pdd.bend_manifest import _checked_path, load_manifest, requires_bend
from . import bend_gate, bend_state
from .checkout_lease import checkout_lease
from .integrity import _commit


def _encoded(receipt):
    from ..pdd.bend_report import render_receipt

    return {"receipt.md": (render_receipt(receipt).rstrip("\n") + "\n").encode(),
            "receipt.json": (json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()}


def _committed_file(repo, commit, path):
    meta = bend_state._tree(repo, commit, path).get(path.encode())
    if meta and meta[:2] == [b"100644", b"blob"]:
        return bend_state._read_git(repo, "cat-file", "blob", meta[2].decode())
    return None


def _current(repo, config, item, lease):
    from ..pdd.bend_report import make_receipt
    from .runner import PddProver

    if not requires_bend(repo, config.pdd, item):
        raise ValueError("item is not enrolled for Bend")
    m = load_manifest(repo, config.pdd.specs_dir, item)
    a = lease.approval(*bend_state.contract_pins(repo, item, config.pdd.specs_dir))
    if not a:
        raise ValueError("a matching reviewed Bend law approval is required")
    gate = lease.application(a)
    pin = lease.checkpoint(a).application_sha256
    inputs = lease.archived_inputs(pin) if gate else None
    if not inputs or inputs[0] != gate or inputs[2] != config.pdd.specs_dir:
        raise ValueError(f"unverified application: no current complete Bend evidence "
                         f"(last kernel status: {lease.checkpoint(a).status}); run prove for this candidate")
    bend_gate.require_clean(repo, m.spec)
    head = bend_gate.head_commit(repo)
    if (gate["base"] != bend_gate.base_commit(repo, config, head)
            or gate["toolchain_sha256"] != bend_gate.CPU_IMAGE[7:] or gate["python_image"] != bend_gate.test_image()
            or not bend_gate.matches_profile(gate, bend_gate.application_profile(repo, config, item))
            or any(config.mode(k) != v["mode"] for k, v in gate["rules"].items())
            or PddProver(repo, card_approvers=config.approval.card_approvers).validate_cards(repo / m.spec)):
        raise ValueError("current Bend approval, test policy or toolchain differs from the accepted gate")
    latest = make_receipt(m, gate, inputs[1], pin)
    if head == gate["revision"]:
        # CI may independently recheck the *receipt commit*. Keep the original tested revision on display
        # only if the new successful check confirms every result, including the exact executable bytes.
        raw = _committed_file(repo, head, m.spec + "/receipt.json")
        if raw is not None:
            try:
                saved = json.loads(raw)
                previous = bend_state._digest(saved.get("gate_sha256")) if isinstance(saved, dict) else None
            except (ValueError, RecursionError):
                previous = None
            old = lease.archived_inputs(previous) if previous and lease.has_publication(previous, head) else None
            if (old and old[2] == inputs[2]
                    and dict(old[0], revision=head, kernel_sha256=gate["kernel_sha256"]) == gate):
                receipt = make_receipt(m, old[0], old[1], previous)
                views = _encoded(receipt)
                # An old v2 publication can replay, but must not keep obsolete prose on a fresh recheck.
                if (raw == views["receipt.json"]
                        and _committed_file(repo, head, m.spec + "/receipt.md") == views["receipt.md"]):
                    return m, receipt
    return m, latest


def _matches(path, expected):
    if not path.exists():
        return False
    with path.open("rb") as stream:
        return stream.read(2*len(expected) + 1).replace(b"\r\n", b"\n") == expected


def _files(repo, manifest, receipt):
    return [(_checked_path(repo, f"{manifest.spec}/{name}", must_exist=False), data)
            for name, data in _encoded(receipt).items()]


def publish(repo, config, item, lease):
    """Write only views of a currently accepted result; never run code, approve laws or mint a gate."""
    manifest, receipt = _current(repo, config, item, lease)
    for path, data in _files(repo, manifest, receipt):
        if _matches(path, data):
            continue
        fd, tmp = tempfile.mkstemp(prefix=".receipt-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    return receipt


def direct_receipt(repo, config, item, *, method="auto"):
    with checkout_lease(repo):
        # Report malformed/missing specs even for a checkout that has never been verified.
        bend_state.contract_pins(repo, item, config.pdd.specs_dir)
        try:
            with bend_state.evidence_reader(repo, item) as reader:
                if method != "auto":
                    raise ValueError("Bend requires the independent kernel and all boundary tests; no overrides")
                return publish(repo, config, item, reader)
        except FileNotFoundError as exc:
            raise ValueError("a matching reviewed Bend law approval is required") from exc


def record_publication(repo, config, item, lease, receipt, commit):
    """Only the lifecycle host records this after committing the two generated files."""
    m, current = _current(repo, config, item, lease)
    if current != receipt:
        raise ValueError("Bend receipt changed before publication")
    gate = receipt["gate"]
    parents = bend_state._read_git(repo, "rev-list", "--parents", "-n", "1", _commit(commit)).decode().split()
    if (parents != [commit, gate["revision"]]
            or bend_gate.content_digest(repo, commit, m.spec) != gate["content_sha256"]):
        raise ValueError("Bend publication must be a receipt-only child of the tested commit")
    for name, data in _encoded(receipt).items():
        path = m.spec + "/" + name
        if _committed_file(repo, commit, path) != data:
            raise ValueError("committed Bend receipt differs from the accepted result")
    approval = lease.approval(gate["approval_sha256"], gate["spec_sha256"])
    lease.remember_publication(approval, receipt["gate_sha256"], commit)


def _authenticated_on_lease(repo, config, item, lease):
    manifest, receipt = _current(repo, config, item, lease)
    if all(_matches(p, data) for p, data in _files(repo, manifest, receipt)):
        return receipt
    return None


def authenticated_receipt(repo, config, item):
    """Current ontology/consumer evidence. A copied, unverified, or busy checkout cannot promote a claim."""
    try:
        with bend_state.evidence_reader(repo, item) as reader:
            return _authenticated_on_lease(repo, config, item, reader)
    except (ValueError, OSError, sqlite3.Error):
        return None


def historical_receipt(repo, item, gate_sha256, receipt_commit):
    """Check protected records and Git blobs, not today's checkout. No checker, agents or remote calls."""
    from ..pdd.bend_report import make_receipt, matches_original_v2_markdown

    try:
        _commit(receipt_commit)
        with bend_state.evidence_reader(repo, item) as reader:
            if not reader.has_publication(gate_sha256, receipt_commit):
                return None
            archived = reader.archived_inputs(gate_sha256)
            if not archived:
                return None
            gate, kernel, specs = archived
            tested, spec = _commit(gate["revision"]), f"{specs}/{item}"
            with tempfile.TemporaryDirectory(prefix="ontofactory-bend-history-") as tmp:
                work = Path(tmp)
                git = GitInputs(repo.resolve(), work, time.monotonic() + 60)
                parents = git.git("rev-list", "--parents", "-n", "1", receipt_commit).decode().split()
                if parents != [receipt_commit, tested] or any(
                        bend_gate.content_digest(repo, rev, spec) != gate["content_sha256"]
                        for rev in (tested, receipt_commit)):
                    return None
                tree = git.tree(tested)
                # Discover declarations only from immutable spec files, then use the exact approved/candidate bytes.
                spec_files = [p for p in tree if p.startswith(spec + "/") and
                              p not in {spec + "/receipt.json", spec + "/receipt.md"}]
                git.stage(tree, spec_files, work / "spec")
                m = load_manifest(work / "spec", specs, item)
                git.stage(tree, dict.fromkeys((*spec_files, *m.approved_files, *m.candidate_files)), work / "tested")
                if (bend_state.contract_pins(work / "tested", item, specs) !=
                        (gate["approval_sha256"], gate["spec_sha256"])
                        or m.candidate_digest(work / "tested") != gate["snapshot_sha256"]):
                    return None
                receipt = make_receipt(m, gate, kernel, gate_sha256)
                output = git.tree(receipt_commit)
                for name, data in _encoded(receipt).items():
                    path = spec + "/" + name
                    if path not in output or output[path][0] != b"100644":
                        return None
                    blob = git.blob(output, path)
                    if blob != data and not (name == "receipt.md" and matches_original_v2_markdown(receipt, blob)):
                        return None
                return receipt
    except (ValueError, OSError, sqlite3.Error, RuntimeError):
        return None
