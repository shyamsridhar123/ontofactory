"""Historical decision contract. Only the archive lookup is scripted; no operator store or checker is used."""
import json

import pytest

from ontofactory.cli import main
from ontofactory.config import CHECK_RULES
from ontofactory.lifecycle import attempts, replay

ITEM, BASE, TESTED, RECEIPT, AT = "SALE", "a" * 40, "b" * 40, "c" * 40, "d" * 40
SUBJECT = "bend:app/policy.bend#discount"
SCHEMA = "ontofactory.bend-receipt/v1"
GATE_PINS = ("approval_sha256", "spec_sha256", "content_sha256", "snapshot_sha256",
             "toolchain_sha256", "binary_sha256", "kernel_sha256")


def digest(obj):
    return attempts.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False))


@pytest.fixture
def receipt():
    identity = dict(backend="bend", item=ITEM, subject="app/policy.bend", entrypoint="discount",
                    required_laws=["discount_bound"], approval_sha256="1"*64, snapshot_sha256="2"*64,
                    toolchain_sha256="3"*64)
    kernel = dict(version=1, producer="host-verifier", identity=identity, outcome="kernel-accepted",
                  accepted_laws=identity["required_laws"], diagnostics_sha256="4"*64)
    test = "tests/test_app.py::test_discount"
    gate = dict(version=1, item=ITEM, epoch="a"*32, base=BASE, revision=TESTED, content_sha256="5"*64,
                spec_sha256="6"*64, approval_sha256="1"*64, snapshot_sha256="2"*64, toolchain_sha256="3"*64,
                binary_sha256="7"*64, kernel_sha256=digest(kernel), python_image="sha256:" + "8"*64,
                entry="app/main.bend", boundary=[test], suite="5 passed", fail_to_pass=test,
                rules={rule: {"mode": "shadow", "findings": []} for rule in CHECK_RULES})
    return dict(schema=SCHEMA, item=ITEM, subject=SUBJECT, proof="proofs/SALE/PROOF.bend", domain="Nat",
                interface="discount(pct)", gate=gate, kernel=kernel, gate_sha256=digest(gate),
                requirements={"R1": {"status": "runtime-tested", "laws": ["discount_bound"], "tests": [test]}})


def fields(r):
    return dict(rule="bend-verification", rule_version=1, verdict="pass", acted=False, base=BASE, head=RECEIPT,
                tested_commit=TESTED, receipt_item=ITEM, subject=SUBJECT, gate_sha256=r["gate_sha256"],
                receipt_identity_sha256=digest(r), diagnostics_sha256=r["kernel"]["diagnostics_sha256"],
                **{k: r["gate"][k] for k in GATE_PINS})


def line(r):
    return dict(ts="2026-12-07T10:00:00Z", item=ITEM, kind="decision", sha=RECEIPT, ontofactory_commit=AT, **fields(r))


def write_unchecked(log, *lines):
    # A hand-written, hash-chained log. Reader validation must not assume append() wrote it.
    prev = attempts.GENESIS
    with log.open("wb") as file:
        for seq, record in enumerate(lines, 1):
            data = json.dumps(dict(seq=seq, prev=prev, **record)).encode()
            file.write(data + b"\n")
            prev = attempts.sha256(data)


def archive(monkeypatch, lookup):
    monkeypatch.setattr("ontofactory.lifecycle.bend_receipt.historical_receipt", lookup)
    monkeypatch.setattr(replay.Inputs, "at", lambda *a: pytest.fail("native replay built a fresh graph or ontology"))


def test_native_decision_supplies_only_runner_fields_and_keeps_the_two_commits_distinct(receipt, tmp_path):
    assert attempts.native_decision(receipt, RECEIPT) == fields(receipt)
    record, _ = attempts.append(tmp_path / "log", line(receipt))
    assert record["head"] == record["sha"] != record["tested_commit"]
    assert attempts.read(tmp_path / "log")[0][0] == record


def test_append_refuses_malformed_native_fields_before_writing(receipt, tmp_path):
    valid = line(receipt)
    changes = [("rule_version", v) for v in (2, True, 1.0)]
    changes += [("acted", True), ("verdict", "fail"), ("receipt_item", "OTHER"), ("subject", "python:f"),
                ("head", TESTED), ("sha", BASE), ("tested_commit", BASE), ("base", "--option")]
    changes += [(key, "not-a-pin") for key in fields(receipt) if key.endswith("_sha256")]
    bad = [valid | {k: v} for k, v in changes] + [valid | {"head": TESTED, "sha": TESTED}, valid | {"refuted": True}]
    bad += [{k: v for k, v in valid.items() if k != missing} for missing in fields(receipt) if missing != "rule"]
    for rec in bad:
        with pytest.raises(ValueError, match="refusing"):
            attempts.append(tmp_path / "log", rec)
    assert not (tmp_path / "log").exists()


