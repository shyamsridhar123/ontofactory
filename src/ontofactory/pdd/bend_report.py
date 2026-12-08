"""In-memory views of Bend evidence. A receipt is not a verifier or a source of authority."""
from __future__ import annotations

import hashlib
import json
import re

from ..config import CHECK_RULES, RULE_MODES
from .bend_evidence import BendEvidence, BendOutcome
from .bend_manifest import BendManifest, _parts

SCHEMA = "ontofactory.bend-receipt/v1"
REQUIREMENT_STATUSES = ("bend-proved", "runtime-tested")
_RECEIPT_FIELDS = set("schema item subject proof domain interface gate_sha256 gate kernel requirements".split())


def _wire(value) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        raise ValueError("unverified: expected JSON evidence") from None


def _matches(pattern, text):
    return isinstance(text, str) and re.fullmatch(pattern, text) is not None


def _unique_ids(values):
    return isinstance(values, list) and all(isinstance(v, str) for v in values) and len(values) == len(set(values))


def _checked_gate(gate, pin):
    from ..lifecycle.bend_state import _GATE_FIELDS

    if (type(gate) is not dict or set(gate) != _GATE_FIELDS or type(gate["version"]) is not int
            or gate["version"] != 1 or not isinstance(gate["boundary"], list)):
        raise ValueError("unverified: incomplete or unknown Bend application gate")
    data = _wire(gate)
    if hashlib.sha256(data).hexdigest() != pin:
        raise ValueError("unverified: application gate SHA256 mismatch")
    gate = json.loads(data)  # Keep the presentation independent of mutable caller inputs.
    if (not all(_matches("[0-9a-f]{64}", v) for k, v in gate.items() if k.endswith("_sha256"))
            or not _matches("sha256:[0-9a-f]{64}", gate["python_image"])
            or not all(_matches("[0-9a-f]{40}", gate[k]) for k in ("base", "revision"))
            or gate["base"] == gate["revision"] or not isinstance(gate["epoch"], str) or not gate["epoch"].strip()
            or not _matches("[1-9][0-9]* passed", gate["suite"])):
        raise ValueError("unverified: missing or invalid application identity or passing suite")
    witness = gate["fail_to_pass"]
    parts = witness.split("::") if isinstance(witness, str) else []
    if (len(parts) not in (2, 3) or not parts[-1].startswith("test")
            or not all(name.isidentifier() for name in parts[1:])):
        raise ValueError("unverified: missing fail-to-pass test ID")
    try:
        _parts(parts[0])
    except ValueError:
        raise ValueError("unverified: invalid fail-to-pass test path") from None
    rules = gate["rules"]
    if not isinstance(rules, dict) or set(rules) != set(CHECK_RULES):
        raise ValueError("unverified: incomplete application rule results")
    for rule in rules.values():
        if (not isinstance(rule, dict) or set(rule) != {"mode", "findings"} or rule["mode"] not in RULE_MODES
                or not isinstance(rule["findings"], list) or not all(isinstance(s, str) for s in rule["findings"])
                or (rule["mode"] == "block" and rule["findings"])):
            raise ValueError("unverified: unknown or blocking application rule result")
    return gate


def _kernel(data, pin):
    if type(data) is not bytes or hashlib.sha256(data).hexdigest() != pin:
        raise ValueError("Bend proof unverified: kernel evidence SHA256 mismatch")
    try:
        evidence = BendEvidence.from_bytes(data)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Bend proof unverified: unknown or malformed kernel evidence") from None
    if evidence.outcome != BendOutcome.KERNEL_ACCEPTED:
        raise ValueError(f"Bend proof unverified: {evidence.outcome.value}")
    if data != evidence.to_bytes():  # These are the exact bytes stored by the host and reconstructed in replay.
        raise ValueError("Bend proof unverified: expected canonical host kernel evidence")
    return evidence


def _status(laws, tests):
    if tests:
        return "runtime-tested"  # A kernel-accepted law cannot upgrade a runtime boundary.
    if laws:
        return "bend-proved"
    raise ValueError("unverified: requirement has no mapped evidence")


def _check_scope(receipt, gate, evidence):
    identity = evidence.identity
    if (gate["item"] != receipt["item"] or identity.item != receipt["item"]
            or receipt["subject"] != f"bend:{identity.subject}#{identity.entrypoint}"
            or any(getattr(identity, field) != gate[field]
                   for field in ("approval_sha256", "snapshot_sha256", "toolchain_sha256"))):
        raise ValueError("unverified: Bend candidate or kernel identity mismatch")
    if (not all(isinstance(receipt[k], str) and receipt[k].strip() for k in ("domain", "interface"))
            or receipt["proof"] != f"proofs/{identity.item}/PROOF.bend"):
        raise ValueError("unverified: missing approved assumptions or wrong item proof")
    laws, tests = [], []
    if not isinstance(receipt["requirements"], dict):
        raise ValueError("unverified: expected a requirement mapping")
    for rid, row in receipt["requirements"].items():
        if (not _matches("R[1-9][0-9]*", rid) or not isinstance(row, dict) or set(row) != {"status", "laws", "tests"}
                or not _unique_ids(row["laws"]) or not _unique_ids(row["tests"])):
            raise ValueError("unverified: invalid requirement mapping")
        if row["status"] != _status(row["laws"], row["tests"]):
            raise ValueError("unverified: requirement status disagrees with its evidence")
        laws.extend(row["laws"])
        tests.extend(row["tests"])
    # BendEvidence enforces accepted_laws == required_laws for this outcome.
    if sorted(laws) != list(evidence.accepted_laws):
        raise ValueError("unverified: kernel did not cover exactly the mapped Bend laws")
    boundary = gate["boundary"]
    if not _unique_ids(boundary) or set(tests) != set(boundary):
        raise ValueError("unverified: gate did not cover exactly the mapped boundary tests")


