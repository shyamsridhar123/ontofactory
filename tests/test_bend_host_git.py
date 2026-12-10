"""Harmless local probes for native host Git reads. No Docker or remote services."""
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle import bend_gate, bend_receipt, integrity, replay
from ontofactory.pdd import bend
from ontofactory.pdd.bend_app_snapshot import GitInputs
from test_bend_gate import history
from test_bend_receipt_authority import checked, publish
from test_bend_state import ITEM, paths as original_paths
from test_pdd_bend import git


def monitor(repo, script):
    sentinel = repo.with_name(repo.name + "-fsmonitor-ran")
    script.write_text(
        "from pathlib import Path\nimport sys\n"
        f"Path({str(sentinel)!r}).write_text('executed')\n"
        "sys.stdout.buffer.write(b'probe\\0/\\0')\n", encoding="utf-8")
    return sentinel


def enable_monitor(repo, script):
    command = shlex.join([Path(sys.executable).as_posix(), script.as_posix()])
    git(repo, "config", "core.fsmonitor", command)
    git(repo, "config", "core.fsmonitorHookVersion", "2")


@pytest.fixture
def paths(original_paths):
    repo, _ = original_paths
    monitor(repo, repo / "bridge.py")
    (repo / ".gitattributes").write_text("README.md filter=probe\n")
    return original_paths


def test_require_clean_never_runs_tracked_fsmonitor(history):
    repo, _, _ = history
    script = repo / "glue.py"
    sentinel = monitor(repo, script)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Inert glue probe")
    enable_monitor(repo, script)

    bend_gate.require_clean(repo, "specs/SALE")

    assert not sentinel.exists(), "require_clean executed candidate Python via core.fsmonitor"
    (repo / "app.py").write_text("dirty\n")
    with pytest.raises(ValueError, match="uncommitted"):
        bend_gate.require_clean(repo, "specs/SALE")
    assert not sentinel.exists()


def test_receipt_freshness_never_runs_tracked_fsmonitor(checked):
    repo, config, _, _, _, _ = checked
    receipt, _ = publish(checked)
    enable_monitor(repo, repo / "bridge.py")

    assert bend_receipt.authenticated_receipt(repo, config, ITEM) == receipt
    assert not repo.with_name(repo.name + "-fsmonitor-ran").exists(), (
        "freshness executed candidate Python via core.fsmonitor")


@pytest.mark.skipif(os.name != "nt", reason="Windows batch executable lookup")
@pytest.mark.parametrize("suffix", [".cmd", ".bat"])
def test_require_clean_never_launches_candidate_batch_git(history, monkeypatch, suffix):
    repo, _, _ = history
    sentinel = repo.with_name(repo.name + "-batch-git-ran")
    (repo / ("git" + suffix)).write_text(f'@echo off\n> "{sentinel}" echo executed\nexit /b 0\n')
    monkeypatch.setenv("PATH", str(repo) + os.pathsep + os.environ["PATH"])
    # Keep cwd outside the candidate so shutil.which returns an absolute batch path.
    with pytest.raises(ValueError, match="uncommitted"):
        bend_gate.require_clean(repo, "specs/SALE")
    assert not sentinel.exists(), "candidate batch file ran before the cleanliness guard"


@pytest.fixture
def readers(history, tmp_path):
    repo, base, head = history
    return {
        "bend": lambda: bend._git(repo, "rev-parse", "HEAD"),
        "snapshot": lambda: GitInputs(repo, tmp_path, time.monotonic() + 30).git("rev-parse", "HEAD"),
        "integrity": lambda: integrity.integrity_problems(repo, base),
        "diff": lambda: integrity.diff(repo, base, head),
        "show": lambda: integrity.show(repo, head, "app.py"),
        "checkout": lambda: replay.checkout(repo, head, tmp_path / "tree"),
        "policy": lambda: bend_gate._policy(repo, from_dict({}), "SALE", base, head),
    }


