"""Verify, build and run the reference application without importing its Python on the operator host."""
import csv
import hashlib
import io
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from ontofactory.pdd import bend_cell as cell
from ontofactory.pdd.bend import _copy_blobs, check_bend
from ontofactory.pdd.bend_build import CPU_IMAGE, build_bend
from ontofactory.pdd.bend_evidence import BendOutcome
from ontofactory.pdd.bend_manifest import load_manifest


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/bend_discount"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VALIDATED_PYTHON_IMAGE = "sha256:b04758b8a2b35a5b293844628385120c34f0c936858880e439e785c9c950ea22"
DECISIONS = ("tests/test_bridge.py::test_discount_boundaries",
             "tests/test_oracle.py::test_real_component_agrees_with_reference_only_on_shared_domain")


def git(root, *args):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=",
                                    "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                    "-C", str(root), *args], creationflags=HIDDEN).decode().strip()


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    # The uncommitted reference example becomes a private Git fixture. Do not copy
    # unrelated checkout files, configs, test plugins or developer environments.
    root = tmp_path_factory.mktemp("discount-release") / "store"
    example = load_manifest(EXAMPLE, "specs", "SALE")
    for path in (*example.approved_files, *example.candidate_files):
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EXAMPLE / path, dest)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Reference candidate")
    revision = git(root, "rev-parse", "HEAD")
    m = load_manifest(root, "specs", "SALE")
    approved = m.approval_digest(root)
    verified = check_bend(root, m, revision=revision, expected_approval=approved, image=CPU_IMAGE)
    assert verified.evidence.outcome == BendOutcome.KERNEL_ACCEPTED, verified.diagnostics
    data = verified.evidence.to_bytes()
    built = build_bend(root, m, revision=revision, image=CPU_IMAGE, entry="app/main.bend",
                       expected_approval=approved, evidence=data, host_record_sha256=hashlib.sha256(data).hexdigest())
    assert built.binding.snapshot_sha256 == verified.evidence.identity.snapshot_sha256
    assert built.binding.revision == revision and built.binding.compiler_image == CPU_IMAGE
    assert built.binding.binary_sha256 == hashlib.sha256(built.binary).hexdigest()
    return root / ".git", m, built


def _bind(source, target):
    record = io.StringIO(newline="")
    csv.writer(record).writerow(("type=bind", f"source={source}", f"target={target}", "readonly",
                                 "bind-recursive=disabled"))
    return record.getvalue().removesuffix("\r\n")


def _run_pytest(inputs, program, digest, goals):
    python_image = os.environ.get("ONTOFACTORY_TEST_PYTHON_IMAGE", VALIDATED_PYTHON_IMAGE)
    if not re.fullmatch("sha256:[0-9a-f]{64}", python_image):
        raise ValueError("the operator must supply an immutable Python runtime image ID")
    private = inputs.parent
    folders = [Path(p).resolve() for p in os.get_exec_path() if Path(p).is_absolute()]
    folders = [p for p in folders if cell._outside_inputs(p, private)]
    docker = cell._docker_cli(private, folders)
    assert docker is not None, "trusted Docker client required"
    env = cell.host_env()
    env.update((k, os.environ[k]) for k in cell._CLIENT_SETTINGS if k in os.environ)
    env["PATH"] = os.pathsep.join(map(str, folders))
    owner = uuid.uuid4().hex
    label, cidfile = "ontofactory.discount.owner=" + owner, private / (owner + ".cid")
    proxies = [v for k in cell._PROXIES for key in (k, k.lower()) for v in ("--env", key + "=")]
    args = [str(docker), "run", "--rm", "--label", label, "--cidfile", str(cidfile),
            "--platform=linux/amd64", "--pull=never", "--network=none", "--read-only",
            "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=100", "--memory=512m", "--memory-swap=512m", "--cpus=1",
            "--log-driver=none", "--no-healthcheck", "--workdir=/app",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
            "--mount", _bind(inputs, "/app"), "--mount", _bind(program, "/policy"),
            "--env", "DISCOUNT_POLICY_BIN=/policy", "--env", "DISCOUNT_POLICY_SHA256=" + digest,
            "--env", "HOME=/tmp", "--env", "HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis",
            "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", *proxies, "--entrypoint", "python",
            python_image, "-I", "-B", "-m", "pytest", "-p", "_hypothesis_pytestplugin",
            "-p", "no:cacheprovider", "--color=no", "--tb=short", "-q", "-rA", *goals]
    try:
        result = cell._capture(args, private, env, time.monotonic() + 180, 128 * 1024)
        assert not result.error and result.returncode in (0, 1) and cell._owned_id(cidfile), result
        return result
    except BaseException:
        # A timed-out client is not a stopped container. Limit cleanup to this run's ID or owner label.
        cell._remove_owned(docker, private, env, label, cell._owned_id(cidfile))
        raise


def _cases(result, status):
    return set(re.findall(r"^" + status + r" (tests/\S+)", result.stdout.decode(), re.MULTILINE))


