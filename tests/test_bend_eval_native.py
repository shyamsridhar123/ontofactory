"""Fast host checks only. The campaign runs the real offline image without test doubles."""
import importlib.util
import shutil
import time
from pathlib import Path

import pytest

from ontofactory.pdd.bend_manifest import load_manifest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bend_eval_native", ROOT / "tools/bend_eval_native.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)
LAWS = {"discount": ["approved_allowed", "unapproved_limit"], "access": ["both_required"],
        "natural": ["right_zero"]}


@pytest.mark.parametrize("name", LAWS)
def test_fixed_snapshot_is_repeatable_and_only_subject_changes(tmp_path, name):
    states = []
    for run in ("one", "two"):
        repo = tmp_path / run
        m, revision = native._stage(ROOT, repo, name)
        approval = m.approval_digest(repo)
        original = {p: (repo / p).read_bytes() for p in (*m.approved_files, *m.candidate_files)}
        assert list(m.required_laws) == LAWS[name]
        assert {p.relative_to(repo).as_posix() for p in repo.rglob("*")
                if p.is_file() and ".git" not in p.parts} == original.keys()
        mutant = native._mutate(repo, m, name)
        assert revision != mutant
        assert m.approval_digest(repo) == approval
        assert [p for p, data in original.items() if (repo / p).read_bytes() != data] == [m.subject]
        states.append((revision, mutant, m.candidate_digest(repo)))
    assert states[0] == states[1]


def test_refuse_tampered_fixture_and_nonempty_workspace(tmp_path):
    fixtures = Path("tests/fixtures/bend/native/access")
    shutil.copytree(ROOT / fixtures, tmp_path / fixtures)
    m = load_manifest(tmp_path / fixtures, "specs", "ACCESS")
    (tmp_path / fixtures / m.subject).write_bytes(b"modified source\n")
    with pytest.raises(ValueError, match="pinned snapshot"):
        native._stage(tmp_path, tmp_path / "store", "access")
    with pytest.raises(ValueError, match="empty"):
        native.run_native(ROOT, tmp_path)


def test_inspector_rejection_does_not_count_as_a_kernel_mutant(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    m, _ = native._stage(ROOT, repo, "natural")
    approval = m.approval_digest(repo)
    revision = native._mutate(repo, m, "natural")
    checker = native.check_bend

    def reject_at_inspect(*args, **kwargs):
        return checker(*args, **kwargs, cell=lambda *_: native.cell.CellResult(
            1, b"", b"BEND INPUT REJECTED: invalid import\n", None))

    monkeypatch.setattr(native, "check_bend", reject_at_inspect)
    with pytest.raises(RuntimeError, match="at inspect: BEND INPUT REJECTED"):
        native._measure(repo, m, revision, approval, "natural", "mutant")
    assert (tmp_path / "mutant.kernel.json").is_file()


@pytest.mark.parametrize("timeout", [False, True])
def test_diagnostic_profile_only_wraps_the_fixed_verdict_in_a_bounded_cell(tmp_path, monkeypatch, timeout):
    repo = tmp_path / "repo"
    m, revision = native._stage(ROOT, repo, "access")
    snapshot = m.candidate_digest(repo)
    (repo / ".env").write_text("never mount checkout secrets")
    (repo / m.proof).write_text("dirty proof, do not profile")
    cid = "ab" * 32
    calls = []

    def capture(argv, cwd, env, deadline, limit):
        calls.append(argv[1])
        if argv[1] == "rm":
            assert argv[2:] == ["--force", "--volumes", cid]
            return native.cell.CellResult(0, b"", b"", None)
        source = cwd / "inputs"
        assert m.candidate_digest(source) == snapshot and not (source / ".env").exists()
        assert (source / "CHECK.bend").read_bytes() == (
            b"import ./specs/ACCESS/LAWS.bend as Laws\nimport ./proofs/ACCESS/PROOF.bend as Proof\n")
        # Compare *all* isolation flags and the inner command with the actual production builder.
        cidfile = Path(argv[argv.index("--cidfile") + 1])
        label = argv[argv.index("--label") + 1]
        prod = native.cell._argv(docker, cidfile, label, source, native.CPU_IMAGE, "verdict")
        at = prod.index("--entrypoint") + 1
        assert argv[:at] == prod[:at]
        assert argv[at:] == ["/usr/local/bin/python3", native.CPU_IMAGE, "-I", "-B", "-c",
                             native._PROFILE, prod[at], *prod[at+2:]]
        assert 0 < deadline - time.monotonic() <= 30 and limit == 4096
        cidfile.write_text(cid)
        return (native.cell.CellResult(None, b"", b"", "timeout") if timeout else
                native.cell.CellResult(0, b"ALL PROOFS CHECK\n[1.25, 4097]\n", b"", None))

    docker = tmp_path / "test-docker"
    monkeypatch.setattr(native.cell, "_docker_cli", lambda *_: docker)
    monkeypatch.setattr(native.cell, "_capture", capture)
    if timeout:
        with pytest.raises(RuntimeError, match="timeout"):
            native._profile(repo, m, revision, snapshot)
        assert calls == ["run", "rm"]
    else:
        result = native._profile(repo, m, revision, snapshot)
        assert result == {"cpu_s": 1.25, "peak_rss_kib": 4097, "scope": native._SCOPE}
        assert calls == ["run"]
