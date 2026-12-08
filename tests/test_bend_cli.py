"""Direct CLI dispatch is not authoring, a host Python proof, or a canonical receipt write."""
import json

import pytest

from ontofactory import cli
from ontofactory.lifecycle.checkout_lease import checkout_lease
from ontofactory.pdd import bend_manifest
from test_bend_state import approve, paths


@pytest.fixture
def enrolled(paths, monkeypatch):
    repo, home = paths
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(cli, "_prove", lambda *a, **k: pytest.fail("ran the legacy prover"))
    monkeypatch.setattr(cli, "_runner", lambda *a, **k: pytest.fail("entered authoring"))
    (repo / "specs/SALE/decision-cards.md").write_text("## D1: Apply this policy?\n\nAnswer: Yes\nApproved by: fixture\n")
    return repo


def invoke(repo, capsys, *args):
    code = cli.main([*args, "--repo", str(repo)])
    out, err = capsys.readouterr()
    return code, out, err


@pytest.mark.parametrize("args", [("prove", "SALE"), ("prove", "--ci"), ("prove", "--ci", "SALE"),
                                  ("receipt", "SALE")])
def test_direct_commands_obey_shared_checkout_lock(enrolled, capsys, args):
    with checkout_lease(enrolled):
        code, out, err = invoke(enrolled, capsys, *args)
    assert code == 1
    assert "SALE: Bend verification is required; another writer holds the checkout lease:" in out + err
    assert not (enrolled / "factory-runs").exists()


@pytest.mark.parametrize("prior", [False, True])
def test_receipt_requires_protected_approval_and_never_uses_local_receipts(enrolled, capsys, prior):
    spec = enrolled / "specs/SALE"
    local = {spec / "receipt.md": b"local display only\n", spec / "receipt.json": b'{"outcome":"passed"}\n'}
    if prior:
        for path, data in local.items():
            path.write_bytes(data)
    code, out, err = invoke(enrolled, capsys, "receipt", "SALE")
    assert code == 1 and not out
    assert err.strip() == "SALE: Bend verification is required; a matching reviewed Bend law approval is required"
    for path, data in local.items():
        if prior:
            assert path.read_bytes() == data
        else:
            assert not path.exists()


@pytest.mark.parametrize("args", [
    ("prove", "SALE", "--method", "symbolic"),
    ("prove", "--ci", "SALE", "--no-trusted-run"),
    ("prove", "--ci", "--method", "sampled"),
    ("receipt", "SALE", "--method", "exhaustive"),
])
def test_native_options_reach_the_shared_gate_and_cannot_skip_checks(enrolled, capsys, args):
    approve(enrolled, None)  # matching review and grant in the disposable operator home
    code, out, err = invoke(enrolled, capsys, *args)
    assert code == 1
    assert (out + err).strip() == (
        "SALE: Bend verification is required; Bend requires the independent kernel and all boundary tests; no overrides")
    assert not (enrolled / "specs/SALE/receipt.json").exists()


@pytest.mark.parametrize("names", [[], ["PY-1"], ["SALE", "PY-1", "SALE"]])
def test_ci_forces_every_operator_enrollment_after_candidate_deletion(enrolled, monkeypatch, capsys, names):
    # No in-checkout enrollment or manifest for either protected item.
    (enrolled / ".ontofactory/config.toml").unlink()
    (enrolled / "specs/SALE/bend.json").unlink()
    legacy = enrolled / "specs/PY-1"
    legacy.mkdir()
    (legacy / "contracts.py").write_text("# ordinary Python spec marker\n")
    registry = enrolled.parent / "enrollments.json"
    registry.write_text(json.dumps({str(enrolled.resolve()): ["SALE", "SHIP"]}))
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", registry)
    code, out, _ = invoke(enrolled, capsys, "prove", "--ci", *names)
    assert code == 1
    assert sorted(line.split(":", 1)[0] for line in out.splitlines()) == ["PY-1", "SALE", "SHIP"]
    for item in ("SALE", "SHIP"):
        assert f"{item}: Bend verification is required; missing specs/{item}/bend.json" in out
    assert "no isolated legacy prover for a Bend checkout" in out


@pytest.mark.parametrize("args", [
    ("prove", "--ci"), ("prove", "--ci", "PY-1", "SALE"), ("prove", "--ci", "PY-1"), ("receipt", "PY-1"),
])
def test_unenrolled_manifest_never_allows_legacy_execution_in_the_same_checkout(enrolled, capsys, args):
    (enrolled / ".ontofactory/config.toml").unlink()
    legacy = enrolled / "specs/PY-1"
    legacy.mkdir()
    (legacy / "contracts.py").touch()
    code, out, err = invoke(enrolled, capsys, *args)
    assert code == (1 if args[0] == "prove" else 2)
    if "SALE" in args or args == ("prove", "--ci"):
        assert "SALE: Bend verification is required; missing or mismatched enrollment" in out
    assert "no isolated legacy prover for a Bend checkout" in out + err


@pytest.mark.parametrize("command", ["prove", "receipt"])
@pytest.mark.parametrize("cell", ["false", "true"])
def test_named_legacy_commands_do_not_run_candidate_python_in_bend_checkout(enrolled, capsys, command, cell):
    with (enrolled / ".ontofactory/config.toml").open("a") as stream:
        stream.write(f"\n[engine]\ncell = {cell}\n")
    code, out, err = invoke(enrolled, capsys, command, "PY-1")
    assert code == (1 if command == "prove" else 2)
    assert "no isolated legacy prover for a Bend checkout" in out + err
    assert not (enrolled / "specs/PY-1/receipt.json").exists()
