"""Host-side contract tests. No candidate Python or ELF is executed by these tests."""
import csv
import hashlib
import json
import time
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from ontofactory.lifecycle.integrity import check_digest
from ontofactory.pdd import bend_app_tests as gates, bend_cell as cell
from ontofactory.pdd.bend_build import BendArtifact, BendBinding, CPU_IMAGE
from test_bend_build import elf
from test_bend_manifest import TEST, load, snapshot
from test_pdd_bend import git


PYTHON = "sha256:b04758b8a2b35a5b293844628385120c34f0c936858880e439e785c9c950ea22"
GOAL = TEST + "::test_calls_policy"
OTHER = "tests/test_existing.py::test_existing"


def report(nodes, *, fail=(), phase="call", kind="assertion", rc=None, omitted=()):
    return cell.CellResult(int(bool(fail)) if rc is None else rc, json.dumps({
        "nodes": nodes, "deselected": [], "collection": [],
        "phases": [[n, p, "failed" if n in fail and p == phase else "passed"]
                   for n in nodes if n not in omitted for p in ("setup", "call", "teardown")],
        "faults": [[n, phase, kind, ""] for n in fail],
    }).encode(), b"", None)


@pytest.fixture
def case(snapshot):
    root, _ = snapshot
    git(root, "init", "-q")
    old = root / OTHER.split("::")[0]
    old.parent.mkdir(exist_ok=True)
    old.write_bytes(b"def test_existing(): assert True\n")
    (root / "store/limits.json").write_bytes(b"999")
    git(root, "add", "tests/test_existing.py", "store/limits.json")
    git(root, "commit", "-qm", "Base")
    base = git(root, "rev-parse", "HEAD").decode().strip()
    m = load(root)
    (root / "store/limits.json").write_bytes(b"1000")
    test = root / TEST
    test.write_bytes(b"def test_calls_policy(): assert True\n")
    (root / m.spec / "checks.json").write_text(json.dumps({"checks": {TEST: check_digest(test.read_bytes())}}))
    git(root, "add", ".")
    git(root, "commit", "-qm", "Head")
    revision = git(root, "rev-parse", "HEAD").decode().strip()
    data = elf()
    bound = BendArtifact(data, BendBinding(m.candidate_digest(root), revision, "1" * 64, CPU_IMAGE,
                                            "policy/io.bend", hashlib.sha256(data).hexdigest()))
    return root, m, dict(revision=revision, base=base, artifact=bound, python_image=PYTHON)


def test_real_suite_is_distinct_from_boundary_and_base_uses_git_not_the_worktree(case, monkeypatch):
    root, m, kwargs = case
    (root / OTHER.split("::")[0]).unlink()
    (root / TEST).write_text("raise RuntimeError('uncommitted')")
    calls = []

    def run(repo, work, binary, image, goals, deadline):
        assert repo == root and image == PYTHON and not work.is_relative_to(repo)
        assert (work / TEST).read_bytes() == b"def test_calls_policy(): assert True\n"
        assert (work / "tests/test_existing.py").is_file()
        assert not (work / ".git").exists() and not (work / m.spec).exists()
        calls.append(tuple(goals))
        if binary is None:
            assert not (work / "store/discount.py").exists() and (work / "tests/test_existing.py").is_file()
            assert (work / "store/limits.json").read_bytes() == b"999"
            return report([GOAL], fail=[GOAL])
        assert binary.read_bytes() == kwargs["artifact"].binary
        assert (work / "store/limits.json").read_bytes() == b"1000"
        return report([GOAL] if goals in ((GOAL,), (TEST,)) else [GOAL, OTHER])

    monkeypatch.setattr(gates, "_run_pytest", run)
    result = gates.run_application_tests(root, m, **kwargs)
    assert result.boundary == (GOAL,) and result.suite == "2 passed" and result.fail_to_pass == GOAL
    assert len(calls) >= 3
    with pytest.raises(FrozenInstanceError):
        result.fail_to_pass = OTHER


