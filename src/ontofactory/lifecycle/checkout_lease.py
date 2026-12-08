"""Exclusive writer lease for a local mutable checkout, independent of work item or lane."""

import hashlib
import os
import sys
from contextlib import contextmanager
from pathlib import Path


class CheckoutBusy(TimeoutError):
    """Another writer holds the checkout; retry without making any changes."""


@contextmanager
def checkout_lease(repo: str | Path):
    """Fail fast if busy. Acquire once, before enrollment and any item lease; release on process exit."""
    root = Path(repo).resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(str(root))
    # Git invoked from a subdirectory changes the same HEAD. A linked worktree's .git is a file.
    root = next((p for p in (root, *root.parents) if (p / ".git").exists()), root)
    busy = f"another writer holds the checkout lease: {root}"

    if os.name == "nt" or sys.platform.startswith("linux"):
        from .bend_state import _try_lock

        # Use the directory identity across aliases (including bind mounts). Fall back to the
        # canonical path on filesystems without file IDs. Item lease keys are bare hex digests.
        info = root.stat()
        identity = (f"{info.st_dev}:{info.st_ino}".encode("ascii") if info.st_ino
                    else os.fsencode(os.path.normcase(root)))
        release = _try_lock("checkout." + hashlib.sha256(identity).hexdigest())
        if release is None:
            raise CheckoutBusy(busy)
        try:
            yield
        finally:
            release()
    else:
        # BSD/macOS: lock the directory itself, never a removable lockfile in the candidate tree.
        import fcntl

        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CheckoutBusy(busy) from exc
            yield
        finally:
            os.close(fd)
