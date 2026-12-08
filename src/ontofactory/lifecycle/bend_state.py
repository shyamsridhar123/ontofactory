"""Local operator approvals and runner checkpoints, never mounted in an agent cell.

Hold ``item_lease(repo, item, state_dir=...)`` around the *whole* run. Invalidate
the prior review before planning; record ``review_pins`` only after every review
and check freeze succeeds. Look up ``lease.approval(*contract_pins(repo, item))``
on the selected checkout. Call ``reserve_implementation`` before authoring,
``begin_check`` before the verifier, ``finish_check`` with its direct result,
and ``consume_repair`` before invoking a repair agent. A checkpoint is historical:
only a fresh match of epoch, revision, candidate and toolchain permits using a pin.

Only the separate local operator entry point may call ``operator_approve`` after
a person reviews both displayed pins. The OS login identifies the actor; it is
not proof that an arbitrary process running as that login is a person. The host
must isolate candidate execution and keep the checkout quiescent while hashing.
Select one private local state directory (Windows: operator-controlled ACLs and
ancestors). Do not expose it, its parent, or a host command channel to the cell.
The store executes no commands and saves no raw diagnostics, agent text or tokens.
"""
from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import socket
import sqlite3
import stat
import sys
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..pdd.bend import BendCheck
from ..pdd.bend_evidence import BendOutcome
from ..pdd.bend_manifest import _checked_path, _unique_pairs, load_manifest, validate_items
from ..pdd.intent import SPEC_OUTPUTS, clear_answers, parse_cards, spec_dir_hash, unreadable_cards
from .integrity import check_digest


@dataclass(frozen=True)
class Approval:
    epoch: str
    native_sha256: str
    spec_sha256: str
    max_repairs: int
    by: str
    specs_dir: str


@dataclass(frozen=True)
class Checkpoint:
    repairs_used: int
    revision: str | None
    snapshot_sha256: str | None
    toolchain_sha256: str | None
    status: str
    diagnostics_sha256: str | None
    record_sha256: str | None  # only a matching, completed kernel acceptance gets a pin
    implementation_reserved: bool


class RepairLimitReached(ValueError):
    """The operator's repair allowance for the current approval epoch is exhausted."""


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("expected lowercase SHA256 digest")
    return value


def _inspect(path, *, directory):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("linked Bend state or input path")
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        raise ValueError("expected an unlinked directory or regular file")
    return info


def _windows_acl(path, *, private, parent_can_add=False, direct_parent=False):
    """Conservative NTFS check: no foreign data access at the leaf or replacement via an ancestor."""
    import ctypes as c
    import struct

    api, kernel = c.windll.advapi32, c.windll.kernel32
    ptr = c.c_void_p

    def sid_text(sid):
        text = c.c_wchar_p()
        if not api.ConvertSidToStringSidW(sid, c.byref(text)):
            raise c.WinError()
        try:
            return text.value
        finally:
            kernel.LocalFree(c.cast(text, ptr))

    # TOKEN_USER, including a maximal SID, fits in 256 bytes. Use the effective
    # thread token (GetCurrentThreadEffectiveToken), not an environment identity.
    token = c.create_string_buffer(256)
    if not api.GetTokenInformation(ptr(-6), 1, token, len(token), c.byref(c.c_ulong())):
        raise c.WinError()
    trusted = {sid_text(ptr.from_buffer(token)), "S-1-5-18", "S-1-5-32-544"}  # user, SYSTEM, administrators
    if not private:  # TrustedInstaller commonly owns the system drive.
        trusted.add("S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")
    owner, acl, sd = ptr(), ptr(), ptr()
    err = api.GetNamedSecurityInfoW(str(path), 1, 5, c.byref(owner), None, c.byref(acl), None, c.byref(sd))
    if err:
        raise c.WinError(err)
    try:
        if not owner or sid_text(owner) not in trusted or not acl:
            raise ValueError("Bend state requires an operator-owned path with a restricted ACL")
        # Owner Rights and Creator Owner refer to the owner, which we checked.
        trusted.update(("S-1-3-4", "S-1-3-0"))
        # WRITE_DAC/OWNER, DELETE_CHILD, GENERIC_ALL. DELETE on an ancestor lets
        # another account substitute a directory only if it can add its replacement
        # to the parent. This matters for per-user Windows Temp directories.
        unsafe = 0x100C0040 | (0x10000 if parent_can_add else 0)
        add = 0x40000006  # GENERIC_WRITE, FILE_ADD_FILE/SUBDIRECTORY
        if direct_parent:
            unsafe |= add
        if private:
            unsafe |= 0xC0010117  # foreign data access, DELETE and generic read/write
        can_add = False
        count = c.c_ushort.from_address(acl.value + 4).value  # ACL.AceCount
        for i in range(count):
            ace = ptr()
            if not api.GetAce(acl, i, c.byref(ace)):
                raise c.WinError()
            kind, flags, _, rights = struct.unpack("<BBHI", c.string_at(ace, 8))
            if kind == 1 or (not private and flags & 8):  # deny; inherit-only on an ancestor
                continue
            if kind != 0:
                raise ValueError("unsupported Bend state ACL entry")
            if rights & (unsafe | add) and sid_text(ptr(ace.value + 8)) not in trusted:
                if rights & unsafe:
                    raise ValueError("Bend state needs a private operator ACL and trusted ancestors")
                can_add = True
        return can_add
    finally:
        kernel.LocalFree(sd)


