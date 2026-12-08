"""Receipt presentation only: all inputs are inert data, not a verifier run."""
import hashlib
import json
from dataclasses import replace

import pytest

from ontofactory.config import CHECK_RULES
from ontofactory.pdd.bend_manifest import BendManifest
from ontofactory.pdd.bend_report import make_receipt, render_receipt


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


BOUNDARY = "tests/test_bridge.py::test_limit"
OTHER = "tests/test_bridge.py::Limits::test_limit"
WITNESS = "tests/test_regression.py::test_before"


@pytest.fixture
def inputs():
    m = BendManifest(item="SALE", spec="specs/SALE", subject="app/policy.bend", entrypoint="permit",
                     domain="Whole basis points, 0 to 10000.", interface="permit(bp: U32) -> Bool",
                     proof="proofs/SALE/PROOF.bend", laws=(("R1", ("test_limit", "lower")), ("R2", ("limit",))),
                     boundary_tests=(("R2", (BOUNDARY,)), ("R3", (OTHER,))),
                     approved_files=(), candidate_files=("app/main.bend", "app/policy.bend", "proofs/SALE/PROOF.bend"),
                     manifest_sha256="b" * 64, intent_sha256="c" * 64)
    identity = dict(backend="bend", item="SALE", subject="app/policy.bend", entrypoint="permit",
                    approval_sha256="1" * 64, snapshot_sha256="2" * 64, toolchain_sha256="3" * 64,
                    required_laws=["limit", "lower", "test_limit"])
    k = dict(version=1, producer="host-verifier", identity=identity, outcome="kernel-accepted",
             accepted_laws=["limit", "lower", "test_limit"], diagnostics_sha256="4" * 64)
    g = dict(version=1, item="SALE", epoch="review-1", revision="5" * 40, base="6" * 40,
             content_sha256="7" * 64, approval_sha256="1" * 64, spec_sha256="8" * 64,
             snapshot_sha256="2" * 64, toolchain_sha256="3" * 64, python_image="sha256:" + "9" * 64,
             entry="app/main.bend", kernel_sha256=digest(wire(k)), binary_sha256="a" * 64,
             boundary=[OTHER, BOUNDARY], suite="13 passed", fail_to_pass=WITNESS,
             rules={rule: {"mode": "shadow", "findings": []} for rule in CHECK_RULES})
    g["rules"]["B1"]["findings"] = ["private checker text \u03b1\n## Do not publish"]
    return m, g, k


def test_round_trip_maps_raw_ids_to_their_approved_requirements_and_weakest_status(inputs):
    m, g, k = inputs
    pin = digest(wire(g))
    r = make_receipt(m, g, wire(k), pin)
    expected = dict(schema="ontofactory.bend-receipt/v1", item="SALE", subject="bend:app/policy.bend#permit",
                    domain=m.domain, interface=m.interface, proof=m.proof, gate_sha256=pin, gate=g, kernel=k,
                    requirements={
                        "R1": {"status": "bend-proved", "laws": ["test_limit", "lower"], "tests": []},
                        "R2": {"status": "runtime-tested", "laws": ["limit"], "tests": [BOUNDARY]},
                        "R3": {"status": "runtime-tested", "laws": [], "tests": [OTHER]},
                    })
    assert r == json.loads(wire(r)) == expected
    md = render_receipt(json.loads(wire(r)))
    assert md == render_receipt(r)
    assert md.startswith("## Receipt")  # The runner includes it directly in PR bodies.
    assert f"| R2 | runtime-tested | `limit` | `{BOUNDARY}` |" in md
    for text in (r["subject"], m.proof, m.domain, m.interface, pin, k["diagnostics_sha256"], *k["accepted_laws"],
                 BOUNDARY, OTHER, WITNESS, g["suite"], g["revision"], g["base"], g["content_sha256"],
                 g["snapshot_sha256"], g["toolchain_sha256"], g["python_image"], g["entry"], g["binary_sha256"]):
        assert text in md
    for text in ("kernel-accepted", "weakest", "diagnostics", "compiler", "runtime", "elf", "fail-to-pass",
                 "not proof of python", "deployment"):
        assert text in md.lower()
    assert "private checker text" not in md
    assert "Do not publish" not in md
    g["boundary"].clear()
    assert r["gate"]["boundary"] == [OTHER, BOUNDARY]


def test_pins_are_over_canonical_gate_and_exact_kernel_bytes(inputs):
    m, g, k = inputs
    for pin in (None, "0" * 64, digest(json.dumps(g, indent=2).encode()), g["kernel_sha256"]):
        with pytest.raises(ValueError):
            make_receipt(m, g, wire(k), pin)
    with pytest.raises(ValueError):
        make_receipt(m, g, wire(k) + b"\n", digest(wire(g)))
    raw = json.dumps(k, indent=2).encode()
    with pytest.raises(ValueError):
        # A decoded receipt cannot reproduce arbitrary whitespace. The host stores BendEvidence.to_bytes().
        changed = {**g, "kernel_sha256": digest(raw)}
        make_receipt(m, changed, raw, digest(wire(changed)))
    g["rules"]["B1"]["findings"].clear()
    prior = digest(wire(g))
    g["suite"] = "14 passed"
    with pytest.raises(ValueError):
        make_receipt(m, g, wire(k), prior)