@pytest.mark.parametrize(("key", "value"), [
    ("revision", "HEAD"), ("base", "HEAD~1"), ("python_image", "python:latest"),
    ("binary", b"not ELF"), ("revision_binding", "0" * 40), ("compiler_image", "sha256:" + "1" * 64),
    ("snapshot_sha256", "9" * 64), ("binary_sha256", "2" * 64), ("entry", "proofs/a.bend"),
    ("evidence_sha256", ""), ("base", "0" * 40),
])
def test_stale_mismatched_or_mutable_input_never_starts_cell(case, monkeypatch, key, value):
    root, m, args = case
    b = args["artifact"]
    if key in args:
        args[key] = value
    elif key == "binary":
        args["artifact"] = replace(b, binary=value, binding=replace(b.binding, binary_sha256=hashlib.sha256(value).hexdigest()))
    else:
        args["artifact"] = replace(b, binding=replace(b.binding, **{key.replace("revision_binding", "revision"): value}))
    monkeypatch.setattr(gates, "_run_pytest", lambda *_: pytest.fail("unexpected container"))
    with pytest.raises(ValueError):
        gates.run_application_tests(root, m, **args)


@pytest.mark.parametrize("bad", [
    report([]), report([GOAL], omitted=[GOAL]), report([GOAL, GOAL]), report([OTHER]), report([GOAL], rc=5),
    report([GOAL], fail=[GOAL], phase="setup"), report([GOAL], fail=[GOAL], phase="teardown"),
    cell.CellResult(0, b"PASSED " + GOAL.encode(), b"", None),
    cell.CellResult(0, b"{}", b"", "timeout"),
])
def test_no_missing_duplicate_or_unrun_boundary(case, monkeypatch, bad):
    root, m, args = case
    monkeypatch.setattr(gates, "_run_pytest", lambda *_: bad)
    with pytest.raises((ValueError, RuntimeError)):
        gates.run_application_tests(root, m, **args)


@pytest.mark.parametrize("bad", [
    report([GOAL]), report([GOAL], fail=[GOAL], kind="other"),
    report([GOAL], fail=[GOAL], phase="setup"), report([GOAL], fail=[GOAL], phase="teardown"),
    report([GOAL], fail=[GOAL], rc=3), report([GOAL + "[different]"], fail=[GOAL + "[different]"]),
])
def test_infrastructure_or_a_green_base_is_not_a_witness(case, monkeypatch, bad):
    root, m, args = case
    def run(repo, work, binary, image, goals, deadline):
        return bad if binary is None else report([GOAL] if goals in ((GOAL,), (TEST,)) else [GOAL, OTHER])
    monkeypatch.setattr(gates, "_run_pytest", run)
    with pytest.raises((ValueError, RuntimeError)):
        gates.run_application_tests(root, m, **args)


def test_timeout_removes_owned_container(case, tmp_path, monkeypatch):
    root, m, _ = case
    cid = "24" * 32
    work = tmp_path / "transport" / "app"
    work.mkdir(parents=True)
    calls = []
    def capture(argv, cwd, env, deadline, limit):
        calls.append(argv[1])
        if argv[1] == "image":
            return cell.CellResult(0, (PYTHON + " linux/amd64\n").encode(), b"", None)
        if argv[1] == "run":
            assert {"--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                    "--security-opt=no-new-privileges", "--user=65534:65534", "--pids-limit=100",
                    "--memory=512m", "--memory-swap=512m", "--cpus=1", "--log-driver=none"} <= set(argv)
            mounts = [next(csv.reader([argv[i + 1]])) for i, a in enumerate(argv) if a == "--mount"]
            assert len(mounts) == 2 and all({"type=bind", "readonly", "bind-recursive=disabled"} <= set(m) for m in mounts)
            assert "target=/app" in mounts[0] and "target=/goals.json" in mounts[1]
            assert not any("docker.sock" in a for a in argv)
            assert limit <= 1024 * 1024 and 0 < deadline - time.monotonic() <= 30
            Path(argv[argv.index("--cidfile") + 1]).write_text(cid)
            return cell.CellResult(None, b"", b"", "timeout")
        assert argv[1:] == ["rm", "--force", "--volumes", cid]
        return cell.CellResult(0, b"", b"", None)
    monkeypatch.setattr(cell, "_capture", capture)
    monkeypatch.setattr(cell, "_docker_cli", lambda *_: tmp_path / "docker")
    with pytest.raises(RuntimeError, match="timeout"):
        gates._run_pytest(root, work, None, PYTHON, (GOAL,), time.monotonic() + 30)
    assert calls == ["image", "run", "rm"]


