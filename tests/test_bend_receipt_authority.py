"""Published native receipts are views of host evidence, never authority in their own right."""
import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from ontofactory.config import CHECK_RULES, from_dict
from ontofactory.lifecycle import bend_gate, bend_state
from ontofactory.pdd.bend_manifest import load_manifest
from test_bend_gate_state import digest, oid
from test_bend_state import ITEM, approve, paths, verdict
from test_pdd_bend import git


@pytest.fixture
def checked(paths, monkeypatch):
    repo, home = paths
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("ONTOFACTORY_BEND_BASE", raising=False)
    monkeypatch.delenv("ONTOFACTORY_BEND_PYTHON_IMAGE", raising=False)
    spec = repo / "specs" / ITEM
    (spec / "decision-cards.md").write_text("## D1: Apply this policy?\n\nAnswer: Yes\nApproved by: fixture\n")
    git(repo, "init", "-qb", "main")
    git(repo, "add", "README.md")
    git(repo, "commit", "-qm", "base")
    base = oid(repo, "HEAD")
    git(repo, "checkout", "-qb", "factory/SALE")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "candidate")
    rev = oid(repo, "HEAD")
    config = from_dict({"pdd": {"bend_items": [ITEM]}})
    a = approve(repo, None)
    m = load_manifest(repo, "specs", ITEM)
    check = verdict(repo, revision=rev)
    identity = replace(check.evidence.identity, toolchain_sha256=bend_gate.CPU_IMAGE[7:])
    check = replace(check, evidence=replace(check.evidence, identity=identity))
    nodes = sorted({t for _, tests in m.boundary_tests for t in tests})
    g = dict(version=1, item=ITEM, epoch=a.epoch, revision=rev, base=base,
             content_sha256=bend_gate.content_digest(repo, rev, m.spec), approval_sha256=a.native_sha256,
             spec_sha256=a.spec_sha256, snapshot_sha256=m.candidate_digest(repo), toolchain_sha256=identity.toolchain_sha256,
             python_image=bend_gate.test_image(), entry="app/main.bend", kernel_sha256=digest(check.evidence.to_bytes()),
             binary_sha256="3"*64, boundary=nodes, suite="18 passed", fail_to_pass=nodes[0],
             rules={rule: {"mode": config.mode(rule), "findings": []} for rule in CHECK_RULES})
    with bend_state.item_lease(repo, ITEM) as lease:
        lease.begin_check(a, revision=rev, snapshot_sha256=m.candidate_digest(repo),
                          toolchain_sha256=identity.toolchain_sha256)
        lease.finish_check(a, check)
        lease.record_application(a, revision=rev, gate=g)
        pin = lease.checkpoint(a).application_sha256
    return repo, config, a, g, pin, home


def publish(checked):
    from ontofactory.lifecycle import bend_receipt
    repo, config, _, g, pin, _ = checked
    spec = repo / "specs" / ITEM
    receipt = bend_receipt.direct_receipt(repo, config, ITEM)
    assert receipt["gate_sha256"] == pin and receipt["gate"]["revision"] == g["revision"]
    assert receipt == json.loads((spec / "receipt.json").read_bytes())
    assert "private-fixture-marker" not in (spec / "receipt.md").read_text(encoding="utf-8")
    assert bend_receipt.authenticated_receipt(repo, config, ITEM) == receipt
    git(repo, "add", "specs/SALE/receipt.md", "specs/SALE/receipt.json")
    git(repo, "commit", "-qm", "Receipt only")
    commit = oid(repo, "HEAD")
    assert bend_receipt.historical_receipt(repo, ITEM, pin, commit) is None  # not yet an issued host decision
    with bend_state.item_lease(repo, ITEM) as writer:
        bend_receipt.record_publication(repo, config, ITEM, writer, receipt, commit)
    return receipt, commit