def make_receipt(manifest: BendManifest, gate: dict, kernel: bytes, gate_sha256: str) -> dict:
    """Project a verified gate onto the supplied approved manifest, without I/O.

    The caller must independently obtain the protected gate pin and the matching
    approved manifest (including its domain, interface and requirement mapping).
    Consistency of these data alone authenticates neither provenance nor freshness.
    """
    gate = _checked_gate(gate, gate_sha256)
    evidence = _kernel(kernel, gate["kernel_sha256"])
    entry = gate["entry"]
    if (entry not in manifest.candidate_files or not entry.endswith(".bend") or entry == manifest.subject
            or entry.startswith("proofs/")):
        raise ValueError("unverified: application entry is not a declared production source")

    laws, tests = dict(manifest.laws), dict(manifest.boundary_tests)
    rows = {}
    for rid in sorted(laws.keys() | tests.keys()):
        named, boundary = list(laws.get(rid, ())), list(tests.get(rid, ()))
        rows[rid] = {"status": _status(named, boundary), "laws": named, "tests": boundary}
    receipt = dict(schema=SCHEMA, item=manifest.item, subject=f"bend:{manifest.subject}#{manifest.entrypoint}",
                   proof=manifest.proof, domain=manifest.domain, interface=manifest.interface, gate_sha256=gate_sha256,
                   gate=gate, kernel=json.loads(kernel), requirements=rows)
    _check_scope(receipt, gate, evidence)
    return receipt


def _literal(text):
    # Approved free-form assumptions are data, not Markdown, headings or links.
    return "\n".join("    " + line for line in text.splitlines())


def render_receipt(receipt: dict) -> str:
    """Render make_receipt output, including after a JSON round trip. Never authorize from this text."""
    if not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA or set(receipt) != _RECEIPT_FIELDS:
        raise ValueError("unverified: unknown Bend receipt schema")
    gate = _checked_gate(receipt["gate"], receipt["gate_sha256"])
    evidence = _kernel(_wire(receipt["kernel"]), gate["kernel_sha256"])
    _check_scope(receipt, gate, evidence)

    lines = [
        f"## Receipt: Bend verification for {receipt['item']}", "",
        f"Kernel outcome: `{evidence.outcome.value}` for `{receipt['subject']}` using `{receipt['proof']}`.", "",
        "The kernel accepted the named laws for this pure Bend source under the approved assumptions. "
        "This is a proof of those laws, not a bounded Python check. It relies on the pinned checker "
        "and on the laws expressing the intended behavior.", "",
        "Approved domain:", "", _literal(receipt["domain"]), "",
        "Approved interface:", "", _literal(receipt["interface"]), "",
        "### Requirement coverage", "",
        "Each requirement takes its weakest evidence. A requirement with any boundary test is "
        "`runtime-tested`, even if the kernel accepted all of its mapped laws.", "",
        "| Requirement | Status | Kernel-accepted Bend laws | Passed pytest boundary IDs |",
        "| --- | --- | --- | --- |",
    ]
    for rid, row in sorted(receipt["requirements"].items()):
        laws, tests = (", ".join(f"`{v}`" for v in row[k]) or "None" for k in ("laws", "tests"))
        lines.append(f"| {rid} | {row['status']} | {laws} | {tests} |")
    lines += [
        "", "### Source and gate identity", "",
        f"- Tested source revision: `{gate['revision']}`; content SHA256: `{gate['content_sha256']}`.",
        f"- Approved inputs SHA256: `{gate['approval_sha256']}`; frozen spec SHA256: `{gate['spec_sha256']}`.",
        f"- Source/proof snapshot SHA256: `{gate['snapshot_sha256']}`.",
        f"- Application gate SHA256: `{receipt['gate_sha256']}`; kernel record SHA256: `{gate['kernel_sha256']}`.",
        f"- Protected kernel diagnostics SHA256: `{evidence.diagnostics_sha256}`.",
        "", "### Compiled artifact and runtime tests", "",
        f"- Checker/compiler image: `sha256:{gate['toolchain_sha256']}`; IO entry: `{gate['entry']}`.",
        f"- Linux x86-64 ELF SHA256: `{gate['binary_sha256']}`; Python runtime image: `{gate['python_image']}`.",
        f"- Frozen boundary tests passed: {len(gate['boundary'])}. Repository suite: {gate['suite']}.",
        f"- Fail-to-pass: `{gate['fail_to_pass']}` failed at base `{gate['base']}` and passed at the tested revision.",
        "", "The tests exercise the compiled artifact. This is not proof of Python, IO, compiler correctness or "
        "deployment behavior. Rendering this receipt does not rerun the checker or authorize a release.",
    ]
    return "\n".join(lines) + "\n"