def test_runtime_timeout_removes_only_its_container_id(tmp_path, monkeypatch):
    cid = "ab" * 32
    calls = []

    def capture(argv, cwd, env, deadline, limit):
        calls.append(argv[1])
        if argv[1] == "run":
            Path(argv[argv.index("--cidfile") + 1]).write_text(cid, encoding="ascii")
            return cell.CellResult(None, b"", b"", "timeout")
        assert argv[1:] == ["rm", "--force", "--volumes", cid]
        assert 0 < deadline - time.monotonic() <= 5
        return cell.CellResult(0, b"", b"", None)

    monkeypatch.setattr(cell, "_docker_cli", lambda *_: tmp_path / "docker")
    monkeypatch.setattr(cell, "_capture", capture)
    with pytest.raises(AssertionError, match="timeout"):
        _run_pytest(tmp_path / "app", tmp_path / "policy", "0" * 64, DECISIONS)
    assert calls == ["run", "rm"]


def test_artifact_through_actual_python_app(release, tmp_path):
    repo, m, built = release
    goals = tuple(goal for _, group in m.boundary_tests for goal in group)
    files = tuple(path for path in m.candidate_files if path.endswith(".py"))

    def stage(name):
        inputs = tmp_path / name
        inputs.mkdir()
        _copy_blobs(repo, built.binding.revision, files, inputs)
        if os.name != "nt":
            inputs.chmod(0o755)
            for path in inputs.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
        return inputs

    inputs = stage("app")
    program, swapped = tmp_path / "policy", tmp_path / "swapped-policy"
    for path, data in ((program, built.binary), (swapped, built.binary + b"changed")):
        path.write_bytes(data)
        path.chmod(0o755)  # The container gets a read-only mount, not the host's writable path.
    digest = built.binding.binary_sha256
    ok = _run_pytest(inputs, program, digest, goals)
    assert ok.returncode == 0, ok
    passed = _cases(ok, "PASSED")
    assert {node.partition("[")[0] for node in passed} == set(goals), ok
    assert not re.search(rb"^(SKIPPED|XFAIL|XPASS) ", ok.stdout, re.MULTILINE), ok

    decisions = {node for node in passed if node.partition("[")[0] in DECISIONS}
    assert {node.partition("[")[0] for node in decisions} == set(DECISIONS)
    wrong = _run_pytest(inputs, swapped, digest, DECISIONS)
    assert wrong.returncode == 1 and _cases(wrong, "FAILED") == decisions, wrong
    assert b"discount program digest mismatch" in wrong.stdout, wrong

    # Only this negative control changes a bound input, in a separate disposable copy.
    mutant = stage("reversed")
    bridge = mutant / "bridge.py"
    before = bridge.read_bytes()
    marker = b'return stdout == b"allow\\n"'
    assert before.count(marker) == 1
    bridge.write_bytes(before.replace(marker, b'return stdout == b"deny\\n"'))
    reversed_decision = _run_pytest(mutant, program, digest, DECISIONS)
    assert reversed_decision.returncode == 1 and _cases(reversed_decision, "FAILED") == decisions, reversed_decision
    assert b"assert False is True" in reversed_decision.stdout
    assert b"assert True is False" in reversed_decision.stdout


def test_off_by_one_policy_is_rejected_with_unchanged_laws(release, tmp_path):
    repo, m, built = release
    root = tmp_path / "store"
    _copy_blobs(repo, built.binding.revision, (*m.approved_files, *m.candidate_files), root)
    approved = m.approval_digest(root)
    subject = root / m.subject
    text = subject.read_text(encoding="utf-8")
    correct = "U32.is_le(basis_points, 1000)"
    assert correct in text
    subject.write_text(text.replace(correct, "U32.is_lt(basis_points, 1000)"), encoding="utf-8", newline="\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Incorrect threshold")
    result = check_bend(root, m, revision=git(root, "rev-parse", "HEAD"), expected_approval=approved,
                        image=CPU_IMAGE)
    assert result.evidence.outcome == BendOutcome.INVALID_OR_INCOMPLETE, result.diagnostics
    assert not result.evidence.accepted_laws


def test_detached_runtime_cannot_bind_an_accepted_proof(release, tmp_path):
    repo, m, built = release
    root = tmp_path / "store"
    _copy_blobs(repo, built.binding.revision, (*m.approved_files, *m.candidate_files), root)
    approved = m.approval_digest(root)
    entry = root / "app/main.bend"
    text = entry.read_text(encoding="utf-8")
    text = text.replace("import ./policy.bend as Policy\n", "")
    text = text.replace("def decision(basis_points:", "def decision(+basis_points:")
    text = text.replace("Policy.permit(basis_points, approved)",
                        "Bool.or(approved, Bool.or(U32.is_le(basis_points, 1000), U32.is_eq(basis_points, 4242)))")
    entry.write_text(text, encoding="utf-8", newline="\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Disconnected runtime negative control")
    revision = git(root, "rev-parse", "HEAD")
    checked = check_bend(root, m, revision=revision, expected_approval=approved, image=CPU_IMAGE)
    assert checked.evidence.outcome == BendOutcome.KERNEL_ACCEPTED, checked.diagnostics
    evidence = checked.evidence.to_bytes()
    with pytest.raises(ValueError, match="reviewed delegation"):
        build_bend(root, m, revision=revision, image=CPU_IMAGE, entry="app/main.bend",
                   expected_approval=approved, evidence=evidence,
                   host_record_sha256=hashlib.sha256(evidence).hexdigest())
