"""Destination-state tests. The cell stand-in here is not evidence that an app ran."""
import hashlib
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from ontofactory.lifecycle import bend_deploy as releases
from test_bend_build import elf


def request(n, *, item="SALE"):
    data = elf()
    return dict(repository="fixture/shop", item=item, merge_sha=f"{n:040x}", receipt_head=f"{n+10:040x}",
                gate_sha256=f"{n:064x}", ci_sha256=f"{n+10:064x}", python_image="sha256:" + "f" * 64,
                binary_sha256=hashlib.sha256(data).hexdigest(), binary=data, glue={"bridge.py": b"# fixture\n"})


@pytest.fixture
def paths(tmp_path):
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    return tmp_path / "destination", repo


def history(dest):
    with closing(sqlite3.connect(dest / "release.sqlite3")) as db:
        return db.execute("SELECT id, status, restored_to, failure, rollback_failure FROM attempts ORDER BY rowid").fetchall()


def test_promotion_duplicate_or_superseded_request_never_changes_current(paths, monkeypatch):
    dest, repo = paths
    assert releases.active_release(dest) is None and not dest.exists()
    args = request(1)
    one = releases.deploy(dest, **args)
    bundle = dest / "releases" / one
    assert (bundle / "policy").read_bytes() == args["binary"]
    assert (bundle / "bridge.py").read_bytes() == args["glue"]["bridge.py"]
    assert releases.active_release(dest) == one
    with pytest.raises(ValueError, match="pending"):
        releases.deploy(dest, **request(2, item="SECOND"))
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    assert releases.smoke(dest, one, repo=repo) == one
    for key in ("merge_sha", "receipt_head", "gate_sha256", "ci_sha256"):
        with pytest.raises(ValueError, match="consumed"):
            releases.deploy(dest, **{**request(2, item="SECOND"), key: args[key]})
    with pytest.raises(ValueError, match="repository"):
        releases.deploy(dest, **{**request(2), "repository": "other/shop"})
    two = releases.deploy(dest, **request(2, item="SECOND"))
    with pytest.raises(ValueError, match="current pending"):
        releases.smoke(dest, one, repo=repo)
    assert releases.active_release(dest) == two
    assert releases.smoke(dest, two, repo=repo) == two
    with pytest.raises(ValueError, match="current pending"):
        releases.smoke(dest, two, repo=repo)


