"""Transport and decision tests. No claim that these fake responses qualify a site."""
import csv
import hashlib
import json
from dataclasses import replace
from pathlib import Path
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
        if cmd[0] == "exec" and drill._MOUNTED_PACKAGE in cmd:
            mount = next(v for v in daemon.created[cmd[1]] if "target=/home/frappe/frappe-bench/apps/orders," in v)
            root = Path(next(csv.reader([mount]))[1].removeprefix("source="))
            files = {p.relative_to(root).as_posix(): drill._hash(p.read_bytes())
                     for p in root.rglob("*") if p.is_file()}
            if daemon.fault == "mount":
                files.clear()
            digest = drill._hash(json.dumps(files, sort_keys=True, separators=(",", ":")).encode())
            return CellResult(0, digest.encode(), b"", None)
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


def test_four_fresh_restores_use_the_same_read_only_checkpoint(rehearsal):
    daemon, observations, args = rehearsal
    result = drill.rehearse(*args)
    assert result["restores"] == 4 and result["final_smoke"] == "passed"
    assert result["binary_sha256"] == args[-1].binding.binary_sha256
    first, failed, interrupted, restored = result["observations"]
    assert first["backup_smoke"] == first["smoke"]
    assert first["smoke"] == failed["after_refusal"] == interrupted["smoke"] == restored["smoke"]
    assert interrupted["after_interruption"] != restored["smoke"]
    assert [step for _, step in observations] == [
        "seed", "smoke", "read", "smoke", "smoke", "wrong-pin", "smoke", "interrupt", "interrupted-state", "smoke"]
    assert len({cid for cid, _ in observations}) == 5 and not daemon.labels
    restores = [a for a in daemon.calls if "restore" in a]
    assert len(restores) == 4
    for args in restores:
        assert {"/checkpoint/" + n for n in drill._FILES} <= set(args)
        assert "--force" not in args
    mounts = [s for cmd in daemon.created.values() for s in cmd if "target=/checkpoint," in s]
    assert len(mounts) == 4 and len(set(mounts)) == 1 and ",readonly," in mounts[0]


@pytest.fixture
def upgrade(rehearsal, monkeypatch):
    daemon, _, (repo, rev, profile, artifact) = rehearsal
    old = {"orders/__init__.py": b"original Python app", "pyproject.toml": b""}
    head = {**old, "orders/__init__.py": b"native app", "orders/adapter.py": b"new"}
    base_git, base = contents(old)
    git, candidate = contents(head)
    git.tree = lambda commit: {profile.base_commit: base, rev: candidate}[commit]
    git.head = lambda commit: None
    git.blob = lambda runtime, name: (old if runtime == base else head)[name]
    monkeypatch.setattr(drill, "GitInputs", lambda *a: git)

    def stage(git, runtime, dest):
        for name in runtime:
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(git.blob(runtime, name))

    monkeypatch.setattr(drill, "_stage", stage)
    profile = replace(profile, base_runtime_sha256=drill.runtime_digest(base_git, base),
                      head_runtime_sha256=drill.runtime_digest(git, candidate))
    return daemon, (repo, rev, profile, artifact)