def test_native_receipt_is_repeatable_and_history_is_not_fresh_evidence(checked, monkeypatch):
    from ontofactory.lifecycle import bend_receipt
    repo, config, a, gate, pin, _ = checked
    monkeypatch.setattr(bend_gate, "check_bend", lambda *a, **k: pytest.fail("render/replay ran the kernel"))
    receipt, archived = publish(checked)
    assert gate["revision"] != archived
    assert bend_receipt.direct_receipt(repo, config, ITEM) == receipt
    assert git(repo, "status", "--porcelain") == b""
    assert bend_receipt.historical_receipt(repo, ITEM, pin, archived) == receipt
    assert bend_receipt.historical_receipt(repo, ITEM, pin, gate["revision"]) is None
    with bend_state.item_lease(repo, ITEM) as lease:
        assert lease.checkpoint(a).application_sha256 == pin
    (repo / "bridge.py").write_text("uncommitted change\n")
    assert bend_receipt.authenticated_receipt(repo, config, ITEM) is None
    assert bend_receipt.historical_receipt(repo, ITEM, pin, archived) == receipt
    git(repo, "add", "bridge.py")
    git(repo, "commit", "-qm", "Different program")
    assert bend_receipt.historical_receipt(repo, ITEM, pin, oid(repo, "HEAD")) is None
    assert bend_receipt.authenticated_receipt(repo, config, ITEM) is None


@pytest.mark.parametrize("damage", ["json-version", "json-kernel", "markdown", "diagnostics", "rule-policy"])
def test_cannot_promote_changed_presentation_missing_evidence_or_stale_policy(checked, damage):
    from ontofactory.lifecycle import bend_receipt
    repo, config, _, _, pin, home = checked
    receipt, archived = publish(checked)
    spec = repo / "specs" / ITEM
    if damage.startswith("json-"):
        if damage == "json-version":
            receipt["schema"] = "ontofactory.bend-receipt/v999"
        else:
            receipt["kernel"]["outcome"] = "unavailable"
        (spec / "receipt.json").write_text(json.dumps(receipt))
    elif damage == "markdown":
        (spec / "receipt.md").write_text("Python was mathematically proved.")
    elif damage == "diagnostics":
        db = next((home / ".ontofactory/bend-state").glob("*.sqlite3"))
        with closing(sqlite3.connect(db)) as conn, conn:
            assert conn.execute("DELETE FROM evidence WHERE kind='diagnostics'").rowcount == 1
        assert bend_receipt.historical_receipt(repo, ITEM, pin, archived) is None
    else:
        config.rules["B1"] = "block"
    assert bend_receipt.authenticated_receipt(repo, config, ITEM) is None


def test_reading_unknown_native_history_does_not_create_an_operator_store(tmp_path, monkeypatch):
    from ontofactory.lifecycle import bend_receipt
    repo, home = tmp_path / "copy", tmp_path / "operator"
    repo.mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert bend_receipt.historical_receipt(repo, ITEM, "1"*64, "a"*40) is None
    assert not (home / ".ontofactory").exists()


def test_operator_can_resolve_the_diagnostics_reference_without_rerunning_a_check(checked, capsysbinary):
    from ontofactory import cli
    repo, _, _, _, _, _ = checked
    receipt, _ = publish(checked)
    pin = receipt["kernel"]["diagnostics_sha256"]
    args = ["receipt", "SALE", "--repo", str(repo), "--diagnostics"]
    assert cli.main([*args, pin]) == 0
    raw = capsysbinary.readouterr().out
    assert digest(raw) == pin and json.loads(raw)[0] == {"commit": receipt["gate"]["revision"]}
    assert cli.main([*args, "0"*64]) != 0 and not capsysbinary.readouterr().out


def test_current_ontology_view_does_not_reuse_a_previously_confirmed_native_cache(checked):
    from ontofactory import cli
    from ontofactory.lifecycle.runner import repo_ontology

    repo, config, _, _, _, _ = checked
    publish(checked)
    graph, _ = repo_ontology(repo, config)
    assert graph.nodes["Requirement:SALE.R1"]["status"] == "confirmed"
    graph.save(repo / cli.ONTOLOGY_FILE)
    (repo / "bridge.py").write_text("different caller\n")
    current = cli._ontology(repo, config)
    assert current.nodes["Requirement:SALE.R1"]["status"] != "confirmed"


