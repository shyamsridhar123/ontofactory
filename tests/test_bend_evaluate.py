"""The campaign must not convert stale data, missing work, or an infrastructure failure into acceptance."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def driver():
    spec = importlib.util.spec_from_file_location("campaign_driver", ROOT / "tools/bend_evaluate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fingerprint_uses_committed_bytes_not_a_clean_status_hint(driver, tmp_path):
    repo = tmp_path / "factory"
    repo.mkdir()
    def git(*args):
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=Test", "-c",
                        "user.email=t@example.invalid", "-c", "core.hooksPath=", "-C", str(repo), *args],
                       check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    git("init", "-q")
    path = repo / "tools/fixture.py"
    path.parent.mkdir()
    path.write_bytes(b"fixture = 1\n")
    git("add", ".")
    git("commit", "-qm", "fixed inputs")
    identity = driver.fingerprint(repo)
    assert len(identity["factory_commit"]) == 40 and len(identity["inputs_sha256"]) == 64
    git("update-index", "--assume-unchanged", "tools/fixture.py")
    path.write_bytes(b"fixture = 2\n")
    with pytest.raises(ValueError, match="committed"):
        driver.fingerprint(repo)
    path.write_bytes(b"fixture = 1\n")
    (repo / "tools/extra.py").write_text("extra = True\n")
    with pytest.raises(ValueError, match="untracked"):
        driver.fingerprint(repo)
    git("add", "tools/extra.py")
    with pytest.raises(ValueError, match="index"):
        driver.fingerprint(repo)


def test_output_refuses_to_reuse_an_old_run(driver, tmp_path):
    destination = tmp_path / "run"
    destination.mkdir()
    marker = destination / "campaign.json"
    marker.write_bytes(b'{"status":"passed"}')
    with pytest.raises((ValueError, FileExistsError)):
        driver.reserve_output(destination, ROOT)
    assert marker.read_bytes() == b'{"status":"passed"}'


def test_documented_relative_sibling_output_works(driver, tmp_path, monkeypatch):
    repo = tmp_path / "factory"
    repo.mkdir()
    (repo / ".git").mkdir()
    monkeypatch.chdir(repo)
    assert driver.reserve_output("../fresh-results", repo) == (tmp_path / "fresh-results").resolve()


def test_junit_refuses_missing_failed_skipped_and_duplicate_cases(driver, tmp_path):
    from bend_eval_regressions import read_suite
    report = tmp_path / "report.xml"
    def xml(cases, n=1, failures=0, skipped=0):
        report.write_text(f'<testsuites><testsuite tests="{n}" errors="0" failures="{failures}" skipped="{skipped}">'
                          + cases + '</testsuite></testsuites>')
    good = '<testcase classname="test_x" name="test_good"/>'
    xml(good)
    assert read_suite(report, required={"test_x.test_good"}, allowed_skips=set(), minimum=1)["passed"] == 1
    for parts in [(good, 1, 0, 0), (good + good, 2, 0, 0),
                  ('<testcase classname="test_x" name="test_other"><failure/></testcase>', 1, 1, 0),
                  ('<testcase classname="test_x" name="test_other"><skipped/></testcase>', 1, 0, 1)]:
        xml(*parts)
        with pytest.raises(ValueError):
            read_suite(report, required={"test_x.test_other"}, allowed_skips=set(), minimum=1)


def test_windows_tier_preserves_parameterized_test_ids(driver, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import bend_eval_regressions as tier
    cases = {"test_probe.test_batch[.cmd]", "test_probe.test_batch[.bat]"}
    monkeypatch.setattr(tier, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(tier, "CORE_SKIPS", cases)
    calls = []

    def capture(argv, cwd, *_):
        if argv[3] == "-c":
            data = json.dumps([str(cwd), ['space and quote "', "two words"], False]).encode()
            return tier.cell.CellResult(23, data, b"", None)
        calls.append(argv)
        return tier.cell.CellResult(0, b"", b"", None)

    monkeypatch.setattr(tier.cell, "_capture", capture)
    monkeypatch.setattr(tier, "read_suite", lambda *a, **k: {"passed": len(k["required"])})
    result = tier._windows(ROOT, tmp_path, tmp_path, {})
    assert result["passed"] == 2
    assert calls[0][-2:] == [str(ROOT / "tests/test_probe.py") + "::" + case.split(".", 1)[1]
                             for case in sorted(cases)]


def test_failed_measurement_is_retained_and_never_reported_as_a_pass(driver, tmp_path, monkeypatch):
    dest = tmp_path / "run"
    monkeypatch.setattr(driver, "source_identity", lambda *_: {"factory_commit": "a"*40, "inputs_sha256": "b"*64})
    def unavailable(*_):
        raise RuntimeError("pinned checker unavailable")
    monkeypatch.setattr(driver, "native_phase", unavailable)
    assert driver.execute(ROOT, dest, None) == 1
    result = json.loads((dest / "campaign.json").read_text())
    assert result["local_status"] == "failed" and result["failed_phase"] == "native"
    assert result["live_status"] == "not-run" and "unavailable" in result["error"]


def test_wrong_measured_verdict_is_preserved_instead_of_green(driver, tmp_path, monkeypatch):
    dest = tmp_path / "run"
    monkeypatch.setattr(driver, "source_identity", lambda *_: {"factory_commit": "a"*40, "inputs_sha256": "b"*64})
    unexpected = {"image": "unreviewed", "workloads": {"discount": {"outcome": "kernel-accepted"}}}
    monkeypatch.setattr(driver, "native_phase", lambda *_: unexpected)
    assert driver.execute(ROOT, dest, None) == 1
    result = json.loads((dest / "campaign.json").read_bytes())
    assert result["failed_phase"] == "native" and result["local_status"] == "failed"
    assert json.loads((dest / "native/result.json").read_bytes()) == unexpected
    assert result["reports"]["native"]["sha256"] == driver._sha((dest / "native/result.json").read_bytes())


@pytest.mark.parametrize("change", ["wrong-subject", "wrong-law", "different-repeat", "hole-passed", "stale-binary"])
def test_native_summary_rejects_unexpected_or_nonreproducible_success(driver, change):
    rows = {}
    for name, laws in driver.LAWS.items():
        good = dict(outcome="kernel-accepted", laws=laws, wall_s=.1, snapshot_sha256="b"*64, kernel_sha256="c"*64)
        rows[name] = dict(first=good.copy(), repeat=good.copy(), mutant=dict(outcome="invalid-or-incomplete",
                          laws=[], wall_s=.2, snapshot_sha256="d"*64), approval_sha256="a"*64, proof_bytes=40,
                          proof_lines=2, profile=dict(cpu_s=.01, peak_rss_kib=100, scope="fixture"))
    rows["discount"]["builds"] = [dict(wall_s=.2, binary_sha256="f"*64) for _ in range(2)]
    report = {"image": driver.CPU_IMAGE, "workloads": rows}
    driver.validate_native(report)
    if change == "wrong-subject":
        rows["discount"]["mutant"]["snapshot_sha256"] = rows["discount"]["first"]["snapshot_sha256"]
    elif change == "wrong-law":
        rows["access"]["first"]["laws"] = ["right_zero"]
    elif change == "different-repeat":
        rows["natural"]["repeat"]["kernel_sha256"] = "e"*64
    elif change == "hole-passed":
        rows["natural"]["mutant"]["outcome"] = "kernel-accepted"
    else:
        rows["discount"]["builds"][1]["binary_sha256"] = "1"*64
    with pytest.raises(ValueError):
        driver.validate_native(report)


def test_python_capture_index_is_required_and_partial_index_survives_failure(driver, tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="missing"):
        driver._raw_artifacts("python", {"artifacts": {}}, tmp_path)
    dest = tmp_path / "run"
    monkeypatch.setattr(driver, "source_identity", lambda *_: {"factory_commit": "a"*40})
    monkeypatch.setattr(driver, "native_phase", lambda *_: {})
    monkeypatch.setattr(driver, "validate_native", lambda *_: None)
    monkeypatch.setattr(driver, "_raw_artifacts", lambda *_: {})
    def broken(root, work):
        (work / "cells").mkdir()
        (work / "cells/artifacts.json").write_bytes(b"{}")
        raise RuntimeError("malformed fixture output")
    monkeypatch.setattr(driver, "python_phase", broken)
    assert driver.execute(ROOT, dest, None) == 1
    result = json.loads((dest / "campaign.json").read_bytes())
    assert result["local_status"] == "failed" and result["partial_work_directory"] == "python"
    assert result["partial_python_index"] == {"path": "python/cells/artifacts.json", "sha256": driver._sha(b"{}")}