def test_one_exact_boundary_observation_can_be_mapped_to_two_requirements(inputs):
    m, g, k = inputs
    m = replace(m, boundary_tests=(("R2", (BOUNDARY,)), ("R3", (BOUNDARY, OTHER))))
    r = make_receipt(m, g, wire(k), digest(wire(g)))
    assert [r["requirements"][rid]["status"] for rid in ("R2", "R3")] == ["runtime-tested"] * 2
    assert r["requirements"]["R3"]["tests"] == [BOUNDARY, OTHER]


@pytest.mark.parametrize("change", [{"domain": "  "}, {"interface": ""}, {"proof": "proofs/OTHER/PROOF.bend"}])
def test_receipt_requires_the_manifests_scope_and_item_proof(inputs, change):
    m, g, k = inputs
    with pytest.raises(ValueError):
        make_receipt(replace(m, **change), g, wire(k), digest(wire(g)))


@pytest.mark.parametrize("outcome", [
    "invalid-or-incomplete", "stale", "timeout", "unavailable", "cancelled", "protocol-error",
    "proved", "checked", "passed", "unknown",
])
def test_rejected_operational_or_python_outcomes_are_unverified_not_refuted(inputs, outcome):
    m, g, k = inputs
    raw = wire({**k, "outcome": outcome, "accepted_laws": []})
    g["kernel_sha256"] = digest(raw)
    with pytest.raises(ValueError, match="unverified") as error:
        make_receipt(m, g, raw, digest(wire(g)))
    assert "refuted" not in str(error.value)


@pytest.mark.parametrize(("field", "bad"), [
    ("backend", "python"), ("item", "Sale"), ("subject", "app/policy.py"), ("entrypoint", "permits"),
    ("approval_sha256", "0" * 64), ("snapshot_sha256", "0" * 64), ("toolchain_sha256", "0" * 64),
    ("required_laws", ["limit", "lower"]), ("required_laws", ["limit", "lower", "test_Limit"]),
])
def test_matching_byte_pin_is_not_enough_for_a_wrong_subject_or_law_set(inputs, field, bad):
    m, g, k = inputs
    k["identity"][field] = bad
    if field == "required_laws":
        k["accepted_laws"] = bad
    raw = wire(k)
    g["kernel_sha256"] = digest(raw)
    with pytest.raises(ValueError):
        make_receipt(m, g, raw, digest(wire(g)))


@pytest.mark.parametrize("change", [{"version": 2}, {"producer": "python-verifier"}, {"accepted_laws": ["limit"]},
                                    {"accepted_laws": ["test_limit", "test_limit", "limit"]},
                                    {"diagnostics_sha256": "raw checker output"}])
def test_unknown_or_incomplete_kernel_envelope_never_supports_a_receipt(inputs, change):
    m, g, k = inputs
    raw = wire({**k, **change})
    g["kernel_sha256"] = digest(raw)
    with pytest.raises(ValueError):
        make_receipt(m, g, raw, digest(wire(g)))


@pytest.mark.parametrize("change", [
    {"version": 2}, {"version": True}, {"item": "SELL"}, {"status": "proved"}, {"suite": "1 failed"},
    {"boundary": [BOUNDARY]}, {"boundary": [OTHER, OTHER]}, {"boundary": [BOUNDARY, OTHER, WITNESS]},
    {"boundary": [BOUNDARY, "tests/test_bridge.py::limits::test_limit"]}, {"entry": "app/policy.bend"},
    {"fail_to_pass": "passed"}, {"python_image": "latest"}, {"binary_sha256": "unknown"}, {"rules": {}},
])
def test_invalid_application_observations_cannot_be_upgraded_to_success(inputs, change):
    m, g, k = inputs
    g.update(change)
    with pytest.raises(ValueError):
        make_receipt(m, g, wire(k), digest(wire(g)))


def test_blocking_findings_are_not_a_successful_gate(inputs):
    m, g, k = inputs
    g["rules"]["B1"]["mode"] = "block"
    with pytest.raises(ValueError):
        make_receipt(m, g, wire(k), digest(wire(g)))


@pytest.mark.parametrize("damage", ["schema", "kernel", "diagnostic-ref", "row-status"])
def test_render_does_not_display_unknown_or_failed_evidence_as_proof(inputs, damage):
    m, g, k = inputs
    receipt = make_receipt(m, g, wire(k), digest(wire(g)))
    if damage == "schema":
        receipt["schema"] = "ontofactory.bend-receipt/v2"
    elif damage == "kernel":
        receipt["kernel"]["outcome"] = "invalid-or-incomplete"
    elif damage == "diagnostic-ref":
        receipt["kernel"]["diagnostics_sha256"] = "0" * 64
    else:
        receipt["requirements"]["R2"]["status"] = "proved"
    with pytest.raises(ValueError):
        render_receipt(receipt)
