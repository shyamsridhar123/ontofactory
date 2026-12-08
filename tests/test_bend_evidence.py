"""Data-contract fixtures, not observations of a running Bend verifier."""

import hashlib
import json
from dataclasses import FrozenInstanceError, replace

import pytest

from ontofactory.pdd.bend_evidence import BendEvidence, BendIdentity, BendOutcome, accepted_host_laws


def identity_fields():
    return {
        "backend": "bend", "item": "SALE-1", "subject": "policy/discount.bend", "entrypoint": "approval",
        "approval_sha256": "a" * 64, "snapshot_sha256": "b" * 64, "toolchain_sha256": "c" * 64,
        "required_laws": ["at_limit", "above_limit"],
    }


def record(**changes):
    return {
        "version": 1, "producer": "host-verifier", "identity": identity_fields(), "outcome": "kernel-accepted",
        "accepted_laws": ["above_limit", "at_limit"], "diagnostics_sha256": "d" * 64, **changes,
    }


def wire(data):
    return json.dumps(data).encode("utf-8")


# The pin belongs to one fixed fixture, independent of the bytes presented for acceptance.
REFERENCE = wire(record())
PIN = hashlib.sha256(REFERENCE).hexdigest()


def test_v1_round_trip_and_exact_native_coverage():
    expected = BendIdentity(**identity_fields())
    parsed = BendEvidence.from_bytes(REFERENCE)
    assert parsed.identity == expected
    assert parsed.outcome is BendOutcome.KERNEL_ACCEPTED
    assert BendEvidence.from_bytes(parsed.to_bytes()) == parsed
    assert accepted_host_laws(REFERENCE, expected=expected, host_record_sha256=PIN) == ("above_limit", "at_limit")


def test_reading_a_well_formed_host_label_is_not_authentication():
    expected = BendIdentity(**identity_fields())
    changed = wire(record(diagnostics_sha256="e" * 64))
    for data, pin in [(REFERENCE, None), (REFERENCE, "0" * 64), (changed, PIN), (REFERENCE + b"\n", PIN)]:
        assert BendEvidence.from_bytes(data).outcome is BendOutcome.KERNEL_ACCEPTED
        assert accepted_host_laws(data, expected=expected, host_record_sha256=pin) == ()


@pytest.mark.parametrize(("field", "other"), [
    ("item", "SALE-2"), ("subject", "policy/alternate.bend"), ("entrypoint", "other"),
    ("approval_sha256", "0" * 64), ("snapshot_sha256", "1" * 64), ("toolchain_sha256", "2" * 64),
    ("required_laws", ["at_limit"]), ("required_laws", ["above_limit", "at_limit", "zero"]),
])
def test_even_the_pinned_record_must_match_independent_expectations(field, other):
    expected = BendIdentity(**{**identity_fields(), field: other})
    assert accepted_host_laws(REFERENCE, expected=expected, host_record_sha256=PIN) == ()


@pytest.mark.parametrize("outcome", [
    "invalid-or-incomplete", "unavailable", "timeout", "protocol-error", "stale", "cancelled",
])
def test_nonpassing_outcomes_preserve_diagnostics_but_never_carry_accepted_laws(outcome):
    with pytest.raises(ValueError, match="accepted_laws"):
        BendEvidence.from_bytes(wire(record(outcome=outcome)))
    data = wire(record(outcome=outcome, accepted_laws=[]))
    parsed = BendEvidence.from_bytes(data)
    assert parsed.outcome.value == outcome
    assert parsed.diagnostics_sha256 == "d" * 64
    assert accepted_host_laws(data, expected=parsed.identity, host_record_sha256=hashlib.sha256(data).hexdigest()) == ()


@pytest.mark.parametrize("laws", [
    [], ["above_limit"], ["above_limit", "at_limit", "other"], ["at_limit", "at_limit"],
    ["above_limit", "at_limit", "at_limit"], "at_limit",
])
def test_kernel_accepted_requires_exact_observed_coverage(laws):
    with pytest.raises(ValueError, match="accepted_laws"):
        BendEvidence.from_bytes(wire(record(accepted_laws=laws)))


@pytest.mark.parametrize(("field", "bad"), [
    ("version", 0), ("version", 2), ("version", True), ("version", 1.0), ("version", "1"),
    ("producer", "agent"), ("outcome", "passed"), ("outcome", None),
    ("diagnostics_sha256", "g" * 64), ("diagnostics_sha256", None),
])
def test_invalid_envelope_field(field, bad):
    with pytest.raises(ValueError, match=field):
        BendEvidence.from_bytes(wire(record(**{field: bad})))


@pytest.mark.parametrize(("field", "bad"), [
    ("backend", "python"), ("item", " "), ("subject", "policy/discount.py"), ("entrypoint", ""),
    ("approval_sha256", "a" * 63), ("snapshot_sha256", "B" * 64), ("toolchain_sha256", "sha256:" + "c" * 64),
    ("required_laws", []), ("required_laws", ["x", "x"]), ("required_laws", [" x"]), ("required_laws", [""]),
    ("required_laws", [1]), ("required_laws", "at_limit"),
])
def test_invalid_identity_is_rejected_even_on_direct_construction(field, bad):
    with pytest.raises(ValueError, match=field):
        BendIdentity(**{**identity_fields(), field: bad})


@pytest.mark.parametrize("change", ["missing", "extra", "missing_nested", "extra_nested", "not_object"])
def test_wire_shape_is_closed(change):
    data = record()
    if change == "missing":
        del data["version"]
    elif change == "extra":
        data["authenticated"] = True
    elif change == "missing_nested":
        del data["identity"]["toolchain_sha256"]
    elif change == "extra_nested":
        data["identity"]["latest"] = True
    else:
        data = []
    with pytest.raises(ValueError):
        BendEvidence.from_bytes(wire(data))


@pytest.mark.parametrize("fragment", [b'"version": 1', b'"item": "SALE-1"'])
def test_ambiguous_json_is_not_a_verdict(fragment):
    with pytest.raises(ValueError, match="duplicate"):
        BendEvidence.from_bytes(REFERENCE.replace(fragment, fragment + b"," + fragment))


def test_records_are_immutable_including_law_collections():
    fields = identity_fields()
    identity = BendIdentity(**fields)
    observed = list(identity.required_laws)
    result = BendEvidence(**record(identity=identity, accepted_laws=observed))
    fields["required_laws"].clear()
    observed.clear()
    assert identity.required_laws == result.accepted_laws == ("above_limit", "at_limit")
    with pytest.raises(FrozenInstanceError):
        identity.item = "SALE-2"
    with pytest.raises(FrozenInstanceError):
        result.version = 2
    with pytest.raises(ValueError, match="accepted_laws"):
        replace(result, outcome=BendOutcome.TIMEOUT)
