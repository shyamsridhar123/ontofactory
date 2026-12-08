"""Adapt Python values to the verified Linux discount-policy program. No policy logic lives here."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def decode_decision(status: int, stdout: bytes, stderr: bytes) -> bool:
    if status or stderr or stdout not in (b"allow\n", b"deny\n"):
        raise RuntimeError("discount program failed or returned an invalid decision")
    return stdout == b"allow\n"


def permit(basis_points: int, manager_approved: bool, *, executable: Path, expected_sha256: str) -> bool:
    """Run inside the isolated Linux application/test cell, using its host-pinned release digest."""
    if type(basis_points) is not int or not 0 <= basis_points <= 10_000:
        raise ValueError("basis_points must be an integer from 0 to 10000")
    if type(manager_approved) is not bool:
        raise ValueError("manager_approved must be a boolean")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise ValueError("a trusted SHA256 artifact digest is required")
    if not executable.is_absolute():
        raise ValueError("expected an absolute executable path")
    with executable.open("rb") as program:
        if not stat.S_ISREG(os.fstat(program.fileno()).st_mode):
            raise ValueError("expected a regular executable")
        if hashlib.file_digest(program, "sha256").hexdigest() != expected_sha256:
            raise ValueError("discount program digest mismatch")
        if sys.platform != "linux":
            raise RuntimeError("run the Linux discount program inside its Linux container")
        # Execute the very descriptor we hashed, not a second lookup of its path. The
        # deployment supplies a read-only artifact. Bound diagnostic storage with the
        # enclosing cell's private /tmp quota and never read unbounded output into RAM.
        fd = program.fileno()
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            proc = subprocess.run([f"/proc/self/fd/{fd}", str(basis_points), str(int(manager_approved))],
                                  pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                  cwd="/tmp", env={"LANG": "C"}, shell=False, timeout=5)
            stdout.seek(0)
            stderr.seek(0)
            return decode_decision(proc.returncode, stdout.read(7), stderr.read(1))