def record_at(repo, a, g, head):
    repeat = verdict(repo, revision=head)
    repeat = replace(repeat, evidence=replace(repeat.evidence, identity=replace(repeat.evidence.identity,
                                                toolchain_sha256=bend_gate.CPU_IMAGE[7:])))
    gate = dict(g, revision=head, kernel_sha256=digest(repeat.evidence.to_bytes()))
    with bend_state.item_lease(repo, ITEM) as lease:
        lease.begin_check(a, revision=head, snapshot_sha256=g["snapshot_sha256"], toolchain_sha256=g["toolchain_sha256"])
        lease.finish_check(a, repeat)
        lease.record_application(a, revision=head, gate=gate)
        return gate, lease.checkpoint(a).application_sha256


@pytest.mark.parametrize("binary_changed", [False, True])
def test_ci_recheck_of_a_receipt_commit_neither_creates_a_cycle_nor_accepts_a_different_binary(checked, binary_changed):
    from ontofactory.lifecycle import bend_receipt

    repo, config, a, g, original_pin, _ = checked
    expected, head = publish(checked)
    _, pin = record_at(repo, a, dict(g, binary_sha256="4"*64) if binary_changed else g, head)
    assert pin != original_pin
    got = bend_receipt.authenticated_receipt(repo, config, ITEM)
    if binary_changed:
        assert got is None
    else:
        assert got == bend_receipt.direct_receipt(repo, config, ITEM) == expected
        assert git(repo, "status", "--porcelain") == b""
    with bend_state.item_lease(repo, ITEM) as lease:
        lease.invalidate_application(a)
    assert bend_receipt.authenticated_receipt(repo, config, ITEM) is None
    assert bend_receipt.historical_receipt(repo, ITEM, original_pin, head) == expected


@pytest.mark.parametrize(("published", "rechecked"), [(1, 2), (2, 1), (2, 2), (2, "new-profile"), ("original-v2", 2)])
def test_receipt_recheck_reuses_only_the_same_backend_and_profile(checked, monkeypatch, published, rechecked):
    from ontofactory.adapters.frappe import qualification
    from ontofactory.lifecycle import bend_receipt
    from test_frappe_dispatch import host_profile

    repo, config, a, v1, _, home = checked
    profile = replace(host_profile(repo, v1["base"]), item=ITEM)

    def select(version):
        p = replace(profile, sha256="b"*64) if version == "new-profile" else profile
        if version == 1:
            p = None
        monkeypatch.setattr(bend_gate, "application_profile", lambda *_: p)
        if p is None:
            return v1
        return dict(v1, version=2, application_backend=qualification.backend_id,
                    application_profile_sha256=p.sha256, service_images=qualification.service_images())

    old_gate, old_pin = record_at(repo, a, select(published), v1["revision"])
    with monkeypatch.context() as legacy:
        if published == "original-v2":
            # Issue the exact previous Markdown format, then restore the current reader and publisher.
            from ontofactory.pdd import bend_report
            legacy.setattr(bend_report, "render_receipt", lambda r: bend_report._render_receipt(r, original_wording=True))
        old, head = publish((repo, config, a, old_gate, old_pin, home))
    fresh, pin = record_at(repo, a, select(rechecked), head)
    assert pin != old_pin
    if published == rechecked:
        assert bend_receipt.direct_receipt(repo, config, ITEM) == old
        assert git(repo, "status", "--porcelain") == b""
    else:
        assert bend_receipt.authenticated_receipt(repo, config, ITEM) is None
        receipt = bend_receipt.direct_receipt(repo, config, ITEM)
        assert receipt["gate"] == fresh and receipt["gate_sha256"] == pin
        assert bend_receipt.authenticated_receipt(repo, config, ITEM) == receipt
    assert bend_receipt.historical_receipt(repo, ITEM, old_pin, head) == old


def test_recheck_does_not_treat_a_publication_lookup_error_as_a_mismatch(checked, monkeypatch):
    from ontofactory.lifecycle import bend_receipt

    repo, config, a, gate, _, _ = checked
    _, head = publish(checked)
    record_at(repo, a, gate, head)

    def broken_lookup(*_):
        raise ValueError("publication store read error")

    monkeypatch.setattr(bend_state.ItemLease, "has_publication", broken_lookup)
    with pytest.raises(ValueError, match="publication store read error"):
        bend_receipt.direct_receipt(repo, config, ITEM)
