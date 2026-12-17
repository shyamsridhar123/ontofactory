"""Private SQLite checkpoints and process interruption. Bench responses here are fixtures."""
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ontofactory.adapters.frappe import frappe_checkpoint as site, frappe_recovery as drill
from ontofactory.lifecycle.checkout_lease import CheckoutBusy
from test_bend_build import elf
from test_frappe_recovery import rehearsal, upgrade


@pytest.fixture
def cold(upgrade, monkeypatch, tmp_path):
    daemon, (repo, rev, profile, artifact) = upgrade
    # Keep the SQLite safety checks real. Only transport, the synthetic package and reporter are stand-ins.
    staging = tmp_path / "cells"
    staging.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(staging))
    with tempfile.TemporaryDirectory(dir=Path.home() if os.name == "nt" else tmp_path) as raw:
        home = Path(raw)
        artifact.binary = elf()
        artifact.binding.binary_sha256 = drill._hash(artifact.binary)
        git = drill.GitInputs(None, None, None)
        git.cache = {}
        monkeypatch.setattr(site, "GitInputs", drill.GitInputs)
        monkeypatch.setattr(site, "_stage", drill._stage)
        monkeypatch.setattr(site, "copy_reporter", drill.copy_reporter)
        args = (home, profile, rev, ("1"*64, "2"*64), artifact.binding.binary_sha256)
        yield daemon, args, (repo, rev, profile, artifact)


def test_reopen_only_the_last_committed_package_and_archives(cold):
    daemon, args, inputs = cold
    with site.journal(*args, create=True) as store:
        result = drill.rehearse(*inputs, python_upgrade=True, store=store)
        with pytest.raises(CheckoutBusy), site.journal(*args, create=False):
            pytest.fail("concurrent writer acquired the store")
    with site.journal(*args, create=False) as store:
        restored = site.restore(store, args[1])
    rows = result["observations"]
    assert rows[0]["durable_sha256"] != rows[3]["durable_sha256"] == restored["checkpoint_sha256"]
    assert restored["package"]["binary_sha256"] == args[-1]
    assert restored["smoke"] == rows[0]["smoke"] and not restored["recovered_interruption"]
    assert not daemon.labels
    assert all(str(args[0]) not in field for cmd in daemon.created.values() for field in cmd)


def test_failed_upgrade_does_not_supersede_python_baseline(cold):
    daemon, args, inputs = cold
    daemon.fault = "bad-smoke"
    with site.journal(*args, create=True) as store, pytest.raises(RuntimeError, match="wrong-pin"):
        drill.rehearse(*inputs, python_upgrade=True, store=store)
    daemon.fault = ""
    with site.journal(*args, create=False) as store:
        restored = site.restore(store, args[1])
    assert restored["recovered_interruption"] and restored["package"]["binary_sha256"] is None
    assert restored["package"]["runtime_sha256"] == args[1].base_runtime_sha256
    assert not daemon.labels


@pytest.mark.parametrize("failure", ["restore", "smoke", "witness"])
def test_unrestorable_native_backup_keeps_the_verified_python_checkpoint(cold, monkeypatch, failure):
    daemon, args, inputs = cold
    profile = args[1]
    start, probe = drill.bench._start, drill._probe
    candidate_sites = set()

    def open_site(client, *a, **kw):
        backup = kw.get("restore")
        if backup and backup.name == profile.head_runtime_sha256:
            if failure == "restore":
                raise RuntimeError("fixture: archive refused")
            candidate_sites.add(client.owner)
        return start(client, *a, **kw)

    def smoke(client, cid, tag, pin, action):
        if client.owner in candidate_sites and action == "smoke":
            if failure == "smoke":
                raise RuntimeError("fixture: submission failed")
            return ["0"*64]*3
        return probe(client, cid, tag, pin, action)

    with monkeypatch.context() as patch:
        patch.setattr(drill.bench, "_start", open_site)
        patch.setattr(drill, "_probe", smoke)
        with site.journal(*args, create=True) as store, pytest.raises(RuntimeError, match="fixture:|survive"):
            drill.rehearse(*inputs, python_upgrade=True, store=store)
    assert not daemon.labels
    with site.journal(*args, create=False) as store:
        pin, saved, _ = store.active()
        assert saved["package"]["runtime_sha256"] == profile.base_runtime_sha256
        recovered = site.restore(store, profile)
    assert recovered["checkpoint_sha256"] == pin and recovered["package"]["binary_sha256"] is None
    assert recovered["smoke"] == saved["witnesses"] and not daemon.labels