@pytest.mark.parametrize("damage", ["schema", "gate-version", "gate-digest", "kernel-version", "kernel-digest",
                                    "wrong-item", "wrong-approval", "wrong-subject", "not-accepted",
                                    "failed-suite", "blocking-finding"])
def test_malformed_receipt_never_logs_a_pass(receipt, damage):
    gate, kernel = receipt["gate"], receipt["kernel"]
    if damage == "schema":
        receipt["schema"] = "ontofactory.bend-receipt/v2"
    elif damage == "gate-version":
        gate["version"] = True
    elif damage == "kernel-version":
        kernel["version"] = 2
    elif damage == "wrong-item":
        receipt["item"] = "OTHER"
    elif damage == "wrong-approval":
        kernel["identity"]["approval_sha256"] = "9"*64
    elif damage == "wrong-subject":
        receipt["subject"] = "bend:app/policy.bend#other"
    elif damage == "not-accepted":
        kernel.update(outcome="invalid-or-incomplete", accepted_laws=[])
    elif damage == "failed-suite":
        gate["suite"] = "1 failed"
    elif damage == "blocking-finding":
        gate["rules"]["B1"] = {"mode": "block", "findings": ["blocked"]}
    gate["kernel_sha256"] = "9"*64 if damage == "kernel-digest" else digest(kernel)
    receipt["gate_sha256"] = "9"*64 if damage == "gate-digest" else digest(gate)
    with pytest.raises(ValueError) as error:
        attempts.native_decision(receipt, RECEIPT)
    assert "refuted" not in str(error.value).lower()


@pytest.mark.parametrize("options", [(), ("--lean",), ("--graph", "unused"), ("--ontology", "unused")])
def test_every_mode_checks_archive_anchors_and_all_logged_pins(receipt, tmp_path, monkeypatch, capsys, options):
    calls = []

    def lookup(repo, item, gate_sha256, commit):
        calls.append((item, gate_sha256, commit))
        assert repo == tmp_path
        if (item, gate_sha256, commit) == (ITEM, receipt["gate_sha256"], RECEIPT):
            return receipt

    archive(monkeypatch, lookup)
    good = line(receipt)
    bad = [good | {key: "9"*64} for key in good if key.endswith("_sha256")]
    bad += [good | change for change in (
        {"subject": "bend:app/other.bend#discount"}, {"base": AT}, {"tested_commit": AT}, {"head": AT, "sha": AT},
        {"sha": TESTED}, {"rule_version": True}, {"rule_version": 2}, {"verdict": "fail"}, {"acted": True})]
    log = tmp_path / "log"
    write_unchecked(log, good)
    args = ["replay", "--repo", str(tmp_path), "--record", str(log), "--item", ITEM, "--at", AT, *options]
    assert main(args) == 0 and calls == [(ITEM, receipt["gate_sha256"], RECEIPT)]
    out = capsys.readouterr().out
    assert "historical" in out and "no fresh" in out and "match" in out
    write_unchecked(log, *bad, good)
    assert main(args) != 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == len(bad) + 1
    assert all("MISMATCH" in s or "ERROR" in s for s in out[:-1]), out
    assert "match" in out[-1] and any(k == (ITEM, receipt["gate_sha256"], AT) for k in calls)


@pytest.mark.parametrize("damage", ["missing", "unreadable", "changed-envelope"])
def test_unavailable_or_corrupt_history_is_not_a_verdict_about_the_theorem(receipt, tmp_path, monkeypatch, damage):
    log = tmp_path / "log"
    attempts.append(log, line(receipt))

    def lookup(*args):
        if damage == "unreadable":
            raise OSError("archived diagnostics unreadable")
        if damage == "changed-envelope":
            return receipt | {"domain": "another domain"}
        return None

    archive(monkeypatch, lookup)
    out, code = replay.replay(tmp_path, log, ITEM, AT)
    assert code != 0 and ("MISMATCH" in out[0] or "ERROR" in out[0])
    assert "historical" in out[0] and "no fresh" in out[0]
    assert "refuted" not in out[0].lower() and "theorem is false" not in out[0].lower()


def test_invalid_item_or_commit_never_reaches_archive_lookup(receipt, tmp_path, monkeypatch):
    log = tmp_path / "log"
    archive(monkeypatch, lambda *args: pytest.fail("invalid arguments reached archive lookup"))
    for row in (line(receipt) | {"item": "../other", "receipt_item": "../other"},
                line(receipt) | {"head": "--option", "sha": "--option"}):
        write_unchecked(log, row)
        out, code = replay.replay(tmp_path, log, row["item"], AT, lean=True)
        assert code != 0 and "MISMATCH" in out[0]
