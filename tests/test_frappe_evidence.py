"""Synthetic gate observations only. No Frappe site, live profile or checker is needed for replay."""
from functools import partial
from unittest.mock import Mock

import pytest

from ontofactory.lifecycle import attempts, bend_receipt, bend_state, replay
from ontofactory.pdd.bend_manifest import load_manifest
from ontofactory.pdd.bend_report import make_receipt, render_receipt
from test_bend_gate_state import candidate, kernel, oid
from test_bend_report import digest, inputs, wire
from test_bend_state import ITEM, paths
from test_pdd_bend import git


FRAPPE = dict(version=2, application_backend="frappe-bench-v1",
              application_profile_sha256=digest(b"synthetic operator profile"),
              service_images={"erpnext": "frappe/erpnext@sha256:" + "1"*64, "mariadb": "mariadb@sha256:" + "2"*64,
                              "redis": "redis@sha256:" + "3"*64})


def invalid_gates(v1):
    gate = v1 | FRAPPE
    for key in gate:
        yield {k: v for k, v in gate.items() if k != key}
    for version in (1, 2.0, True, 3, "2"):
        yield gate | {"version": version}
    for key in ("application_backend", "application_profile_sha256", "service_images"):
        yield v1 | {key: gate[key]}
    for backend in ("frappe", "frappe-bench-v1 ", gate["application_profile_sha256"], None):
        yield gate | {"application_backend": backend}
    for pin in ("operator-profile", "A"*64, "g"*64, "a"*63, "a"*65, "a"*64 + "\n", gate["python_image"], None):
        yield gate | {"application_profile_sha256": pin}
    yield gate | {"profile": {"app": "fixture"}}
    for field in ("python_image", "suite", "boundary", "rules", "fail_to_pass"):
        yield gate | {field: gate["application_profile_sha256"]}
    yield gate | {"binary_sha256": "profile-bound"}
    images = gate["service_images"]
    for bad in (None, list(images.values()), images | {"extra": images["redis"]}):
        yield gate | {"service_images": bad}
    for service, wrong in (("erpnext", "mariadb"), ("mariadb", "redis"), ("redis", "erpnext")):
        yield gate | {"service_images": {k: v for k, v in images.items() if k != service}}
        yield gate | {"service_images": images | {service: images[wrong]}}
    for ref in (None, {"digest": "a"*64}, "redis:latest", "sha256:" + "a"*64, "mirror.invalid/" + images["redis"],
                "redis:latest@sha256:" + "a"*64, "redis@sha512:" + "a"*64, "redis@sha256:" + "A"*64,
                "redis@sha256:" + "g"*64, images["redis"][:-1], images["redis"] + "0", images["redis"] + "\n"):
        yield gate | {"service_images": images | {"redis": ref}}


def test_v1_markdown_bytes_remain_replayable(inputs):
    manifest, gate, verdict = inputs
    receipt = make_receipt(manifest, gate, wire(verdict), digest(wire(gate)))
    # Historical lookup compares exact committed Markdown, not just the gate JSON.
    expected = "732c53ccf9e4b64e2b469a0a7b09f2732d789ff4402fda6126b035928335bb5f"
    assert digest(render_receipt(receipt).encode()) == expected


def test_original_profiled_receipt_identity_and_archived_markdown(inputs):
    from ontofactory.pdd.bend_report import _render_receipt, matches_original_v2_markdown

    manifest, gate, verdict = inputs
    gate = gate | FRAPPE
    receipt = make_receipt(manifest, gate, wire(verdict), digest(wire(gate)))
    assert digest(wire(receipt)) == "27a968abbb02925b6d47e1042d92bbe4a1801f3268d13742cdd7e0a13a9e5103"
    original = _render_receipt(receipt, original_wording=True).encode()
    assert digest(original) == "b314341e3c76d4c9eb2816320cf4c294acffc102bbc2f9b6e77aa6f3207f811b"
    assert matches_original_v2_markdown(receipt, original)
    assert not matches_original_v2_markdown(receipt, original + b"\n")
    assert original != render_receipt(receipt).encode()


@pytest.mark.parametrize("profiled", [False, True], ids=["reference", "frappe"])
def test_receipt_prove_and_verify_describe_the_observed_witness(inputs, monkeypatch, capsys, profiled):
    from ontofactory import cli
    from ontofactory.lifecycle import bend_gate
    from ontofactory.lifecycle.model import Item
    from ontofactory.lifecycle.runner import Runner

    manifest, gate, verdict = inputs
    if profiled:
        gate = gate | FRAPPE
    receipt = make_receipt(manifest, gate, wire(verdict), digest(wire(gate)))
    md = render_receipt(receipt)
    monkeypatch.setattr(bend_gate, "direct_gate", lambda *a, **k: gate)
    assert cli._report_direct_gate(None, None, ITEM, "auto") == 0
    prove = capsys.readouterr().out

    runner = Mock(spec=Runner)
    runner.repo = runner.config = None
    runner._bend_lease = Mock()
    runner._git.return_value = "c" * 40
    monkeypatch.setattr(bend_gate, "runner_gate", lambda *_: gate)
    monkeypatch.setattr(bend_receipt, "publish", lambda *_: receipt)
    status, verify = Runner._verify(runner, Item(ITEM))
    assert status == "passed"
    if profiled:
        for report in (md, prove, verify):
            for fact in ("base app package", "frozen candidate witness file", "candidate executable",
                         "candidate app package", "same executable", "No base executable was tested",
                         gate["fail_to_pass"], gate["base"]):
                assert fact in report
            assert "failed at base" not in report and "fails before this change" not in report
    else:
        assert f"failed at base `{gate['base']}` and passed at the tested revision" in md
        assert prove == f"{ITEM}: Bend kernel and application gates passed\n"
        assert verify.endswith(f"fails before this change: {gate['fail_to_pass']}")