@pytest.mark.parametrize("reader", ["bend", "snapshot", "integrity", "diff", "show", "checkout", "policy"])
def test_host_git_reads_are_hardened_and_windowless(history, readers, monkeypatch, reader):
    repo, _, _ = history
    # Do not mutate/restore empty Windows process-level Git config variables.
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(repo), os.environ["PATH"]]))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "candidate-command")
    monkeypatch.setenv("GIT_DIR", str(repo / "redirected"))
    monkeypatch.setenv("GITHUB_TOKEN", "inert-probe-secret")
    popen = subprocess.Popen
    calls = []

    def launch(argv, **kwargs):
        calls.append(argv)
        assert kwargs.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        assert Path(argv[0]).is_absolute() and not Path(argv[0]).resolve().is_relative_to(repo)
        assert {"--no-pager", "--no-replace-objects", "--literal-pathspecs",
                "core.fsmonitor=false", "core.hooksPath=" + os.devnull} <= set(argv)
        env = kwargs["env"]
        assert not {"GIT_DIR", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GITHUB_TOKEN"} & env.keys()
        assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_ALLOW_PROTOCOL"] == "" and env["GIT_NO_LAZY_FETCH"] == "1"
        assert all(Path(p).is_absolute() and not Path(p).resolve().is_relative_to(repo)
                   for p in env["PATH"].split(os.pathsep))
        return popen(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    readers[reader]()
    assert calls


@pytest.mark.parametrize("reader", ["bend", "snapshot", "integrity", "diff", "show", "checkout", "policy"])
@pytest.mark.parametrize("in_candidate", [False, True], ids=["on-path", "cwd"])
def test_host_git_reads_never_select_candidate_executable(history, readers, monkeypatch, reader, in_candidate):
    repo, _, _ = history
    fake = repo / ("git.exe" if os.name == "nt" else "git")
    fake.write_bytes(b"not an executable; the launch guard must never reach it")
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(repo) + os.pathsep + os.environ["PATH"])
    if in_candidate:
        monkeypatch.chdir(repo)
    popen = subprocess.Popen

    def launch(argv, **kwargs):
        assert Path(argv[0]).is_absolute() and not Path(argv[0]).resolve().is_relative_to(repo)
        return popen(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    readers[reader]()


def test_snapshot_status_never_runs_tracked_fsmonitor(history, tmp_path):
    repo, _, _ = history
    script = repo / "glue.py"
    sentinel = monitor(repo, script)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Inert glue probe")
    enable_monitor(repo, script)

    assert GitInputs(repo, tmp_path, time.monotonic() + 30).git("status", "--porcelain") == b""
    assert not sentinel.exists(), "snapshot status executed candidate Python via core.fsmonitor"


def test_git_read_errors_and_missing_objects_keep_their_contract(history, tmp_path):
    repo, base, head = history
    missing = "0" * 40
    assert integrity.diff(repo, base, head) == [("M", "app.py")]
    assert integrity.show(repo, head, "app.py") == (repo / "app.py").read_bytes()
    assert integrity.show(repo, head, "absent") is None
    with pytest.raises(ValueError, match="cannot read the selected Git candidate:"):
        bend._git(repo, "rev-parse", "--verify", missing + "^{commit}")
    with pytest.raises(RuntimeError, match="git rev-parse .* failed:"):
        integrity._git(repo, "rev-parse", "--verify", missing + "^{commit}")
    with pytest.raises(ValueError, match="git diff"):
        integrity.diff(repo, base, missing)
    with pytest.raises(ValueError, match="git archive"):
        replay.checkout(repo, missing, tmp_path / "absent")


def test_git_read_timeouts_keep_their_contract(history, readers, monkeypatch):
    repo, _, _ = history

    def timeout(argv, **kwargs):
        assert kwargs.get("timeout") == (30 if current == "bend" else None)
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(subprocess, "run", timeout)
    for current in ("bend", "integrity", "diff", "show", "checkout"):
        with pytest.raises(subprocess.TimeoutExpired):
            readers[current]()
    snapshot = GitInputs(repo, repo, time.monotonic() - 1)
    with pytest.raises(RuntimeError, match="application snapshot timeout"):
        snapshot.git("status")


def test_missing_trusted_git_never_launches_and_keeps_error_types(history, monkeypatch):
    repo, _, head = history
    monkeypatch.setenv("PATH", str(repo))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("launched without trusted Git"))
    with pytest.raises(ValueError, match="^a trusted Git client is required$"):
        bend._git(repo, "status")
    with pytest.raises(ValueError, match="trusted Git executable required outside the checkout"):
        GitInputs(repo, repo, time.monotonic() + 30)
    with pytest.raises(FileNotFoundError):
        integrity._git(repo, "status")
    with pytest.raises(FileNotFoundError):
        replay.checkout(repo, head, repo / "tree")


@pytest.mark.parametrize("module", ["lifecycle.integrity", "lifecycle.replay", "pdd.bend", "pdd.bend_app_snapshot"])
def test_git_read_helpers_import_in_a_fresh_process(module):
    source = Path(__file__).resolve().parents[1] / "src"
    subprocess.run([sys.executable, "-c", f"import ontofactory.{module}"], check=True, capture_output=True,
                   env={**os.environ, "PYTHONPATH": str(source)}, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.mark.parametrize("kind", ["clean", "process"])
@pytest.mark.parametrize("reader", ["cleanliness", "snapshot"])
def test_require_clean_never_runs_candidate_attribute_filter(history, kind, reader):
    repo, _, _ = history
    sentinel = repo.with_name(repo.name + "-filter-ran")
    script = repo / "glue.py"
    script.write_text("from pathlib import Path\nimport sys\n"
                      f"Path({str(sentinel)!r}).write_text('executed')\n"
                      + ("sys.stdout.buffer.write(sys.stdin.buffer.read())\n" if kind == "clean" else ""),
                      encoding="utf-8")
    (repo / ".gitattributes").write_text("app.py filter=probe\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Inert filter probe")
    git(repo, "config", f"filter.probe.{kind}",
        shlex.join([Path(sys.executable).as_posix(), script.as_posix()]))
    # A size change is already dirty by stat alone; same-size bytes force filter hashing.
    (repo / "app.py").write_bytes((repo / "app.py").read_bytes().replace(b"2", b"3"))

    with pytest.raises(ValueError):
        if reader == "cleanliness":
            bend_gate.require_clean(repo, "specs/SALE")
        else:
            GitInputs(repo, repo.parent, time.monotonic() + 30).git("status", "--porcelain")
    assert not sentinel.exists(), f"require_clean executed candidate Python via filter.{kind}"


def test_receipt_freshness_rejects_candidate_attribute_filter(checked):
    repo, config, _, _, _, _ = checked
    publish(checked)
    git(repo, "config", "filter.probe.clean",
        shlex.join([Path(sys.executable).as_posix(), (repo / "bridge.py").as_posix()]))
    readme = repo / "README.md"
    data = readme.read_bytes()
    readme.write_bytes(b"!" + data[1:])

    assert bend_receipt.authenticated_receipt(repo, config, ITEM) is None
    assert not repo.with_name(repo.name + "-fsmonitor-ran").exists(), "freshness executed candidate filter Python"


def test_replay_tar_archive_never_runs_candidate_tar_command(history, tmp_path):
    repo, _, _ = history
    sentinel = repo.with_name(repo.name + "-tar-ran")
    script = repo / "glue.py"
    script.write_text("from pathlib import Path\nimport sys\n"
                      f"Path({str(sentinel)!r}).write_text('executed')\n"
                      "sys.stdout.buffer.write(sys.stdin.buffer.read())\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Inert archive probe")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "config", "tar.tar.command",
        shlex.join([Path(sys.executable).as_posix(), script.as_posix()]))

    replay.checkout(repo, head, tmp_path / "tree")

    assert not sentinel.exists(), "replay archive executed candidate Python via tar.tar.command"
    assert (tmp_path / "tree/app.py").read_bytes() == (repo / "app.py").read_bytes()


@pytest.mark.parametrize("operation", ["status", "add", "checkout"])
def test_native_runner_never_executes_candidate_git_filters(history, operation):
    from ontofactory.lifecycle.runner import Runner, StageError
    repo, _, _ = history
    sentinel = repo.with_name(repo.name + "-runner-filter-ran")
    script = repo / "glue.py"
    script.write_text("from pathlib import Path\nimport sys\n"
                      f"Path({str(sentinel)!r}).write_text('executed')\n"
                      "sys.stdout.buffer.write(sys.stdin.buffer.read())\n", encoding="utf-8")
    (repo / ".gitattributes").write_text("app.py filter=probe\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Inert runner filter probe")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "app.py").write_text("value = 3\n")
    git(repo, "add", "app.py")
    git(repo, "commit", "-qm", "Changed product")
    (repo / "app.py").write_text("value = 4\n")
    kind = "smudge" if operation == "checkout" else "clean"
    git(repo, "config", f"filter.probe.{kind}",
        shlex.join([Path(sys.executable).as_posix(), script.as_posix()]))
    runner = object.__new__(Runner)
    runner.repo, runner._bend_lease = repo, object()
    args = {"status": ["status", "--porcelain"], "add": ["add", "app.py"],
            "checkout": ["checkout", "--force", base]}[operation]
    with pytest.raises(StageError, match="filters"):
        runner._git_proc(*args)
    assert not sentinel.exists(), f"native runner executed a candidate {kind} filter"


def test_native_runner_uses_only_the_app_authentication_override(history, monkeypatch):
    from ontofactory.engine.github import GitHub
    from ontofactory.lifecycle.runner import Runner
    repo, _, head = history
    runner = object.__new__(Runner)
    runner.repo, runner._bend_lease = repo, object()
    supplied = GitHub("fixture/repo", token=lambda: "inert-fixture-token").git_env()
    supplied.update(GIT_DIR=str(repo / "wrong"), PRIVATE_SENTINEL="not-for-git")
    popen = subprocess.Popen
    captured = []

    def launch(argv, **kwargs):
        env = kwargs["env"]
        assert not {"PRIVATE_SENTINEL", "GIT_DIR", "GIT_CONFIG_KEY_1"} & env.keys()
        if "GIT_CONFIG_COUNT" in env:
            captured.append(env)
            assert env["GIT_CONFIG_COUNT"] == "1"
            assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
            assert env["GIT_CONFIG_VALUE_0"] == supplied["GIT_CONFIG_VALUE_0"]
            assert "credential.helper=" in argv and "commit.gpgsign=false" in argv
        return popen(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    assert runner._git_proc("rev-parse", "HEAD", env=supplied).stdout.strip() == head
    assert len(captured) == 1
