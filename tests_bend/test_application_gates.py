"""Observable gates on local pinned Linux images; all candidate Python stays in Docker."""
import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from ontofactory.lifecycle.integrity import check_digest
from ontofactory.pdd.bend import check_bend
from ontofactory.pdd import bend_app_tests as gates
from ontofactory.pdd.bend_app_tests import run_application_tests
from ontofactory.pdd.bend_build import CPU_IMAGE, build_bend
from ontofactory.pdd.bend_manifest import load_manifest


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/bend_discount"
PYTHON = "sha256:b04758b8a2b35a5b293844628385120c34f0c936858880e439e785c9c950ea22"
WITNESS = "tests/test_bridge.py::test_discount_boundaries"


def git(root, *args):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=",
                                    "-c", "commit.gpgsign=false", "-c", "user.name=Fixture",
                                    "-c", "user.email=fixture@example.invalid", "-C", str(root), *args],
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).decode().strip()


@pytest.fixture(scope="module")
def releases(tmp_path_factory):
    root = tmp_path_factory.mktemp("application") / "shop"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "commit", "--allow-empty", "-qm", "No app yet")
    absent = git(root, "rev-parse", "HEAD")
    m = load_manifest(EXAMPLE, "specs", "SALE")
    for path in (*m.approved_files, *m.candidate_files):
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EXAMPLE / path, dest)
    git(root, "add", "bridge.py")
    git(root, "commit", "-qm", "Adapter exists, native feature not yet implemented")
    adapter_only = git(root, "rev-parse", "HEAD")
    policy = root / m.subject
    before = policy.read_bytes()
    assert before.count(b"U32.is_le(") == 1
    policy.write_bytes(before.replace(b"U32.is_le(", b"U32.is_lt("))
    git(root, "add", "app", "bridge.py")
    git(root, "commit", "-qm", "Existing implementation excludes the threshold")
    previous = git(root, "rev-parse", "HEAD")
    policy.write_bytes(before)
    (root / m.spec / "checks.json").write_text(json.dumps({
        "checks": {p: check_digest((root / p).read_bytes()) for p in m.boundary_files}}))

    # Benign visibility/flags probe, no real credential reads or host writes.
    (root / "factory-runs").mkdir()
    (root / "factory-runs" / "sentinel.py").write_text("PRIVATE_FIXTURE = True\n")
    (root / "untracked-sentinel.py").touch()
    # Not a pytest default filename and not in bend.json: only genuine suite discovery finds it.
    (root / "pytest.ini").write_text("[pytest]\npython_files = test_*.py scenario_*.py\naddopts = -q\n")
    probe = root / "tests" / "scenario_environment.py"
    probe.write_text("""import os
from pathlib import Path

record_visible_at_import = Path('/app/factory-runs/sentinel.py').exists()

def test_repository_probe():
    assert not record_visible_at_import
    assert os.geteuid() == 65534
    assert os.statvfs('/app').f_flag & os.ST_RDONLY
    assert os.statvfs('/policy').f_flag & os.ST_RDONLY
    assert os.statvfs('/').f_flag & os.ST_RDONLY
    assert os.environ['HOME'] == '/tmp'
    assert 'ONTOFACTORY_GATE_SENTINEL' not in os.environ
    assert set(os.listdir('/sys/class/net')) == {'lo'}
    for path in ('/var/run/docker.sock', '/app/.git', '/app/factory-runs', '/app/specs',
                 '/app/untracked-sentinel.py', '/root/.ontofactory'):
        assert not os.path.exists(path)
    assert Path('/tmp').is_dir()
""")
    git(root, "add", "specs", "proofs", "tests", "factory-runs", "app", "pytest.ini")
    git(root, "commit", "-qm", "Verified head and independent regression")
    revision = git(root, "rev-parse", "HEAD")
    m = load_manifest(root, "specs", "SALE")
    approval = m.approval_digest(root)
    checked = check_bend(root, m, revision=revision, expected_approval=approval, image=CPU_IMAGE)
    data = checked.evidence.to_bytes()
    artifact = build_bend(root, m, revision=revision, evidence=data,
                          host_record_sha256=hashlib.sha256(data).hexdigest(),
                          expected_approval=approval, image=CPU_IMAGE, entry="app/main.bend")
    return root, m, dict(revision=revision, python_image=PYTHON, artifact=artifact), (absent, previous, adapter_only), data