def test_invalid_gates_rejected_by_receipt_and_replay_parser_even_when_repinned(inputs):
    manifest, v1, verdict = inputs
    raw = wire(verdict)
    receipt = make_receipt(manifest, v1, raw, digest(wire(v1)))
    for bad in invalid_gates(v1):
        pin = digest(wire(bad))
        with pytest.raises(ValueError):
            make_receipt(manifest, bad, raw, pin)
        amended = receipt | {"gate": bad, "gate_sha256": pin}
        with pytest.raises(ValueError):
            render_receipt(amended)
        with pytest.raises(ValueError):
            attempts.native_decision(amended, "c"*40)


def test_invalid_gates_never_recorded_or_returned_as_provenance(candidate):
    repo, store, approval, check, v1 = candidate
    rev = v1["revision"]
    with bend_state.item_lease(repo, ITEM, store) as lease:
        for bad in invalid_gates(v1):
            kernel(lease, approval, check, rev)
            with pytest.raises(ValueError):
                lease.record_application(approval, revision=rev, gate=bad)
            assert lease.checkpoint(approval).application_sha256 is None
            # A matching blob digest and real kernel record still do not make unsupported bytes a gate.
            raw = wire(bad)
            assert lease._blob("application", digest(raw)) is None
            with lease._db:
                pin = lease._store("application", raw)
            assert lease.provenance(pin) is None


def test_profile_bound_gate_is_retained_and_replays_after_invalidation(candidate, tmp_path, monkeypatch):
    repo, store, approval, check, v1 = candidate
    v2 = v1 | FRAPPE
    rev, raw = v1["revision"], check.evidence.to_bytes()
    manifest = load_manifest(repo, approval.specs_dir, ITEM)
    with bend_state.item_lease(repo, ITEM, store) as lease:
        for gate in (v1, v2):
            kernel(lease, approval, check, rev)
            lease.record_application(approval, revision=rev, gate=gate)
            assert lease.checkpoint(approval).application_sha256 == digest(wire(gate))
        pin = digest(wire(v2))
        receipt = make_receipt(manifest, v2, raw, pin)
        assert receipt["schema"] == "ontofactory.bend-receipt/v1"
        assert receipt["gate"] == v2
        md = render_receipt(receipt)
        for field in ("application_backend", "application_profile_sha256", "python_image", "binary_sha256"):
            assert v2[field] in md
        for service, ref in v2["service_images"].items():
            assert f"{service} service image: `{ref}`" in md
        assert "historical" in md.lower() and "operator profile" in md.lower()
        assert "private-fixture-marker" not in md
        # Anchor the disposable receipt in real Git bytes so replay exercises its normal archive reader.
        for name, data in bend_receipt._encoded(receipt).items():
            (repo / manifest.spec / name).write_bytes(data)
        git(repo, "add", manifest.spec)
        git(repo, "commit", "-qm", "Synthetic receipt")
        published = oid(repo, "HEAD")
        lease.remember_publication(approval, pin, published)
        lease.invalidate_application(approval)

    with bend_state.evidence_reader(repo, ITEM, store) as reader:
        assert reader.application(approval) is None
        for gate in (v1, v2):
            assert reader.archived_inputs(digest(wire(gate))) == (gate, raw, approval.specs_dir)
        replacements = [v2 | {"application_profile_sha256": digest(b"other synthetic profile")}]
        for service, ref in v2["service_images"].items():
            other = ref.split("@")[0] + "@sha256:" + "f"*64
            replacements.append(v2 | {"service_images": v2["service_images"] | {service: other}})
        assert all(reader.provenance(digest(wire(changed))) is None for changed in replacements)

    monkeypatch.setattr(bend_state, "evidence_reader", partial(bend_state.evidence_reader, state_dir=store))
    log = tmp_path / "attempts.jsonl"
    line = dict(kind="decision", ts="2026-01-01T00:00:00Z", item=ITEM, sha=published, ontofactory_commit=rev)
    attempts.append(log, line | attempts.native_decision(receipt, published))
    lines, code = replay.replay(repo, log, ITEM, rev)
    assert code == 0 and len(lines) == 1 and "match (historical" in lines[0]
    for changed in replacements:
        with pytest.raises(ValueError):
            attempts.native_decision(receipt | {"gate": changed}, published)
        # A new service digest can be well formed without being the digest this run observed.
        repinned = receipt | {"gate": changed, "gate_sha256": digest(wire(changed))}
        attempts.append(log, line | attempts.native_decision(repinned, published))
    lines, code = replay.replay(repo, log, ITEM, rev)
    assert code == 1 and len(lines) == 1 + len(replacements)
    assert all("MISMATCH" in s for s in lines[1:])