def test_head_must_also_pass_in_same_file_isolation_as_base(case, monkeypatch):
    root, m, args = case
    def run(repo, work, binary, image, goals, deadline):
        if goals == (TEST,):
            return report([GOAL], fail=[GOAL])  # Fails alone, even at head.
        return report([GOAL] if goals == (GOAL,) else [GOAL, OTHER])
    monkeypatch.setattr(gates, "_run_pytest", run)
    with pytest.raises(RuntimeError):
        gates.run_application_tests(root, m, **args)


def test_all_concrete_frozen_cases_must_run_in_the_suite(case, monkeypatch):
    root, m, args = case
    a, b = [GOAL + s for s in ("[0]", "[1]")]
    def run(repo, work, binary, image, goals, deadline):
        if goals == (GOAL,):
            return report([a, b])
        if goals == (TEST,):
            return report([a], fail=[] if binary is not None else [a])
        return report([a, OTHER])
    monkeypatch.setattr(gates, "_run_pytest", run)
    with pytest.raises(RuntimeError):
        gates.run_application_tests(root, m, **args)


@pytest.mark.parametrize("change", ["absent-freeze", "different-freeze", "link", "configured-command"])
def test_unsupported_git_inputs_fail_before_execution(case, monkeypatch, change):
    root, m, args = case
    freeze = root / m.spec / "checks.json"
    if change == "absent-freeze":
        git(root, "rm", "-q", "--", f"{m.spec}/checks.json")
    elif change == "different-freeze":
        freeze.write_text('{"checks":{}}')
        git(root, "add", ".")
    elif change == "link":
        # A harmless Git symlink entry. No link is ever created or followed on the host.
        oid = git(root, "rev-parse", "HEAD:" + TEST).decode().strip()
        git(root, "update-index", "--add", "--cacheinfo", f"120000,{oid},tests/suite-link")
    else:
        (root / ".ontofactory").mkdir()
        (root / ".ontofactory/config.toml").write_text('[tests]\ncommand = "unsupported fixture command"\n')
        git(root, "add", ".ontofactory")
    git(root, "commit", "-qm", "Application gate preflight fixture")
    args["revision"] = git(root, "rev-parse", "HEAD").decode().strip()
    b = args["artifact"]
    args["artifact"] = replace(b, binding=replace(b.binding, revision=args["revision"]))
    monkeypatch.setattr(gates, "_run_pytest", lambda *_: pytest.fail("unexpected container"))
    with pytest.raises(ValueError, match="missing|frozen|regular Git blob|custom test commands"):
        gates.run_application_tests(root, m, **args)


def test_head_change_during_base_run_never_returns_evidence(case, monkeypatch):
    root, m, args = case
    def run(repo, work, binary, image, goals, deadline):
        if binary is None:
            git(root, "commit", "--allow-empty", "-qm", "New HEAD")
            return report([GOAL], fail=[GOAL])
        return report([GOAL] if goals else [GOAL, OTHER])
    monkeypatch.setattr(gates, "_run_pytest", run)
    with pytest.raises(ValueError, match="HEAD"):
        gates.run_application_tests(root, m, **args)