@pytest.mark.parametrize("file", ["bridge.py", "policy"])
def test_tampering_fails_before_cell_and_stays_failed_after_restart(paths, monkeypatch, file):
    dest, repo = paths
    rid = releases.deploy(dest, **request(1))
    (dest / "releases" / rid / file).write_bytes(b"fixture byte change\n")
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: pytest.fail("unverified bytes reached cell"))
    with pytest.raises(ValueError, match="digest"):
        releases.active_release(dest)
    with pytest.raises(RuntimeError, match="no last-good"):
        releases.smoke(dest, rid, repo=repo)
    assert releases.active_release(dest) is None
    [(attempt, status, restored, detail, rollback_error)] = history(dest)
    assert (attempt, status, restored, rollback_error) == (rid, "failed", None, None)
    assert "digest" in detail
    child = subprocess.run([sys.executable, "-B", "-c",
                            "from ontofactory.lifecycle.bend_deploy import active_release;"
                            "import sys;from pathlib import Path;print(active_release(Path(sys.argv[1])))", str(dest)],
                           capture_output=True, timeout=15, check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.stdout.strip() == b"None"
    with pytest.raises(ValueError, match="consumed"):
        releases.deploy(dest, **request(1))


@pytest.mark.parametrize("failure", ["bytes", "cell"])
def test_invalid_last_good_is_not_reactivated(paths, monkeypatch, failure):
    dest, repo = paths
    one = releases.deploy(dest, **request(1))
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    releases.smoke(dest, one, repo=repo)
    two = releases.deploy(dest, **request(2, item="SECOND"))
    if failure == "bytes":
        (dest / "releases" / one / "bridge.py").write_bytes(b"# changed\n")

    def fail(*args):
        raise RuntimeError("fixture cell unavailable")

    monkeypatch.setattr(releases, "run_discount_smoke", fail)
    with pytest.raises(RuntimeError, match="rollback failed"):
        releases.smoke(dest, two, repo=repo)
    assert releases.active_release(dest) is None
    assert history(dest)[-1][:3] == (two, "failed", None)
    assert ("digest" if failure == "bytes" else "unavailable") in history(dest)[-1][-1]


def test_refuse_unsupported_inputs_without_creating_destination(paths):
    dest, _ = paths
    for overrides in ({"item": "../SALE"}, {"repository": "file:///repo"}, {"merge_sha": "main"},
                      {"receipt_head": "HEAD"}, {"gate_sha256": "bad"}, {"ci_sha256": ""},
                      {"python_image": "python:latest"}, {"binary_sha256": "0"*64},
                      {"binary": b"text", "binary_sha256": hashlib.sha256(b"text").hexdigest()},
                      {"glue": {}}, {"glue": {"../bridge.py": b"x"}}, {"glue": {"Bridge.py": b"x"}},
                      {"glue": {"bridge.py": b"x", "extra.py": b"x"}}):
        with pytest.raises(ValueError):
            releases.deploy(dest, **{**request(1), **overrides})
    assert not dest.exists()


def test_protect_checkout_other_destinations_and_existing_files(paths, tmp_path):
    dest, repo = paths
    bare = tmp_path / "fixture.git"
    (bare / "objects").mkdir(parents=True)
    (bare / "refs").mkdir()
    (bare / "HEAD").touch()
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    (other / "keep").touch()
    for bad in (repo, repo / "out", repo.parent, bare / "out", tmp_path / ".." / "escape", other):
        with pytest.raises(ValueError):
            releases.deploy(bad, **request(1))
    assert sorted(p.name for p in other.iterdir()) == ["keep"]
    one = releases.deploy(dest, **request(1))
    with pytest.raises(ValueError):
        releases.deploy(dest / "nested", **request(2))
    with pytest.raises(ValueError):
        releases.smoke(dest, one, repo=dest)
    assert releases.active_release(dest) == one and not (dest / "nested").exists()


def test_concurrent_process_cannot_deploy_different_item_during_smoke(paths, monkeypatch):
    dest, repo = paths
    rid = releases.deploy(dest, **request(1))
    code = """
import sys
from pathlib import Path
from ontofactory.lifecycle.bend_deploy import deploy
args = %r
try: deploy(Path(sys.argv[1]), **args)
except TimeoutError: print("busy")
"""

    def compete(*_):
        proc = subprocess.run([sys.executable, "-B", "-c", code % request(2, item="SECOND"), str(dest)],
                              capture_output=True, check=True, timeout=15,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert proc.stdout.strip() == b"busy"

    monkeypatch.setattr(releases, "run_discount_smoke", compete)
    assert releases.smoke(dest, rid, repo=repo) == rid
    assert releases.deploy(dest, **request(2, item="SECOND")) != rid


@pytest.mark.parametrize("crash", ["after-file-install", "after-pointer-commit"])
def test_precomputed_intent_recovers_after_operator_process_exit(paths, monkeypatch, crash):
    dest, repo = paths
    one = releases.deploy(dest, **request(1))
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    releases.smoke(dest, one, repo=repo)
    args = request(2, item="SECOND")
    intent = releases.release_id_for(**args)
    assert releases.active_release(dest) == one
    code = """
import os, sys
from pathlib import Path
from ontofactory.lifecycle import bend_deploy as d
if sys.argv[2] == 'after-file-install':
    install = d._install
    def interrupt(*args):
        install(*args)
        os._exit(25)
    d._install = interrupt
d.deploy(Path(sys.argv[1]), **%r)
os._exit(25)
"""
    proc = subprocess.run([sys.executable, "-B", "-c", code % args, str(dest), crash],
                          capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert proc.returncode == 25, proc.stderr
    if crash == "after-file-install":
        assert releases.active_release(dest) == one
        with pytest.raises(ValueError, match="current pending"):
            releases.abort(dest, intent, reason="not yet active")
        assert releases.deploy(dest, **args) == intent
    assert releases.active_release(dest) == intent
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: pytest.fail("abort ran candidate code"))
    assert releases.abort(dest, intent, reason="main moved") == one
    assert releases.active_release(dest) == one
    assert history(dest)[-1] == (intent, "aborted", one, "main moved", None)
    with pytest.raises(ValueError, match="current pending"):
        releases.abort(dest, intent, reason="delayed retry")
    with pytest.raises(ValueError, match="consumed"):
        releases.deploy(dest, **args)


def test_abort_first_release_or_corrupt_baseline(paths, monkeypatch):
    dest, repo = paths
    one = releases.deploy(dest, **request(1))
    assert releases.abort(dest, one, reason="operator stopped release") is None
    assert releases.active_release(dest) is None
    two = releases.deploy(dest, **request(2))
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    releases.smoke(dest, two, repo=repo)
    three = releases.deploy(dest, **request(3))
    (dest / "releases" / two / "policy").write_bytes(b"fixture byte change")
    with pytest.raises(RuntimeError, match="rollback failed"):
        releases.abort(dest, three, reason="remote precondition failed")
    assert releases.active_release(dest) is None
    assert history(dest)[-1][:4] == (three, "aborted", None, "remote precondition failed")


def test_pointer_disagreement_never_moves_an_unrelated_release(paths, monkeypatch):
    dest, repo = paths
    one = releases.deploy(dest, **request(1))
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    releases.smoke(dest, one, repo=repo)
    two = releases.deploy(dest, **request(2))
    with closing(sqlite3.connect(dest / "release.sqlite3")) as db, db:
        db.execute("UPDATE current SET id=?", (one,))
    before = history(dest)
    with pytest.raises(ValueError, match="pointer mismatch"):
        releases.smoke(dest, two, repo=repo)
    with pytest.raises(ValueError, match="pointer mismatch"):
        releases.abort(dest, two, reason="main moved")
    with pytest.raises(ValueError, match="pointer mismatch"):
        releases.active_release(dest)
    with pytest.raises(ValueError, match="pointer mismatch"):
        releases.release_status(dest, two)
    assert not releases.abort_if_pending(dest, one, reason="old release")
    assert not releases.abort_if_pending(dest, two, reason="different pointer")
    assert history(dest) == before


def test_release_id_binds_pins_and_exact_adapter_and_elf_without_io(paths):
    dest, _ = paths
    args = request(1)
    base = releases.release_id_for(**args)
    assert len(base) == 64 and not dest.exists()
    data = args["binary"] + b"\0"
    ids = {releases.release_id_for(**{**args, **changes}) for changes in (
        {"repository": "fixture/other"}, {"item": "NEW"}, {"merge_sha": "a"*40}, {"receipt_head": "b"*40},
        {"gate_sha256": "c"*64}, {"ci_sha256": "d"*64}, {"python_image": "sha256:" + "e"*64},
        {"binary": data, "binary_sha256": hashlib.sha256(data).hexdigest()}, {"glue": {"bridge.py": b"x\n"}})}
    assert len(ids) == 9 and base not in ids
    assert releases.deploy(dest, **args) == base


def test_status_distinguishes_active_pending_passed_and_terminal_history(paths, monkeypatch):
    dest, repo = paths
    one = releases.release_id_for(**request(1))
    assert releases.release_status(dest, one) is None and not dest.exists()
    assert releases.deploy(dest, **request(1)) == one
    assert releases.release_status(dest, one) == "pending"
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    releases.smoke(dest, one, repo=repo)
    assert releases.release_status(dest, one) == "passed"
    with pytest.raises(ValueError, match="current pending"):
        releases.abort(dest, one, reason="late abort of passed release")
    two = releases.deploy(dest, **request(2))
    with pytest.raises(ValueError, match="current pending"):
        releases.abort(dest, one, reason="late abort while another item is pending")
    assert releases.release_status(dest, two) == "pending" and releases.active_release(dest) == two
    releases.abort(dest, two, reason="precondition changed")
    assert releases.release_status(dest, two) == "aborted"
    three = releases.deploy(dest, **request(3))
    (dest / "releases" / three / "bridge.py").write_bytes(b"fixture byte change")
    with pytest.raises(ValueError, match="digest"):
        releases.release_status(dest, three)
    with pytest.raises(RuntimeError, match="restored"):
        releases.smoke(dest, three, repo=repo)
    assert releases.release_status(dest, three) == "failed"
    assert releases.release_status(dest, one) == "passed" and releases.active_release(dest) == one
    assert releases.release_status(dest, "0"*64) is None


def test_changed_rollback_reference_does_not_restore_an_older_passed_release(paths, monkeypatch):
    dest, repo = paths
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    one = releases.deploy(dest, **request(1))
    releases.smoke(dest, one, repo=repo)
    two = releases.deploy(dest, **request(2))
    releases.smoke(dest, two, repo=repo)
    three = releases.deploy(dest, **request(3))
    with closing(sqlite3.connect(dest / "release.sqlite3")) as db, db:
        db.execute("UPDATE attempts SET previous=? WHERE id=?", (one, three))
    with pytest.raises(RuntimeError, match="rollback pointer mismatch"):
        releases.abort(dest, three, reason="precondition changed")
    assert releases.active_release(dest) is None


def test_conditional_abort_recovers_corrupt_pending_without_touching_other_activations(paths, monkeypatch):
    dest, repo = paths
    unknown = "0"*64
    assert not releases.abort_if_pending(dest, unknown, reason="no store") and not dest.exists()
    one = releases.deploy(dest, **request(1))
    monkeypatch.setattr(releases, "run_discount_smoke", lambda *args: None)
    releases.smoke(dest, one, repo=repo)
    assert not releases.abort_if_pending(dest, one, reason="already passed")
    two = releases.deploy(dest, **request(2, item="SECOND"))
    (dest / "releases" / two / "policy").unlink()
    before = history(dest)
    assert not releases.abort_if_pending(dest, unknown, reason="unknown id")
    assert not releases.abort_if_pending(dest, one, reason="wrong id")
    assert history(dest) == before
    assert releases.abort_if_pending(dest, two, reason="main moved")
    assert releases.active_release(dest) == one
    assert releases.release_status(dest, two) == "aborted"
    assert not releases.abort_if_pending(dest, two, reason="retry")
    assert history(dest)[-1] == (two, "aborted", one, "main moved", None)


def test_missing_catalog_never_turns_a_used_destination_into_a_fresh_one(paths):
    dest, _ = paths
    one = releases.deploy(dest, **request(1))
    releases.abort(dest, one, reason="authorization consumed")
    (dest / "release.sqlite3").write_bytes(b"")
    with pytest.raises(ValueError, match="missing release history"):
        releases.deploy(dest, **request(1))


def test_restart_during_first_catalog_initialization_has_no_activation(paths):
    dest, _ = paths
    dest.mkdir(mode=0o700)
    (dest / "release.sqlite3").touch(mode=0o600)
    intent = releases.release_id_for(**request(1))
    assert releases.active_release(dest) is None
    assert releases.release_status(dest, intent) is None
    assert not releases.abort_if_pending(dest, intent, reason="initialization interrupted")
    assert releases.deploy(dest, **request(1)) == intent
