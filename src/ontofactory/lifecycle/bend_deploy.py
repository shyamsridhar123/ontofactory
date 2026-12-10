"""Operator-local discount releases. A destination is a dedicated private directory outside Git.

The caller authenticates the current merge, receipt, CI, gate, image and exact product bytes.
Commit hashes are identities, not a clock: only the caller knows whether an unseen merge is stale.
The destination consumes each authorization once, across all items in the same repository.
Resolve its SQLite current pointer with active_release(); the bundle is releases/<id>/{bridge.py,policy}.
Neither the checkout nor the deployment catalog is an input to the smoke container.

A process exit releases the destination lease. A committed pending activation can be smoked or
aborted by its exact ID after restart. An interrupted install can leave unpublished staging files;
no directory listing is ever used to choose a current or last-good release.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from ..pdd.bend_build import _MAX_BINARY, _elf
from ..pdd.bend_manifest import _parts, validate_items
from ..pdd.bend_smoke import run_discount_smoke
from . import bend_state as state
from .checkout_lease import checkout_lease
from .integrity import _commit


_DB = "release.sqlite3"
_PINS = ("repository", "item", "merge_sha", "receipt_head", "gate_sha256", "ci_sha256",
         "python_image", "binary_sha256", "bridge_sha256")
_MAX_BRIDGE = 4 * 1024**2


def require_reference_gate(gate):
    """The discount-v1 catalog cannot activate, recover or re-smoke a framework site/package."""
    if (type(gate.get("version")) is not int or gate["version"] != 1
            or "application_profile_sha256" in gate or "application_backend" in gate):
        raise ValueError("Profile-based qualification is CI only: no package release, site activation or rollback protocol")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _id(pins):
    return _sha(json.dumps({"format": "discount-v1", **{k: pins[k] for k in _PINS}},
                           sort_keys=True, separators=(",", ":")).encode())


def _disjoint(a, b):
    return not (a.is_relative_to(b) or b.is_relative_to(a))


def _require_local_volume(path):
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):  # removable, fixed, RAM
            raise ValueError("release destination requires a local volume")
        return
    if not sys.platform.startswith("linux"):
        raise OSError("the release destination requires Windows or Linux")
    # SQLite and atomic directory publication require a local filesystem, not NFS/SMB/FUSE.
    # Check enclosing mounts including paths with escaped spaces; refuse submounts in the store.
    mounts = []
    for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
        pre, post = line.split(b" - ", 1)
        name = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), pre.split()[4])
        mount = Path(os.fsdecode(name))
        if path.is_relative_to(mount):
            mounts.append((len(mount.parts), post.split()[0]))
        elif mount.is_relative_to(path):
            raise ValueError("release destination contains another mount")
    fs = max(mounts, key=lambda entry: entry[0])[1] if mounts else None
    if fs not in {b"ext2", b"ext3", b"ext4", b"xfs", b"btrfs", b"zfs", b"tmpfs", b"overlay", b"f2fs"}:
        raise ValueError("release destination requires a supported local filesystem")


@contextmanager
def _store(destination, *, create=False, repo=None):
    root = Path(destination)
    if (not root.is_absolute() or ".." in root.parts or root.drive.startswith("\\\\")
            or any(not part.isprintable() for part in root.parts)
            or (os.name == "nt" and any(":" in p or p.endswith((".", " ")) or Path(p).is_reserved()
                                        for p in root.parts[1:]))):
        raise ValueError("expected an absolute local destination without aliases or traversal")
    _require_local_volume(root)
    checkout = state._directory(repo) if repo is not None else Path(__file__).resolve().parent
    resolved = root.resolve()
    with ExitStack() as leases:
        # Two simultaneous first installs at X and X/Y must not both see an unclaimed namespace.
        if create and not os.path.lexists(resolved / _DB):
            release = state._try_lock("release.namespace")
            if release is None:
                raise TimeoutError("another operator is initializing a release destination")
            leases.callback(release)
        if (not _disjoint(resolved, checkout) or not _disjoint(resolved, Path.home() / ".ontofactory/bend-state")
                or any(os.path.lexists(p / ".git") or (
                    (p / "HEAD").is_file() and (p / "objects").is_dir() and (p / "refs").is_dir())
                       for p in (resolved, *resolved.parents))
                or any(os.path.lexists(p / _DB) for p in resolved.parents)):
            raise ValueError("destination overlaps a checkout, operator ledger or another destination")
        try:
            root = state._directory(root, create=create, private=True)
        except FileNotFoundError:
            if create:
                raise
            yield None
            return
        # Directory identity, not item name or caller spelling. Kernel releases it on process death.
        leases.enter_context(checkout_lease(root))
        if not os.path.lexists(root / _DB):
            if any(root.iterdir()):
                raise ValueError("refusing a nonempty directory without a release catalog")
            if not create:
                yield None
                return
        path = state._database(checkout, "release", root, create=create)
        with closing(sqlite3.connect(path, timeout=0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                if any(p.name not in {_DB, _DB + "-journal"} for p in root.iterdir()):
                    raise ValueError("refusing to reset missing release history in a populated destination")
                if not create:  # Process exit between first catalog creation and schema commit.
                    yield None
                    return
                db.execute("""CREATE TABLE attempts(
                    seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, repository TEXT NOT NULL, item TEXT NOT NULL,
                    merge_sha TEXT NOT NULL UNIQUE, receipt_head TEXT NOT NULL UNIQUE,
                    gate_sha256 TEXT NOT NULL UNIQUE, ci_sha256 TEXT NOT NULL UNIQUE,
                    python_image TEXT NOT NULL, binary_sha256 TEXT NOT NULL, bridge_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','passed','failed','aborted')),
                    previous TEXT REFERENCES attempts(id), restored_to TEXT REFERENCES attempts(id),
                    failure TEXT, rollback_failure TEXT,
                    CHECK((status IN ('pending','passed') AND failure IS NULL AND rollback_failure IS NULL
                           AND restored_to IS NULL) OR (status IN ('failed','aborted') AND failure IS NOT NULL AND
                           ((rollback_failure IS NULL AND restored_to IS previous)
                           OR (rollback_failure IS NOT NULL AND restored_to IS NULL)))))""")
                db.execute("CREATE TABLE current(slot INTEGER PRIMARY KEY CHECK(slot=1), id TEXT REFERENCES attempts(id))")
                db.execute("INSERT INTO current VALUES (1,NULL)")
                db.execute("PRAGMA user_version=1")
                db.commit()  # A crash while staging may leave only an empty, valid catalog.
                db.execute("BEGIN IMMEDIATE")
            elif version != 1:
                raise ValueError("unrecognized release catalog")
            yield db
            db.commit()


def _target(row):
    if row is None:
        return None
    return row["id"] if row["status"] in ("pending", "passed") else row["restored_to"]


def _current(db):
    last = db.execute("SELECT * FROM attempts ORDER BY seq DESC LIMIT 1").fetchone()
    current = db.execute("SELECT id FROM current WHERE slot=1").fetchone()
    if current is None or current[0] != _target(last):
        raise ValueError("current pointer mismatch with release history")
    return last


def _bundle(root, row):
    rid = state._digest(row["id"])
    if _id(row) != rid:
        raise ValueError("release metadata digest mismatch")
    folder = root / "releases" / rid
    state._directory(folder, private=True)
    if {p.name for p in folder.iterdir()} != {"policy", "bridge.py"}:
        raise ValueError("incomplete or unexpected release files")
    for name, digest, limit in (("policy", row["binary_sha256"], _MAX_BINARY),
                                ("bridge.py", row["bridge_sha256"], _MAX_BRIDGE)):
        path = folder / name
        info = state._inspect(path, directory=False)
        if os.name == "nt":
            state._windows_acl(path, private=True)
        elif info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("release files must be owned and writable only by the operator")
        if not 0 < info.st_size <= limit or _sha(path.read_bytes()) != digest:
            raise ValueError(f"{name} digest mismatch")
        if name == "policy" and os.name != "nt" and not info.st_mode & 0o001:
            raise ValueError("policy is not executable by the smoke cell")
    return folder


def _sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _install(root, row, binary, bridge):
    parent = state._directory(root / "releases", create=True, private=True)
    final = parent / row["id"]
    if not os.path.lexists(final):
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=parent) as tmp:
            folder = Path(tmp) / "bundle"
            folder.mkdir(mode=0o700)
            for name, data, mode in (("policy", binary, 0o755), ("bridge.py", bridge, 0o644)):
                path = folder / name
                with path.open("xb") as f:
                    f.write(data)
                    f.flush()
                    path.chmod(mode)
                    os.fsync(f.fileno())
            _sync_dir(folder)
            folder.rename(final)
    _bundle(root, row)  # Also checks an unpublished bundle left by an interrupted promotion.
    _sync_dir(parent)
    _sync_dir(root)


def _inputs(repository, item, merge_sha, receipt_head, gate_sha256, ci_sha256, python_image, binary_sha256,
            binary, glue):
    if len(_parts(repository)) != 2:
        raise ValueError("expected repository owner/name")
    validate_items([item])
    _commit(merge_sha)
    _commit(receipt_head)
    if not isinstance(python_image, str) or not python_image.startswith("sha256:"):
        raise ValueError("expected a pinned Python image ID")
    for pin in (python_image[7:], gate_sha256, ci_sha256, binary_sha256):
        state._digest(pin)
    if type(binary) is not bytes or len(binary) > _MAX_BINARY or _sha(binary) != binary_sha256:
        raise ValueError("runtime binary digest or size mismatch")
    _elf(binary)
    if type(glue) is not dict or set(glue) != {"bridge.py"}:
        raise ValueError("only the reference root bridge.py discount interface is supported")
    bridge = glue["bridge.py"]
    if type(bridge) is not bytes or not 0 < len(bridge) <= _MAX_BRIDGE:
        raise ValueError("expected nonempty, bounded adapter bytes")
    pins = dict(repository=repository.lower(), item=item, merge_sha=merge_sha, receipt_head=receipt_head,
                gate_sha256=gate_sha256, ci_sha256=ci_sha256, python_image=python_image,
                binary_sha256=binary_sha256, bridge_sha256=_sha(bridge))
    return pins, bridge


def release_id_for(*, repository: str, item: str, merge_sha: str, receipt_head: str, gate_sha256: str,
                   ci_sha256: str, python_image: str, binary_sha256: str, binary: bytes,
                   glue: dict[str, bytes]) -> str:
    """Validate inputs and compute the immutable release intent without touching a destination."""
    pins, _ = _inputs(repository, item, merge_sha, receipt_head, gate_sha256, ci_sha256, python_image,
                      binary_sha256, binary, glue)
    return _id(pins)


def deploy(destination: Path, *, repository: str, item: str, merge_sha: str, receipt_head: str,
           gate_sha256: str, ci_sha256: str, python_image: str, binary_sha256: str,
           binary: bytes, glue: dict[str, bytes]) -> str:
    """Install exact supplied bytes and atomically activate a pending release. Never rebuild or pull."""
    pins, bridge = _inputs(repository, item, merge_sha, receipt_head, gate_sha256, ci_sha256, python_image,
                           binary_sha256, binary, glue)
    rid = _id(pins)
    with _store(destination, create=True) as db:
        last = _current(db)
        if last and last["repository"] != pins["repository"]:
            raise ValueError("destination belongs to a different repository")
        if last and last["status"] == "pending":
            raise ValueError("another activation is still pending")
        previous = _target(last)
        if previous is not None:
            _validate_active(db, destination, previous)
        fields = ",".join(_PINS)
        placeholders = ",".join("?" for _ in _PINS)
        try:
            db.execute(f"INSERT INTO attempts(id,{fields},previous,status) VALUES (?,{placeholders},?,'pending')",
                       (rid, *(pins[k] for k in _PINS), previous))
        except sqlite3.IntegrityError as exc:
            raise ValueError("release authorization already consumed") from exc
        _install(destination, {"id": rid, **pins}, binary, bridge)
        db.execute("UPDATE current SET id=? WHERE slot=1", (rid,))
    return rid


def _lookup(db, rid):
    row = db.execute("SELECT * FROM attempts WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise ValueError("unknown release in destination history")
    return row


def _validate_active(db, destination, rid):
    row = _lookup(db, rid)
    if row["status"] not in ("passed", "pending"):
        raise ValueError("current release has no valid activation")
    _bundle(destination, row)


def active_release(destination: Path) -> str | None:
    """Read the actual pointer; reject corrupt bytes or inconsistent state rather than advertise it."""
    with _store(destination) as db:
        rid = _target(_current(db)) if db is not None else None
        if rid is not None:
            _validate_active(db, destination, rid)
        return rid


def release_status(destination: Path, release_id: str) -> str | None:
    """Return pending/passed/failed/aborted or None. Historical 'passed' does not mean still active."""
    state._digest(release_id)
    with _store(destination) as db:
        if db is None:
            return None
        if _target(_current(db)) == release_id:
            _validate_active(db, destination, release_id)
        row = db.execute("SELECT status FROM attempts WHERE id=?", (release_id,)).fetchone()
        return row[0] if row else None


def _pending(db, rid):
    row = _current(db) if db is not None else None
    if row is None or row["id"] != rid or row["status"] != "pending":
        raise ValueError("requested release is not the current pending activation")
    return row


def _exercise(destination, row, repo):
    folder = _bundle(destination, row)
    run_discount_smoke(repo, folder, row["python_image"], row["binary_sha256"], row["bridge_sha256"])
    _bundle(destination, row)  # Don't mark a changed bundle good, even if the earlier execution passed.


def _rollback(db, destination, rid, status, reason, *, repo=None):
    # The penultimate activation's *result*, not the last deployment of this particular item.
    prior = db.execute("SELECT * FROM attempts ORDER BY seq DESC LIMIT 1 OFFSET 1").fetchone()
    restored, error = _target(prior), None
    if restored != _lookup(db, rid)["previous"]:
        restored, error = None, "rollback pointer mismatch with activation history"
    if restored is not None:
        try:
            baseline = _lookup(db, restored)
            if baseline["status"] != "passed":
                raise ValueError("rollback target was never marked good")
            if repo is None:
                _bundle(destination, baseline)
            else:
                _exercise(destination, baseline, repo)
        except Exception as exc:
            restored, error = None, str(exc)[:512] or type(exc).__name__
    db.execute("UPDATE attempts SET status=?, restored_to=?, failure=?, rollback_failure=? WHERE id=?",
               (status, restored, reason, error, rid))
    db.execute("UPDATE current SET id=? WHERE slot=1", (restored,))
    db.commit()  # Record the failed attempt AND its actual disposition before raising.
    if error is not None:
        raise RuntimeError(f"{reason}; rollback failed: {error}; no active release")
    return restored


def _abort_reason(reason):
    if not isinstance(reason, str) or not reason.strip() or not reason.isprintable() or len(reason) > 512:
        raise ValueError("expected a short printable abort reason")
    return reason


def abort(destination: Path, release_id: str, *, reason: str) -> str | None:
    """Cancel only the current pending ID without running it. Supply a short non-secret operator reason."""
    state._digest(release_id)
    with _store(destination) as db:
        _pending(db, release_id)
        return _rollback(db, destination, release_id, "aborted", _abort_reason(reason))


def abort_if_pending(destination: Path, release_id: str, *, reason: str) -> bool:
    """Atomically cancel exactly this current pending activation. False means no change.

    Compare only the protected pointer and journal, not the possibly corrupt pending files.
    As with abort(), an invalid last-good is recorded and left inactive, then an error is raised.
    """
    state._digest(release_id)
    with _store(destination) as db:
        if db is None or not db.execute(
                """SELECT 1 FROM current c JOIN attempts a ON a.id=c.id
                   WHERE c.slot=1 AND c.id=? AND a.status='pending' AND a.seq=(SELECT max(seq) FROM attempts)""",
                (release_id,)).fetchone():
            return False
        _rollback(db, destination, release_id, "aborted", _abort_reason(reason))
        return True


def smoke(destination: Path, release_id: str, *, repo: Path) -> str:
    """Smoke the exact current pending release. On failure re-smoke last-good or leave nothing active."""
    state._digest(release_id)
    with _store(destination, repo=repo) as db:
        row = _pending(db, release_id)
        try:
            _exercise(destination, row, repo)
        except Exception as exc:
            reason = str(exc)[:512] or type(exc).__name__
            restored = _rollback(db, destination, release_id, "failed", reason, repo=repo)
            outcome = f"restored {restored}" if restored else "no last-good release"
            raise RuntimeError(f"release smoke failed: {reason}; {outcome}") from exc
        db.execute("UPDATE attempts SET status='passed' WHERE id=?", (release_id,))
    return release_id