def test_failed_first_restore_leaves_no_checkpoint(cold):
    daemon, args, inputs = cold
    daemon.fault = "restore"
    with site.journal(*args, create=True) as store, pytest.raises(RuntimeError, match="restore"):
        drill.rehearse(*inputs, store=store)
    with site.journal(*args, create=False) as store, pytest.raises(ValueError, match="no intact"):
        store.active()
    assert not daemon.labels


def test_process_loss_before_pointer_commit_restores_previous_generation(cold):
    daemon, args, inputs = cold
    with site.journal(*args, create=True) as store:
        result = drill.rehearse(*inputs, store=store)
    # Simulate an operator process dying during publication, not just an exception with a clean finally.
    child = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("UPDATE site SET owner=?", ('e'*32,))
db.commit()
db.execute("UPDATE site SET active=NULL,manifest=NULL,owner=NULL")
db.execute("DELETE FROM blobs")
os._exit(73)
"""
    proc = subprocess.run([sys.executable, "-I", "-B", "-c", child, str(args[0] / site._FILE)],
                          timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert proc.returncode == 73
    with site.journal(*args, create=False) as store:
        restored = site.restore(store, args[1])
    assert restored["checkpoint_sha256"] == result["observations"][0]["durable_sha256"]
    assert restored["recovered_interruption"] and not daemon.labels


def test_interrupted_worker_cannot_be_ignored_or_removed_by_restore(cold):
    daemon, args, inputs = cold
    with site.journal(*args, create=True) as store:
        drill.rehearse(*inputs, store=store)
        store.begin(SimpleNamespace(owner="a"*32))
    label = f"{drill.bench._OWNER}={'a'*32}.app"
    daemon.labels[label] = "f"*64
    before = len(daemon.created)
    with site.journal(*args, create=False) as store, pytest.raises(ValueError, match="verify cleanup"):
        site.restore(store, args[1])
    assert len(daemon.created) == before and daemon.labels == {label: "f"*64}


@pytest.mark.parametrize("fault", ["binary", "package", "database.sql.gz", "private.tar", "public.tar", "pointer"])
def test_corruption_stops_before_starting_a_site(cold, fault):
    daemon, args, inputs = cold
    with site.journal(*args, create=True) as store:
        drill.rehearse(*inputs, store=store)
        _, snapshot, files = store.active()
    with closing(sqlite3.connect(args[0] / site._FILE)) as db, db:
        if fault == "pointer":
            db.execute("UPDATE site SET active=?", ("0"*64,))
        else:
            pin = {"binary": args[-1], "package": files["orders/__init__.py"], **snapshot["archives"]}[fault]
            db.execute("UPDATE blobs SET data=? WHERE pin=?", (b"corrupt", pin))
    before = len(daemon.created)
    with site.journal(*args, create=False) as store, pytest.raises(ValueError, match="corrupted|intact"):
        site.restore(store, args[1])
    assert len(daemon.created) == before


def test_checkpoint_never_rebinds_to_other_inputs(cold):
    _, args, inputs = cold
    with site.journal(*args, create=True) as store:
        drill.rehearse(*inputs, store=store)
    for index, change in [(1, replace(args[1], sha256="b"*64)), (2, "b"*40),
                          (3, ("a"*64, "b"*64)), (4, "a"*64)]:
        with pytest.raises(ValueError, match="binding changed"), site.journal(
                *args[:index], change, *args[index+1:], create=False):
            pytest.fail("stale checkpoint accepted")
    with pytest.raises(ValueError, match="empty"), site.journal(*args, create=True):
        pytest.fail("checkpoint overwritten")


def test_never_use_an_unrelated_directory_or_missing_database(cold):
    _, args, _ = cold
    with pytest.raises(ValueError, match="missing"), site.journal(*args, create=False):
        pytest.fail("created a missing database")
    unrelated = args[0] / "other"
    unrelated.write_bytes(b"do not touch")
    with pytest.raises(ValueError, match="empty"), site.journal(*args, create=True):
        pytest.fail("used non-empty directory")
    assert list(args[0].iterdir()) == [unrelated] and unrelated.read_bytes() == b"do not touch"
