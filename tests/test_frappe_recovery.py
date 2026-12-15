"""Transport and decision tests. No claim that these fake responses qualify a site."""
import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ontofactory.adapters.frappe import frappe_recovery as drill
from ontofactory.pdd.bend_cell import CellResult
from test_frappe_bench_cell import Daemon
from test_frappe_dispatch import host_profile
from test_frappe_gate import contents


@pytest.fixture
def rehearsal(tmp_path, monkeypatch):
    repo = tmp_path / "checkout"
    repo.mkdir()
    data = {"orders/__init__.py": b"example", "pyproject.toml": b""}
    git, tree = contents(data)
    git.tree = lambda rev: tree
    git.head = lambda rev: None
    monkeypatch.setattr(drill, "GitInputs", lambda *a: git)
    monkeypatch.setattr(drill, "copy_reporter", lambda src, dest, pin: dest.mkdir())
    monkeypatch.setattr(drill, "_stage", lambda g, r, d: stage(d))

    def stage(dest):
        for name, content in data.items():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            (dest / name).write_bytes(content)

    rev = "e" * 40
    profile = replace(host_profile(repo), head_runtime_sha256=drill.runtime_digest(git, tree))
    binary = b"opaque bytes"
    artifact = SimpleNamespace(binary=binary, binding=SimpleNamespace(
        binary_sha256=hashlib.sha256(binary).hexdigest(), revision=rev))
    daemon = Daemon(monkeypatch)
    observations = []
    damaged = set()

    def capture(argv, *args):
        cmd = argv[1:]
        if cmd[0] == "top":
            writers = b"21 worker\n" if daemon.fault == "busy" else b""
            return CellResult(0, b"PID COMMAND\n17 sleep\n" + writers, b"", None)
        if cmd[0] == "exec" and drill._PROBE in cmd:
            cid, action, tag = cmd[3], cmd[-3], cmd[-2]
            observations.append((cid, action))
            if action == "interrupt":
                damaged.add(cid)
                return CellResult(0 if daemon.fault == "false-interrupt" else 73, b"", b"", None)
            state = ["a" * 64, *(drill._hash((tag + str(i)).encode()) for i in range(2))]
            if cid in damaged:
                count = 2 if daemon.fault == "partial" else 3
                state[:count] = ["f" * 64] * count
            if daemon.fault == "lost-order" and action == "smoke" and damaged:
                state[0] = "c" * 64
            if daemon.fault == "bad-smoke" and action == "wrong-pin":
                return CellResult(1, b"", b"private error", None)
            return CellResult(0, ("checkpoint:" + ":".join(state) + "\n").encode(), b"", None)
        if cmd[0] == "exec" and drill.bench._READ_FILE in cmd:
            return CellResult(0, b"" if daemon.fault == "empty" else cmd[-2].encode(), b"", None)
        if cmd[0] == "exec" and "restore" in cmd and daemon.fault == "restore":
            return CellResult(1, b"", b"private error", None)
        return daemon.capture(argv, *args)

    monkeypatch.setattr(drill.bench.cell, "_capture", capture)
    return daemon, observations, (repo, rev, profile, artifact)


def test_three_fresh_restores_use_the_same_read_only_checkpoint(rehearsal):
    daemon, observations, args = rehearsal
    result = drill.rehearse(*args)
    assert result["restores"] == 3 and result["final_smoke"] == "passed"
    assert result["binary_sha256"] == args[-1].binding.binary_sha256
    first, failed, interrupted, restored = result["observations"]
    assert first["smoke"] == failed["after_refusal"] == interrupted["smoke"] == restored["smoke"]
    assert interrupted["after_interruption"] != restored["smoke"]
    assert [step for _, step in observations] == [
        "seed", "smoke", "read", "smoke", "wrong-pin", "smoke", "interrupt", "interrupted-state", "smoke"]
    assert len({cid for cid, _ in observations}) == 4 and not daemon.labels
    restores = [a for a in daemon.calls if "restore" in a]
    assert len(restores) == 3
    for args in restores:
        assert {"/checkpoint/" + n for n in drill._FILES} <= set(args)
        assert "--force" not in args
    mounts = [s for cmd in daemon.created.values() for s in cmd if "target=/checkpoint," in s]
    assert len(mounts) == 3 and len(set(mounts)) == 1 and ",readonly," in mounts[0]


@pytest.mark.parametrize("failure", ["busy", "empty", "restore", "lost-order", "bad-smoke", "false-interrupt", "partial"])
def test_incomplete_recovery_does_not_count_and_cleans_up(rehearsal, failure):
    daemon, _, args = rehearsal
    daemon.fault = failure
    with pytest.raises(RuntimeError) as exc:
        drill.rehearse(*args)
    assert "private error" not in str(exc.value)
    assert not daemon.labels
    if failure == "busy":
        assert not any("backup" in a for a in daemon.calls)


@pytest.mark.parametrize("change", ["extra", "hardlink", *drill._FILES])
def test_changed_backup_never_reaches_restore(tmp_path, change):
    folder = tmp_path / "backup"
    folder.mkdir()
    for name in drill._FILES:
        (folder / name).write_bytes(b"original")
    hashes = dict.fromkeys(drill._FILES, drill._hash(b"original"))
    if change == "hardlink":
        (tmp_path / "other-copy").hardlink_to(folder / "public.tar")
    else:
        (folder / change).write_bytes(b"changed")
    with pytest.raises(ValueError, match="checkpoint"):
        drill._verify_backup(folder, hashes)


@pytest.mark.parametrize("change", ["revision", "binary", "package"])
def test_wrong_inputs_do_not_start_a_site(rehearsal, change):
    daemon, _, (repo, rev, profile, artifact) = rehearsal
    if change == "revision":
        rev = "d" * 40
    elif change == "binary":
        artifact.binary = b"changed"
    else:
        profile = replace(profile, head_runtime_sha256="0" * 64)
    with pytest.raises(ValueError, match="wrong recovery"):
        drill.rehearse(repo, rev, profile, artifact)
    assert not daemon.calls