def _directory(path, *, create=False):
    path = Path(path).expanduser().absolute()
    if ".." in path.parts or (os.name == "nt" and path.drive.startswith("\\\\")):
        raise ValueError("expected a local repository or state path without parent traversal")
    can_add = False
    for parent in (*reversed(path.parents), path):
        try:
            info = _inspect(parent, directory=True)
        except FileNotFoundError:
            if not create:
                raise
            parent.mkdir(mode=0o700, exist_ok=True)
            info = _inspect(parent, directory=True)
        if create and os.name == "nt":
            can_add = _windows_acl(parent, private=parent == path, parent_can_add=can_add,
                                   direct_parent=parent == path.parent)
        elif create:
            # Validate each parent before creating anything below it. A sticky
            # root-owned /tmp is safe; an ordinary shared writable directory isn't.
            if (info.st_uid not in (0, os.geteuid())
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
                    or (parent == path and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
                raise ValueError("Bend state needs a private operator-owned directory and trusted ancestors")
    return path.resolve(strict=True)


def contract_pins(repo, item, specs_dir="specs") -> tuple[str, str]:
    """Native byte-exact digest plus the existing full freeze, including cards/checks.

    Verify exact check coverage and actual file digests before hashing. Refuse
    links even in extra spec files before letting the legacy directory hasher read.
    """
    repo = _directory(repo)
    return _pins(repo, load_manifest(repo, specs_dir, item))


def review_pins(repo, item, specs_dir="specs") -> tuple[str, str]:
    """Native digest and reviewed-plan digest, not a grant. Hash a sorted map of
    frozen spec paths to normalized content digests. Only the root cards' Answer
    and Approved by fields are cleared using the lifecycle parser; questions,
    options, context, requirements, order, and even fenced excerpts stay bound.
    """
    repo = _directory(repo)
    return _pins(repo, load_manifest(repo, specs_dir, item), review=True)


def _pins(repo, manifest, *, review=False):
    spec = repo / manifest.spec
    cards = _checked_path(repo, f"{manifest.spec}/decision-cards.md")
    freeze = _checked_path(repo, f"{manifest.spec}/checks.json", must_exist=bool(manifest.boundary_files))
    if freeze.exists():
        data = json.loads(freeze.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not (isinstance(data, dict) and set(data) == {"checks"} and isinstance(data["checks"], dict)
                and set(data["checks"]) == set(manifest.boundary_files)):
            raise ValueError("checks.json must freeze exactly the manifest boundary files")
        for name, frozen in data["checks"].items():
            actual = check_digest(_checked_path(repo, name).read_bytes())
            if actual == check_digest(b"") or _digest(frozen) != actual:
                raise ValueError("missing, empty or changed frozen Bend boundary check")

    reviewed = {}

    def walk(directory):
        for path in directory.iterdir():
            directory_entry = stat.S_ISDIR(path.lstat().st_mode)
            _inspect(path, directory=directory_entry)
            if directory_entry:
                walk(path)
            elif review:
                rel = path.relative_to(spec)
                if path.name in SPEC_OUTPUTS or path.suffix == ".pyc" or "__pycache__" in rel.parts:
                    continue
                raw = path.read_bytes()
                if path == cards:
                    text = raw.decode("utf-8-sig")
                    parsed = parse_cards(text)
                    if not parsed or len({c.number for c in parsed}) != len(parsed) or unreadable_cards(text):
                        raise ValueError("review requires unambiguous decision cards")
                    raw = clear_answers(text, set(range(len(parsed)))).encode()
                reviewed[rel.as_posix()] = check_digest(raw)

    walk(spec)
    digest = (hashlib.sha256(json.dumps(reviewed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
              if review else spec_dir_hash(spec))
    return manifest.approval_digest(repo), digest


def _actor():
    if os.name == "nt":
        name = os.getlogin()  # GetUserNameW, not the USERNAME environment variable
    else:
        import pwd
        uid = os.geteuid()
        try:
            name = pwd.getpwuid(uid).pw_name
        except KeyError:
            name = f"uid:{uid}"  # A numeric process principal does not require an NSS name.
    if not name or not name.strip() or not name.isprintable() or name.casefold() in {"agent", "simulated"}:
        raise ValueError("a local operator identity is required")
    return name


def _try_lock(key):
    # Kernel-owned names, not sentinel files or PIDs. The name spans all state
    # directory selections for this checkout/item; the last handle close releases it.
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        ctypes.set_last_error(0)
        handle = kernel.CreateMutexW(None, False, "Global\\OntoFactory.Bend." + key)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel.CloseHandle(handle)
            return None
        return lambda: kernel.CloseHandle(handle)
    if not sys.platform.startswith("linux"):
        raise OSError("the Bend runner lease requires Windows or Linux")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.bind("\0ontofactory.bend." + key)  # Linux abstract namespace; no filesystem entry
    except OSError as exc:
        sock.close()
        if exc.errno == errno.EADDRINUSE:
            return None
        raise
    return sock.close


_SCHEMA = """
CREATE TABLE approval(epoch TEXT PRIMARY KEY, native TEXT NOT NULL, spec TEXT NOT NULL,
                      max_repairs INTEGER NOT NULL, actor TEXT NOT NULL, specs_dir TEXT NOT NULL);
CREATE TABLE checkpoint(epoch TEXT PRIMARY KEY REFERENCES approval(epoch), used INTEGER NOT NULL DEFAULT 0,
                        revision TEXT, snapshot TEXT, toolchain TEXT, status TEXT NOT NULL DEFAULT 'unchecked',
                        diagnostics TEXT, record TEXT);
"""

_REVIEW_SCHEMA = """
ALTER TABLE checkpoint ADD COLUMN implemented INTEGER NOT NULL DEFAULT 0;
-- Development stores predate the first-implementation ledger. Never assume a
-- free call is still available or accept a historical pin without a review.
UPDATE checkpoint SET implemented=1,record=NULL;
CREATE TABLE plan(slot INTEGER PRIMARY KEY CHECK(slot=1), native TEXT, review TEXT,
                  granted_review TEXT, epoch TEXT REFERENCES approval(epoch));
INSERT INTO plan(slot) VALUES (1);
PRAGMA user_version=1;
COMMIT;
"""


def _database(repo, key, state_dir):
    root = Path(state_dir if state_dir is not None else Path.home() / ".ontofactory/bend-state").expanduser().absolute()
    if os.name == "nt" and root.drive.startswith("\\\\"):
        raise ValueError("Bend state requires a local filesystem")
    resolved = root.resolve()
    if (resolved.is_relative_to(repo) or repo.is_relative_to(resolved)
            or any(os.path.lexists(p / ".git") for p in (root, *root.parents))):
        raise ValueError("Bend state must be outside the candidate checkout and other Git worktrees")
    root = _directory(root, create=True)
    db = root / (key + ".sqlite3")
    # SQLite can recover a hot journal after a crash. Its auxiliary files must
    # satisfy the same host-only, regular-file rules as the database.
    for suffix in ("", "-journal", "-wal", "-shm"):
        path = db.with_name(db.name + suffix)
        try:
            info = _inspect(path, directory=False)
        except FileNotFoundError:
            continue
        if os.name == "nt":
            _windows_acl(path, private=True)
        elif info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("expected a private operator-owned state file")
    fd = os.open(db, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(fd)
    return db


@contextmanager
def item_lease(repo, item, state_dir=None, timeout_s=0):
    """Exclusively run one item across local processes. Finite timeout, zero for fail-fast."""
    validate_items([item])
    repo = _directory(repo)
    if type(timeout_s) not in (float, int) or not math.isfinite(timeout_s) or timeout_s < 0:
        raise ValueError("lease timeout must be nonnegative and finite")
    key = hashlib.sha256(os.fsencode(os.path.normcase(repo)) + b"\0" + item.casefold().encode()).hexdigest()
    deadline = time.monotonic() + timeout_s
    while (release := _try_lock(key)) is None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("another runner holds the Bend item lease")
        time.sleep(min(left, 0.05))
    try:
        path = _database(repo, key, state_dir)
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            version, = db.execute("PRAGMA user_version").fetchone()
            if version == 0:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables and tables != {"approval", "checkpoint"}:
                    raise ValueError("unrecognized Bend state schema")
                db.executescript("BEGIN IMMEDIATE;\n" + ("" if tables else _SCHEMA) + _REVIEW_SCHEMA)
            elif version != 1:
                raise ValueError("unsupported Bend state version")
            lease = ItemLease(repo, item, db)
            try:
                yield lease
            finally:
                lease._db = None
    finally:
        release()


class ItemLease:
    """Use only the object yielded by ``item_lease``; handles expire on context exit."""

    def __init__(self, repo, item, db):
        self._repo, self._item, self._db = repo, item, db
        self._checking = self._reviewing = False

    def _active(self):
        if self._db is None:
            raise RuntimeError("Bend item lease has ended")
        row = self._db.execute("SELECT a.epoch,a.native,a.spec,a.max_repairs,a.actor,a.specs_dir FROM approval a "
                               "JOIN plan p ON p.epoch=a.epoch AND p.native=a.native AND p.review=p.granted_review "
                               "WHERE p.slot=1").fetchone()
        return Approval(*row) if row else None

    def invalidate_review(self):
        """Commit before the first planner/reviewer call. Even a failed no-op replan blocks all grants."""
        if self._db is None:
            raise RuntimeError("Bend item lease has ended")
        with self._db:
            self._db.execute("UPDATE plan SET native=NULL,review=NULL WHERE slot=1")
            self._db.execute("UPDATE checkpoint SET record=NULL WHERE epoch=(SELECT epoch FROM plan WHERE slot=1)")
        self._checking = False
        self._reviewing = True

    def record_review(self, native_sha256, review_sha256):
        """Host-only: publish review_pins after successful reviews on this lease; not human approval."""
        if self._db is None or not self._reviewing:
            raise ValueError("invalidate the Bend review on this lease before recording its completion")
        with self._db:
            self._db.execute("UPDATE plan SET native=?,review=? WHERE slot=1",
                             (_digest(native_sha256), _digest(review_sha256)))
        self._reviewing = False

    def approval(self, native_sha256, spec_sha256) -> Approval | None:
        """Return the active grant only for both independently computed pins."""
        pins = _digest(native_sha256), _digest(spec_sha256)
        a = self._active()
        return a if a and pins == (a.native_sha256, a.spec_sha256) else None

    def _require(self, approval, *, current=False):
        if self._active() != approval or not isinstance(approval, Approval):
            raise ValueError("missing or stale Bend approval epoch")
        if current and contract_pins(self._repo, self._item, approval.specs_dir) != (
                approval.native_sha256, approval.spec_sha256):
            raise ValueError("stale Bend contract pins")

    def checkpoint(self, approval) -> Checkpoint:
        """Last host check and consumed repair count for this epoch, not a fresh verdict."""
        self._require(approval)
        row = self._db.execute("SELECT used,revision,snapshot,toolchain,status,diagnostics,record,implemented "
                               "FROM checkpoint WHERE epoch=?", (approval.epoch,)).fetchone()
        if row is None:
            raise ValueError("missing Bend epoch checkpoint")
        return Checkpoint(*row[:-1], bool(row[-1]))

    def consume_repair(self, approval) -> int:
        """Durably reserve before any agent call. Never refund a crash, error or timeout."""
        return self._reserve(approval, implementation=False)

    def reserve_implementation(self, approval) -> int:
        """Reserve authoring before calling an agent. The first call is free; all repeats use a repair."""
        return self._reserve(approval, implementation=True)

    def _reserve(self, approval, *, implementation):
        self._require(approval, current=True)
        cp = self.checkpoint(approval)
        used = cp.repairs_used + int(not implementation or cp.implementation_reserved)
        if used > approval.max_repairs:
            raise RepairLimitReached("Bend repair limit reached for the approved epoch")
        with self._db:
            self._db.execute("UPDATE checkpoint SET used=?,implemented=?,record=NULL WHERE epoch=?",
                             (used, implementation or cp.implementation_reserved, approval.epoch))
        self._checking = False
        return used

    def begin_check(self, approval, *, revision, snapshot_sha256, toolchain_sha256):
        """Persist pending identity and invalidate *all* old verdict pins before calling the verifier."""
        self._checking = False
        self._require(approval, current=True)
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("expected a full Git commit")
        with self._db:
            self._db.execute("UPDATE checkpoint SET revision=?,snapshot=?,toolchain=?,status='pending',"
                             "diagnostics=NULL,record=NULL WHERE epoch=?",
                             (revision, _digest(snapshot_sha256), _digest(toolchain_sha256), approval.epoch))
        self._checking = True

    def finish_check(self, approval, check: BendCheck) -> Checkpoint:
        """Publish the direct host-verifier result. Never accept candidate-supplied evidence."""
        pending, self._checking = self._checking, False
        cp = self.checkpoint(approval)
        if not pending or cp.status != "pending":
            raise ValueError("no pending Bend check owned by this lease")
        ev = check.evidence
        ident = ev.identity
        diag = hashlib.sha256(check.diagnostics).hexdigest()
        log = json.loads(check.diagnostics)
        if (diag != ev.diagnostics_sha256 or ident.item != self._item
                or ident.toolchain_sha256 != cp.toolchain_sha256
                or not isinstance(log, list) or not log or log[0] != {"commit": cp.revision}):
            raise ValueError("Bend result does not match pending check or diagnostic pins")
        manifest = load_manifest(self._repo, approval.specs_dir, self._item)
        current = (_pins(self._repo, manifest) == (approval.native_sha256, approval.spec_sha256)
                   and ident.approval_sha256 == approval.native_sha256
                   and ident.snapshot_sha256 == cp.snapshot_sha256 == manifest.candidate_digest(self._repo))
        outcome = ev.outcome if current else BendOutcome.STALE
        pin = hashlib.sha256(ev.to_bytes()).hexdigest() if outcome == BendOutcome.KERNEL_ACCEPTED else None
        with self._db:
            self._db.execute("UPDATE checkpoint SET status=?,diagnostics=?,record=? WHERE epoch=?",
                             (outcome.value, diag, pin, approval.epoch))
        if outcome != ev.outcome:
            raise ValueError("stale Bend contract or candidate pins")
        return self.checkpoint(approval)


def operator_approve(repo, item, *, native_sha256, spec_sha256, max_repairs, state_dir=None,
                     specs_dir="specs", approver_kind="person", by=None) -> Approval:
    """Record a separately authorized local human action on the two exact displayed pins.

    Never call from an agent or runner. ``by``, if supplied, must match the OS
    principal and cannot substitute for it. Require a matching host-reviewed
    plan. Reactivating exactly the same contract (even after another contract)
    preserves its epoch, original limit and charges.
    """
    actor = _actor()
    if approver_kind != "person" or (by is not None and by != actor):
        raise ValueError("Bend approval requires the authenticated local operator")
    if type(max_repairs) is not int or not 0 <= max_repairs <= 2**63 - 1:
        raise ValueError("expected a nonnegative repair limit")
    with item_lease(repo, item, state_dir=state_dir) as lease:
        if contract_pins(repo, item, specs_dir) != (_digest(native_sha256), _digest(spec_sha256)):
            raise ValueError("displayed Bend approval pins are stale")
        review = review_pins(repo, item, specs_dir)
        db = lease._db
        if db.execute("SELECT native,review FROM plan WHERE slot=1").fetchone() != review:
            raise ValueError("the current Bend plan has no matching completed host review")
        known = db.execute("SELECT epoch,native,spec,max_repairs,actor,specs_dir FROM approval "
                           "WHERE native=? AND spec=? AND specs_dir=?", (native_sha256, spec_sha256, specs_dir)).fetchall()
        if len(known) > 1:
            raise ValueError("duplicate legacy Bend grants require operator reconciliation")
        a = (Approval(*known[0]) if known else
             Approval(uuid.uuid4().hex, native_sha256, spec_sha256, max_repairs, actor, specs_dir))
        if a == lease._active():
            return a
        with db:
            if not known:
                db.execute("INSERT INTO approval VALUES (?,?,?,?,?,?)",
                           (a.epoch, native_sha256, spec_sha256, max_repairs, actor, specs_dir))
                db.execute("INSERT INTO checkpoint(epoch) VALUES (?)", (a.epoch,))
            else:
                db.execute("UPDATE checkpoint SET record=NULL WHERE epoch=?", (a.epoch,))
            db.execute("UPDATE plan SET epoch=?,granted_review=? WHERE slot=1", (a.epoch, review[1]))
        return a