@pytest.mark.parametrize("base_index", [0, 1, 2], ids=["absent-product", "independently-compiled-base", "adapter-only"])
def test_real_prechange_product_against_frozen_head_checks(releases, base_index, monkeypatch):
    root, m, args, bases, _ = releases
    monkeypatch.setenv("ONTOFACTORY_GATE_SENTINEL", "harmless-host-only-marker")
    base_runs = []
    actual = gates._run_pytest
    def observe(repo, work, binary, image, goals, deadline):
        run = actual(repo, work, binary, image, goals, deadline)
        if work.name == "base-app":
            digest = hashlib.sha256(binary.read_bytes()).hexdigest() if binary is not None else None
            base_runs.append((digest, gates._observed(run)))
        return run
    monkeypatch.setattr(gates, "_run_pytest", observe)
    result = run_application_tests(root, m, **args, base=bases[base_index])
    assert set(result.boundary) == {test for _, group in m.boundary_tests for test in group}
    assert result.fail_to_pass == WITNESS
    assert result.suite == "29 passed"  # includes the non-manifest repository test
    (digest, observation), = base_runs
    if base_index == 0:
        assert digest is None and not observation["nodes"]
        assert observation["faults"] == [["tests/test_bridge.py", "collect", "missing-module", "bridge"]]
    elif base_index == 1:
        assert digest and digest != args["artifact"].binding.binary_sha256
        assert len(observation["nodes"]) == 9
        assert observation["faults"] == [[WITNESS + "[1000-False-True]", "call", "assertion", ""]]
    else:
        assert digest is None and len(observation["nodes"]) == len(observation["faults"]) == 9
        assert all(f[1:] == ["call", "missing-program", "bridge.py"] for f in observation["faults"])


def test_nonmanifest_repository_regression_blocks_a_real_accepted_artifact(releases, tmp_path):
    source, m, _, bases, evidence = releases
    root = tmp_path / "shop"
    git(tmp_path, "clone", "--local", "--no-hardlinks", str(source), str(root))
    with (root / "tests/scenario_environment.py").open("a", encoding="utf-8") as f:
        f.write("\ndef test_repository_regression(): assert False\n")
    git(root, "commit", "-qam", "Unrelated repository regression")
    revision = git(root, "rev-parse", "HEAD")
    artifact = build_bend(root, m, revision=revision, image=CPU_IMAGE, entry="app/main.bend",
                          evidence=evidence, expected_approval=m.approval_digest(root),
                          host_record_sha256=hashlib.sha256(evidence).hexdigest())
    with pytest.raises(RuntimeError, match="scenario_environment.py::test_repository_regression"):
        run_application_tests(root, m, revision=revision, base=bases[0], artifact=artifact, python_image=PYTHON)


@pytest.mark.parametrize(("body", "category"), [
    ("import pytest\n@pytest.mark.skip(reason='fixture')\ndef test_probe(): pass", "skipped"),
    ("import pytest\n@pytest.mark.xfail\ndef test_probe(): assert False", "xfail"),
    ("def test_probe(missing_fixture): pass", "setup"),
    ("import unavailable_fixture_dependency\ndef test_probe(): pass", "collection"),
    ("def test_probe(): assert False", "assertion"),
])
def test_real_pytest_nonpassing_phases_do_not_become_success_or_infrastructure_witnesses(tmp_path, body, category):
    work = tmp_path / "app"
    work.mkdir()
    file = "test_probe.py"
    (work / file).write_text(body + "\n", encoding="utf-8")
    node = file + "::test_probe"
    run = gates._run_pytest(tmp_path, work, None, PYTHON, (file,), time.monotonic() + 45)
    with pytest.raises(RuntimeError):
        gates._passing(run, [node])
    if category == "assertion":
        assert gates._witness(run, file, [node], {node}, {"bridge"}, {"bridge"}, True, {"bridge.py"}) == node
    else:
        with pytest.raises(RuntimeError):
            gates._witness(run, file, [node], {node}, {"bridge"}, {"bridge"}, True, {"bridge.py"})
