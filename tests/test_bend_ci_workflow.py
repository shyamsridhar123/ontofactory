"""Factory regression controls. The real compiler and kernel run via tools/bend_ci.py verify."""
import hashlib
import importlib.util
import re
import shutil
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ci(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec = importlib.util.spec_from_file_location("bend_ci", ROOT / "tools/bend_ci.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_linux_workflow_must_acquire_then_verify_without_release_authority():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = re.search(r"^  bend-regression:\n(.*?)(?=^  [\w-]+:\n|\Z)", workflow, re.M | re.S)
    assert job, "no Linux Bend regression job"
    body = job[1]
    assert "runs-on: ubuntu-24.04" in body
    assert re.search(r"^permissions:\n  contents: read\n\njobs:\n", workflow, re.M)
    assert "permissions:" not in body
    assert re.search(r"uses: actions/checkout@[a-f0-9]{40}\b", body)
    assert "persist-credentials: false" in body
    assert re.findall(r"^\s+run: (.+)$", body, re.M) == [
        "python3 -I -B tools/bend_ci.py acquire", "python3 -I -B tools/bend_ci.py verify",
    ]
    assert not re.search(r"^\s*(if:|continue-on-error:|environment:)|secrets\.|pull_request_target", body, re.M)


@pytest.mark.parametrize("fault", [None, "archive", "commit"])
def test_clean_acquisition_checks_bytes_before_pulling_only_pinned_bases(ci, tmp_path, monkeypatch, fault):
    cache = tmp_path / "cache"
    monkeypatch.setattr(ci.image, "CACHE", cache)
    assets = {k: k.encode("ascii") for k in ci.image.ARCHIVES}
    monkeypatch.setattr(ci.image, "ARCHIVES", {k: hashlib.sha256(v).hexdigest() for k, v in assets.items()})
    monkeypatch.setattr(ci.image, "executable", str)
    commit = ci.image.UPSTREAM if fault != "commit" else "0" * 40
    monkeypatch.setattr(ci, "_git", lambda *_: (commit + "\n").encode())
    calls = []

    def transport(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "curl":
            path = Path(argv[argv.index("--output") + 1])
            assert argv[-1] == ci.ASSETS[path.name]
            path.write_bytes(b"corrupt" if fault == "archive" else assets[path.name])

    monkeypatch.setattr(ci.image, "run", transport)
    if fault:
        with pytest.raises(ValueError, match="SHA256 mismatch" if fault == "archive" else "wrong upstream"):
            ci.acquire("docker")
        assert not any(a[0] == "docker" for a in calls)
    else:
        ci.acquire("docker")
        assert [a for a in calls if a[0] == "docker"] == [
            ["docker", "pull", "--platform=linux/amd64", base] for base in ci.image.BASES
        ]
        assert any("fetch" in a and a[-1] == ci.image.UPSTREAM for a in calls)
        assert {p.name: p.read_bytes() for p in (cache / "downloads").iterdir()} == assets


def test_acquire_leaves_existing_cache_untouched(ci, tmp_path, monkeypatch):
    monkeypatch.setattr(ci.image, "CACHE", tmp_path)
    monkeypatch.setattr(ci.image, "run", lambda *_: pytest.fail("must not fetch or pull"))
    with pytest.raises(ValueError, match="new, unlinked cache"):
        ci.acquire("docker")


def test_reference_requirements_are_not_approved_from_the_input(ci, tmp_path):
    shutil.copytree(ROOT / "examples/bend_discount", tmp_path / "example")
    root = tmp_path / "example"
    ci.check_reference_spec(root)
    law = root / "specs/SALE/LAWS.bend"
    law.write_bytes(law.read_bytes().replace(b"1000", b"1001"))
    with pytest.raises(ValueError, match="reference spec"):
        ci.check_reference_spec(root)


def test_mutant_changes_only_the_threshold_and_never_silently_disappears(ci):
    valid = (ROOT / "examples/bend_discount/app/policy.bend").read_bytes()
    mutant = ci.threshold_mutant(valid)
    assert mutant != valid and mutant.replace(b"U32.is_lt(", b"U32.is_le(") == valid
    for unsupported in (mutant, valid + valid):
        with pytest.raises(ValueError, match="threshold"):
            ci.threshold_mutant(unsupported)


@pytest.mark.parametrize(("exitcode", "error", "stderr"), [
    (0, None, b""), (1, "timeout", b""), (125, None, b"missing image"),
    (1, None, b"SOME PROOFS FAIL\nError: unrelated PROOF.bend diagnostic\n"),
])
def test_missing_tool_or_unrelated_failure_is_not_a_passing_negative_control(ci, tmp_path, monkeypatch,
                                                                              exitcode, error, stderr):
    shutil.copytree(ROOT / "examples/bend_discount/app", tmp_path / "app")
    results = iter([ci.cell.CellResult(0, b'{"version":1,"laws":["approved_allowed","unapproved_limit"]}\n', b"", None),
                    ci.cell.CellResult(exitcode, b"", stderr, error)])
    monkeypatch.setattr(ci.cell, "run_bend_cell", lambda *_: next(results))
    with pytest.raises(RuntimeError, match="proof failure"):
        ci.check_mutant(tmp_path, "image")