def test_first_upgrade_switches_apps_and_rolls_back_data_and_package_together(upgrade):
    daemon, args = upgrade
    result = drill.rehearse(*args, python_upgrade=True)
    base, head = args[2].base_runtime_sha256, args[2].head_runtime_sha256
    binary = args[-1].binding.binary_sha256
    rows = result["observations"]
    assert [r["step"] for r in rows] == ["seed", "wrong-pin", "rollback", "activate", "interrupt", "recovered"]
    assert [r["runtime_sha256"] for r in rows] == [base, head, base, head, head, head]
    assert [r["binary_sha256"] for r in rows] == [None, binary, None, binary, binary, binary]
    assert rows[0]["published"] == rows[1]["restored_from"] == rows[2]["restored_from"] == rows[3]["restored_from"]
    assert rows[0]["published"] != rows[3]["published"] == rows[4]["restored_from"] == rows[5]["restored_from"]
    assert all("published" not in r for r in (rows[1], rows[2], rows[4], rows[5]))
    assert all(r["smoke"] == rows[0]["smoke"] for r in rows)
    apps = [cmd for cmd in daemon.created.values() if drill.bench.ERP_IMAGE in cmd]
    assert result["restores"] == 7 and len(apps) == 8 and not daemon.labels
    assert rows[0]["backup_smoke"] == rows[3]["backup_smoke"] == rows[0]["smoke"]
    for i, cmd in enumerate(apps):
        native = i not in (0, 1, 3)
        assert ("ORDERS_BEND_SHA256=" + binary in cmd) == native
        assert any("target=/opt/orders/discount," in v for v in cmd) == native
    sources = [next(v for v in a if "target=/home/frappe/frappe-bench/apps/orders," in v) for a in apps]
    assert sources[0] == sources[1] == sources[3] != sources[2]
    assert sources[4:] == [sources[2]] * 4
    backups = [next(v for v in a if "target=/checkpoint," in v) for a in apps[1:]]
    assert backups[0] != backups[4]
    assert backups == [backups[0]] * 4 + [backups[4]] * 3


@pytest.mark.parametrize("bad_pin", ["0"*64, "same"])
def test_first_upgrade_requires_a_distinct_pinned_baseline_before_execution(upgrade, bad_pin):
    daemon, (repo, rev, profile, artifact) = upgrade
    pin = profile.head_runtime_sha256 if bad_pin == "same" else bad_pin
    with pytest.raises(ValueError, match="baseline"):
        drill.rehearse(repo, rev, replace(profile, base_runtime_sha256=pin), artifact, python_upgrade=True)
    assert not daemon.calls


def test_native_subject_is_not_a_python_baseline(upgrade):
    daemon, args = upgrade
    profile = args[2]
    git = drill.GitInputs(None, None, None)
    git.tree(profile.base_commit)[profile.subject] = None
    with pytest.raises(ValueError, match="pre-Bend"):
        drill.rehearse(*args, python_upgrade=True)
    assert not daemon.calls


def test_interrupted_publication_keeps_previous_checkpoint(tmp_path, monkeypatch):
    old = {"package": "python", "archives": ["first"]}
    pin = drill._publish(tmp_path, old)

    def interrupted(*_):
        raise InterruptedError("before pointer switch")

    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(InterruptedError):
        drill._publish(tmp_path, {"package": "candidate"})
    assert drill._last_good(tmp_path, pin) == old
    (tmp_path / "last-good.json").write_text("{}")
    with pytest.raises(ValueError, match="changed recovery pointer"):
        drill._last_good(tmp_path, pin)


def test_failed_candidate_smoke_cannot_promote_or_replace_the_base_checkpoint(upgrade, monkeypatch):
    daemon, args = upgrade
    daemon.fault = "bad-smoke"
    committed = []
    publish = drill._publish

    def record(work, snapshot):
        pin = publish(work, snapshot)
        committed.append(drill._last_good(work, pin))
        return pin

    monkeypatch.setattr(drill, "_publish", record)
    with pytest.raises(RuntimeError, match="wrong-pin"):
        drill.rehearse(*args, python_upgrade=True)
    assert [p["package"]["runtime_sha256"] for p in committed] == [args[2].base_runtime_sha256]
    assert not daemon.labels


def test_rollback_rejects_pairing_the_head_package_with_the_base_database(upgrade, monkeypatch):
    daemon, args = upgrade
    read = drill._last_good

    def confused(work, pin):
        saved = read(work, pin)
        saved["package"]["binary_sha256"] = args[-1].binding.binary_sha256
        return saved

    monkeypatch.setattr(drill, "_last_good", confused)
    with pytest.raises(ValueError, match="last-good package"):
        drill.rehearse(*args, python_upgrade=True)
    assert not daemon.labels
    assert len([cmd for cmd in daemon.created.values() if drill.bench.ERP_IMAGE in cmd]) == 3


@pytest.mark.parametrize("failure", ["busy", "empty", "restore", "lost-order", "bad-smoke", "false-interrupt", "partial", "mount"])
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
