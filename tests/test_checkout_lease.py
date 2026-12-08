import os
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.lifecycle.checkout_lease import checkout_lease


_CHILD = """
import os, sys
sys.path.insert(0, sys.argv[1])
from ontofactory.lifecycle.checkout_lease import CheckoutBusy, checkout_lease

try:
    with checkout_lease(sys.argv[2]):
        if sys.argv[3] == "crash":
            os._exit(23)  # No finally blocks or normal interpreter shutdown.
except CheckoutBusy:
    sys.exit(75)
"""


def _child(repo, *, crash=False):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-c", _CHILD, str(Path(__file__).resolve().parents[1] / "src"),
         str(repo), "crash" if crash else "normal"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".git").mkdir()
    return tmp_path


def test_competing_processes_share_one_lease_per_checkout(repo):
    subdir, other = repo / "src", repo / "nested-worktree"
    subdir.mkdir()
    other.mkdir()
    (other / ".git").write_text("gitdir: ../.git/worktrees/other\n", encoding="utf-8")
    with checkout_lease(repo):
        busy = _child(other / ".." / subdir.name)
        assert busy.returncode == 75, busy.stderr
        independent = _child(other)
        assert independent.returncode == 0, independent.stderr
    released = _child(repo)
    assert released.returncode == 0, released.stderr


def test_crashed_holder_needs_no_cleanup(repo):
    holder = _child(repo, crash=True)
    assert holder.returncode == 23, holder.stderr
    with checkout_lease(repo):
        assert list(repo.iterdir()) == [repo / ".git"]


def test_lease_is_released_when_caller_raises(repo):
    with pytest.raises(RuntimeError, match="stage failed"), checkout_lease(repo):
        raise RuntimeError("stage failed")
    with checkout_lease(repo):
        pass


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX directory locking")
def test_bsd_fallback_locks_the_directory_itself(repo, monkeypatch):
    import fcntl
    from types import SimpleNamespace
    from ontofactory.lifecycle import checkout_lease as leases

    monkeypatch.setattr(leases, "sys", SimpleNamespace(platform="darwin"))
    fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(leases.CheckoutBusy), checkout_lease(repo):
            pytest.fail("another descriptor already holds this directory")
    finally:
        os.close(fd)
    with checkout_lease(repo):
        assert list(repo.iterdir()) == [repo / ".git"]
