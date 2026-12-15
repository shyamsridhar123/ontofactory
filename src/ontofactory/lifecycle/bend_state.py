"""Local operator approvals and runner checkpoints, never mounted in an agent cell.

Hold ``item_lease(repo, item, state_dir=...)`` around the *whole* run. Invalidate
the prior review before planning; record ``review_pins`` only after every review
and check freeze succeeds. Look up ``lease.approval(*contract_pins(repo, item))``
on the selected checkout. Call ``reserve_implementation`` before authoring,
``begin_check`` before the verifier, ``finish_check`` with its direct result,
and ``consume_repair`` before invoking a repair agent. A checkpoint is historical:
only a fresh match of epoch, revision, candidate and toolchain permits using a pin.

Call ``invalidate_application`` before even checking gate options. Only a fresh
``finish_check`` on this lease permits one ``record_application`` with direct
successful host observations, never a payload read from a receipt. ``application``
checks Git and approval freshness; the caller must independently compare its
current base, images, entry, rule policy and (for profiled checks) operator profile. ``provenance`` is historical only.

Only the separate local operator entry point may call ``operator_approve`` after
a person reviews both displayed pins. The OS login identifies the actor; it is
not proof that an arbitrary process running as that login is a person. The host
must isolate candidate execution and keep the checkout quiescent while hashing.
Select one private local state directory (Windows: operator-controlled ACLs and
ancestors). Do not expose it, its parent, or a host command channel to the cell.
The store reads local Git objects and never runs candidate code. Only a fully accepted application
gate archives its exact kernel diagnostics. Failed or incomplete attempts retain a digest, not raw output.
"""
from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import shutil
import socket
import sqlite3
import stat
import sys
import time
import uuid
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from ..config import CHECK_RULES, RULE_MODES
from ..pdd.bend import BendCheck
from ..pdd.bend_cell import _capture, _outside_inputs
from ..pdd.bend_evidence import BendEvidence, BendIdentity, BendOutcome
from ..pdd.bend_manifest import _checked_path, _parts, _unique_pairs, load_manifest, validate_items
from ..pdd.intent import SPEC_OUTPUTS, clear_answers, parse_cards, spec_dir_hash, unreadable_cards
from .integrity import _commit, _tests, check_digest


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
    application_sha256: str | None = None  # a distinct, host-issued combined gate


class RepairLimitReached(ValueError):
    """The operator's repair allowance for the current approval epoch is exhausted."""


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("expected lowercase SHA256 digest")
    return value


def _read_git(repo, *args):
    """Local object plumbing only. Ignore ambient repository redirection, pagers and lazy fetches."""
    found = shutil.which("git.exe" if os.name == "nt" else "git")
    git = Path(found).resolve(strict=True) if found and os.path.isabs(found) else None
    if not git or not _outside_inputs(git, repo) or (os.name == "nt" and git.suffix.lower() != ".exe"):
        raise ValueError("a trusted Git client outside the candidate is required")
    env = {k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}
    env.update(PATH=str(git.parent), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_GRAFT_FILE=os.devnull, GIT_TERMINAL_PROMPT="0")
    proc = _capture([str(git), "--no-pager", "--no-replace-objects", "--literal-pathspecs",
                     f"--git-dir={repo / '.git'}", *args], git.parent, env, time.monotonic() + 30, 8 * 1024**2)
    if proc.error or proc.returncode:
        raise ValueError("cannot read the selected local Git candidate")
    return proc.stdout


def _head(repo):
    return _commit(_read_git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip())


def _tree(repo, revision, *paths):
    raw = _read_git(repo, "ls-tree", "--full-tree", "-r", "-t", "-z", _commit(revision) + "^{commit}", "--", *paths)
    tree = {}
    for record in raw.split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            if path in tree:
                raise ValueError("ambiguous path in tested Git tree")
            tree[path] = meta.split()
    return tree


def _content_sha256(tree, spec):
    receipts = {f"{spec}/receipt.{ext}".encode() for ext in ("json", "md")}
    parents = {path.rpartition(b"/")[0] for path in tree}
    h = hashlib.sha256()
    for path, (mode, kind, oid) in tree.items():  # Git's deterministic byte order, not locale/path collation
        if path in receipts and mode == b"100644" and kind == b"blob":
            continue
        # Nonempty directories are implicit in leaf names; keep explicit empty trees.
        if kind != b"tree" or path not in parents:
            h.update(b" ".join((mode, kind, oid)) + b"\t" + path + b"\0")
    return h.hexdigest()


def application_content_sha256(repo, item, *, revision, specs_dir="specs") -> str:
    """Hash NUL-framed ls-tree leaf records (mode/type/OID and raw path), except this item's two regular receipts."""
    validate_items([item])
    _parts(specs_dir)
    return _content_sha256(_tree(_directory(repo), revision), f"{specs_dir}/{item}")


def _committed_inputs(repo, manifest, tree):
    """Live approval and kernel checks must describe the immutable inputs the application tested."""
    spec = repo / manifest.spec
    prefix = (manifest.spec + "/").encode()
    native = set((*manifest.approved_files, *manifest.candidate_files))

    def frozen(p):
        return p.name not in SPEC_OUTPUTS and p.suffix != ".pyc" and "__pycache__" not in p.parts

    live = {p.relative_to(repo).as_posix() for p in spec.rglob("*") if p.is_file() and frozen(p.relative_to(spec))}
    committed = {path.decode() for path, (_, kind, _) in tree.items() if path.startswith(prefix)
                 and kind != b"tree" and frozen(Path(path[len(prefix):].decode()))}
    if committed != live:
        raise ValueError("working spec differs from tested Git candidate")
    for rel in native | live:
        mode, _, oid = tree.get(rel.encode(), (None, None, None))
        if mode not in (b"100644", b"100755"):
            raise ValueError("expected a regular committed Bend input")
        raw = (repo / rel).read_bytes()  # _pins and manifest.candidate_digest already checked for aliases
        git_oid = hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest().encode()
        if git_oid != oid and (rel in native or check_digest(raw) != check_digest(_read_git(
                repo, "cat-file", "blob", oid.decode("ascii")))):
            raise ValueError("working inputs differ from tested Git candidate")


_GATE_FIELDS = set(("version item epoch revision base content_sha256 approval_sha256 spec_sha256 snapshot_sha256 "
                    "kernel_sha256 toolchain_sha256 python_image entry binary_sha256 boundary suite fail_to_pass "
                    "rules").split())
_GATE_SCHEMAS = {
    1: _GATE_FIELDS,
    2: _GATE_FIELDS | {"application_backend", "application_profile_sha256", "service_images"},
}
def _validate_gate_schema(gate):
    """A v2 profile identifies the operator inputs; it never replaces the image, binary or test observations."""
    if (type(gate) is not dict or type(gate.get("version")) is not int
            or gate.keys() != _GATE_SCHEMAS.get(gate["version"])):
        raise ValueError("unverified: unknown or incomplete Bend application gate")
    if gate["version"] == 2:
        from ..adapters import backend_for_id
        backend_for_id(gate["application_backend"]).validate_service_images(gate["service_images"])
    if (not isinstance(gate["epoch"], str) or not gate["epoch"].strip()
            or _commit(gate["base"]) == _commit(gate["revision"])):
        raise ValueError("unverified: missing or invalid application identity")
    for key, value in gate.items():
        if key.endswith("_sha256"):
            _digest(value)
    if not isinstance(gate["python_image"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", gate["python_image"]):
        raise ValueError("unverified: unpinned Python image")
    boundary = gate["boundary"]
    if (type(boundary) is not list or not all(isinstance(t, str) for t in boundary)
            or len(set(boundary)) != len(boundary)):
        raise ValueError("unverified: invalid application boundary observations")
    if (not isinstance(gate["suite"], str) or not re.fullmatch(r"[1-9][0-9]* passed", gate["suite"])
            or type(gate["rules"]) is not dict or set(gate["rules"]) != set(CHECK_RULES)):
        raise ValueError("missing application suite or rule results")
    for rule in gate["rules"].values():
        if (not isinstance(rule, dict) or set(rule) != {"mode", "findings"} or rule["mode"] not in RULE_MODES
                or not isinstance(rule["findings"], list) or not all(isinstance(s, str) for s in rule["findings"])
                or (rule["mode"] == "block" and rule["findings"])):
            raise ValueError("blocking or unknown application rule result")
    if not isinstance(gate["fail_to_pass"], str) or "::" not in gate["fail_to_pass"]:
        raise ValueError("missing fail-to-pass node ID")


def _test_evidence(repo, manifest, tree, gate):
    if set(gate["boundary"]) != {test for _, tests in manifest.boundary_tests for test in tests}:
        raise ValueError("application did not pass exactly the required boundary tests")
    sources = json.loads((repo / manifest.spec / "bend.json").read_bytes())["sources"]
    if gate["entry"] not in sources:
        raise ValueError("application entry is not a declared build source")
    file, name = gate["fail_to_pass"].split("::", 1)
    path = file.encode()

    def node(entries):
        mode, _, oid = entries.get(path, (None, None, None))
        if mode not in (b"100644", b"100755"):
            return None
        return _tests(_read_git(repo, "cat-file", "blob", oid.decode("ascii"))).get(name)

    after = node(tree)
    if after is None or after == node(_tree(repo, gate["base"], file)):
        raise ValueError("fail-to-pass test is not a changed test of the selected base and candidate")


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


def _directory(path, *, create=False, private=False):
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
        if (private or create) and os.name == "nt":
            can_add = _windows_acl(parent, private=parent == path, parent_can_add=can_add,
                                   direct_parent=parent == path.parent)
        elif private or create:
            # Validate each parent before creating anything below it. A sticky
            # root-owned /tmp is safe; an ordinary shared writable directory isn't.
            if (info.st_uid not in (0, os.geteuid())
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
                    or (parent == path and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
                raise ValueError("Bend state needs a private operator-owned directory and trusted ancestors")
    return path.resolve(strict=True)


def contract_pins(repo, item, specs_dir="specs") -> tuple[str, str]:
    """Native law digest plus the full freeze, including semantic boundary-test bytes.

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
    Boundary-test bytes are also bound, normalizing only CRLF to LF.
    """
    repo = _directory(repo)
    return _pins(repo, load_manifest(repo, specs_dir, item), review=True)


def _pins(repo, manifest, *, review=False):
    spec = repo / manifest.spec
    cards = _checked_path(repo, f"{manifest.spec}/decision-cards.md")
    freeze = _checked_path(repo, f"{manifest.spec}/checks.json", must_exist=bool(manifest.boundary_files))
    boundaries = {}
    if freeze.exists():
        data = json.loads(freeze.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not (isinstance(data, dict) and set(data) == {"checks"} and isinstance(data["checks"], dict)
                and set(data["checks"]) == set(manifest.boundary_files)):
            raise ValueError("checks.json must freeze exactly the manifest boundary files")
        for name, frozen in data["checks"].items():
            raw = _checked_path(repo, name).read_bytes()
            actual = check_digest(raw)
            if actual == check_digest(b"") or _digest(frozen) != actual:
                raise ValueError("missing, empty or changed frozen Bend boundary check")
            # CRLF is equivalent Python source; trailing spaces inside literals are not.
            boundaries[name] = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()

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
    if boundaries:
        digest = hashlib.sha256(json.dumps(["bend-freeze/v2", digest, boundaries], sort_keys=True,
                                          separators=(",", ":")).encode()).hexdigest()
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

_GATE_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE evidence(digest TEXT PRIMARY KEY, kind TEXT NOT NULL, payload BLOB NOT NULL);
ALTER TABLE checkpoint ADD COLUMN application TEXT REFERENCES evidence(digest);
-- Old stores have no canonical kernel bytes. Keep grants and charges, not unverifiable passes.
UPDATE checkpoint SET record=NULL, status='unchecked' WHERE record IS NOT NULL OR status='kernel-accepted';
PRAGMA user_version=2;
COMMIT;
"""


def _state_root(state_dir=None):
    return Path(state_dir if state_dir is not None else Path.home() / ".ontofactory/bend-state").expanduser().absolute()


def _state_directory(repo, state_dir, *, create):
    root = _state_root(state_dir)
    if os.name == "nt" and root.drive.startswith("\\\\"):
        raise ValueError("Bend state requires a local filesystem")
    resolved = root.resolve()
    if (resolved.is_relative_to(repo) or repo.is_relative_to(resolved)
            or any(os.path.lexists(p / ".git") for p in (root, *root.parents))):
        raise ValueError("Bend state must be outside the candidate checkout and other Git worktrees")
    return _directory(root, create=create, private=True)


def _database(repo, key, state_dir, *, create=True):
    root = _state_directory(repo, state_dir, create=create)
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
    if create:
        fd = os.open(db, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
    elif not db.exists():
        raise FileNotFoundError("no protected Bend evidence for this checkout")
    return db


def _item_key(repo, item):
    return hashlib.sha256(os.fsencode(os.path.normcase(repo)) + b"\0" + item.casefold().encode()).hexdigest()


def _register_log_owner(repo, item, root, revision=None):
    scope = _directory(root / "log-scopes" / _item_key(repo, ""), create=True, private=True)
    # The per-item lease is case-insensitive on every platform. Use one directory for that same identity.
    matches = [p for p in scope.iterdir() if p.name.casefold() == item.casefold()]
    if len(matches) > 1:
        raise ValueError("ambiguous qualification index owner")
    entry = matches[0] if matches else scope / item
    _directory(entry / _commit(revision) if revision else entry, create=True, private=True)


def register_existing_log_owner(repo, item, state_dir=None):
    """Opt one explicitly named pre-index qualification ledger into discovery; never scan neighboring ledgers."""
    validate_items([item])
    repo = _directory(repo)
    with item_lease(repo, item, state_dir, existing_only=True) as lease:
        if lease is None or not log_policy(repo, item, lease, (), indexed=set())[0]:
            raise ValueError("no protected qualification evidence for the named checkout and item")
        _register_log_owner(repo, item, lease._state_dir)


def log_owners(repo, items, active):
    """Only this checkout's registered owners and known IDs. Never enumerate the host's opaque item DBs."""
    root = active._state_dir if active is not None else None
    owners = {item: set() for item in items}
    try:
        root = _state_directory(repo, root, create=False)
        scope = _directory(root / "log-scopes" / _item_key(repo, ""), private=True)
    except FileNotFoundError:
        return owners
    for item in validate_items([p.name for p in scope.iterdir()]):
        entry = _directory(scope / item, private=True)
        _database(repo, _item_key(repo, item), root, create=False)
        tips = owners.setdefault(item, set())
        for marker in entry.iterdir():
            _inspect(marker, directory=True)
            tips.add(_commit(marker.name))
    return owners


def status_only_log(repo, item, active, *, remember=False, gate_pins=()):
    """Qualification can restrict an item's audit transport, never grant it. Keep the restriction across epochs."""
    if not remember:
        return log_policy(repo, item, active, gate_pins)[0]
    with _log_lease(repo, item, active, remember=True) as lease, lease._db:
        branch = "refs/heads/factory/" + item
        refs = _read_git(repo, "for-each-ref", "--format=%(refname) %(objectname)", branch)
        heads = dict(line.split(" ", 1) for line in refs.decode().splitlines())
        # A direct prove registers its own checked revision. An arbitrary current branch is not this item's.
        _register_log_owner(repo, item, lease._state_dir, heads.get(branch))
        lease._store("status-only-log", b"status-only-log/v1")
    return True


def _log_lease(repo, item, active, *, remember=False):
    if active is not None and active._item.casefold() == item.casefold():
        return nullcontext(active)
    return item_lease(repo, item, state_dir=active._state_dir if active is not None else None,
                      existing_only=not remember)


def log_policy(repo, item, active, gate_pins, *, indexed=None):
    holder = _log_lease(repo, item, active)
    with holder as lease:
        if lease is None:
            return bool(gate_pins), set()
        profiles, tips = set(), set()
        known = set()
        for pin, raw in lease._db.execute("SELECT digest,payload FROM evidence WHERE kind='application'"):
            if hashlib.sha256(raw).hexdigest() != pin:
                raise ValueError("invalid archived application gate digest")
            gate = json.loads(raw, object_pairs_hook=_unique_pairs)
            _validate_gate_schema(gate)
            if gate["item"].casefold() != item.casefold():
                raise ValueError("archived application gate belongs to another item")
            known.add(pin)
            if gate["version"] == 2:
                profiles.add(pin)
                tips.add(_commit(gate["revision"]))
        for pin, raw in lease._db.execute("SELECT digest,payload FROM evidence WHERE kind='receipt-publication'"):
            kind, owner, gate, sha = json.loads(raw)
            if (hashlib.sha256(raw).hexdigest() != pin or kind != "bend-receipt/v1"
                    or owner.casefold() != item.casefold() or gate not in known):
                raise ValueError("invalid archived receipt publication")
            if gate in profiles:
                tips.add(_commit(sha))
        if indexed is not None:
            for tip in tips - indexed:  # backfill only v2 evidence read from this checkout's known item
                _register_log_owner(repo, item, lease._state_dir, tip)
        marked = lease._db.execute("SELECT 1 FROM evidence WHERE kind='status-only-log' LIMIT 1").fetchone()
        return bool(marked or profiles or set(gate_pins) - known), tips


@contextmanager
def evidence_reader(repo, item, state_dir=None):
    """Inspect an existing ledger without creating/upgrading one or competing with an active writer."""
    validate_items([item])
    repo = _directory(repo)
    key = _item_key(repo, item)
    release = _try_lock(key)
    if release is None:
        raise TimeoutError("another runner holds the Bend item lease")
    try:
        path = _database(repo, key, state_dir, create=False)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone() != (2,):
                raise ValueError("no readable version of the protected Bend ledger")
            reader = ItemLease(repo, item, db)
            try:
                yield reader
            finally:
                reader._db = None
    finally:
        release()


@contextmanager
def item_lease(repo, item, state_dir=None, timeout_s=0, *, existing_only=False):
    """Lock one item. An existing-only lookup yields None rather than creating or upgrading a ledger."""
    validate_items([item])
    if existing_only:
        # A legacy checkout need not be eligible for Bend, or even have an operator state directory.
        path = _state_root(state_dir) / (_item_key(Path(repo).resolve(), item) + ".sqlite3")
        try:
            path.lstat()
        except FileNotFoundError:
            yield None
            return
    repo = _directory(repo)
    if type(timeout_s) not in (float, int) or not math.isfinite(timeout_s) or timeout_s < 0:
        raise ValueError("lease timeout must be nonnegative and finite")
    key = _item_key(repo, item)
    deadline = time.monotonic() + timeout_s
    while (release := _try_lock(key)) is None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("another runner holds the Bend item lease")
        time.sleep(min(left, 0.05))
    try:
        path = _database(repo, key, state_dir, create=not existing_only)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            version, = db.execute("PRAGMA user_version").fetchone()
            if existing_only and version in (0, 1):  # predates protected delivery
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                expected = {"approval", "checkpoint"} | ({"plan"} if version == 1 else set())
                if ((tables or version) and tables != expected
                        or any(row[1] == "application" for row in db.execute("PRAGMA table_info(checkpoint)"))):
                    raise ValueError("unrecognized legacy Bend ledger; cannot exclude protected evidence")
                yield None
                return
            if version == 0:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables and tables != {"approval", "checkpoint"}:
                    raise ValueError("unrecognized Bend state schema")
                db.executescript("BEGIN IMMEDIATE;\n" + ("" if tables else _SCHEMA) + _REVIEW_SCHEMA)
                version = 1
            if version == 1:
                db.executescript(_GATE_SCHEMA)
            elif version != 2:
                raise ValueError("unsupported Bend state version")
            lease = ItemLease(repo, item, db)
            lease._state_dir = path.parent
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
        self._publish_kernel = None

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
            self._db.execute("UPDATE checkpoint SET record=NULL,application=NULL "
                             "WHERE epoch=(SELECT epoch FROM plan WHERE slot=1)")
        self._publish_kernel = None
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
        row = self._db.execute("SELECT used,revision,snapshot,toolchain,status,diagnostics,record,implemented,application "
                               "FROM checkpoint WHERE epoch=?", (approval.epoch,)).fetchone()
        if row is None:
            raise ValueError("missing Bend epoch checkpoint")
        return Checkpoint(*row[:-2], bool(row[-2]), row[-1])

    def consume_repair(self, approval) -> int:
        """Durably reserve before any agent call. Never refund a crash, error or timeout."""
        return self._reserve(approval, implementation=False)

    def reserve_implementation(self, approval) -> int:
        """Reserve authoring before calling an agent. The first call is free; all repeats use a repair."""
        return self._reserve(approval, implementation=True)

    def _reserve(self, approval, *, implementation):
        self.invalidate_application(approval)
        self._require(approval, current=True)
        cp = self.checkpoint(approval)
        used = cp.repairs_used + int(not implementation or cp.implementation_reserved)
        if used > approval.max_repairs:
            raise RepairLimitReached("Bend repair limit reached for the approved epoch")
        with self._db:
            self._db.execute("UPDATE checkpoint SET used=?,implemented=?,record=NULL WHERE epoch=?",
                             (used, implementation or cp.implementation_reserved, approval.epoch))
        return used

    def begin_check(self, approval, *, revision, snapshot_sha256, toolchain_sha256):
        """Persist pending identity and invalidate *all* old verdict pins before calling the verifier."""
        self.invalidate_application(approval)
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
                   and ident == self._identity(approval, manifest, cp)
                   and ident.snapshot_sha256 == cp.snapshot_sha256)
        outcome = ev.outcome if current else BendOutcome.STALE
        with self._db:
            pin = self._store("kernel", ev.to_bytes()) if outcome == BendOutcome.KERNEL_ACCEPTED else None
            self._db.execute("UPDATE checkpoint SET status=?,diagnostics=?,record=? WHERE epoch=?",
                             (outcome.value, diag, pin, approval.epoch))
        self._publish_kernel = (pin, check.diagnostics) if pin else None
        if outcome != ev.outcome:
            raise ValueError("stale Bend contract or candidate pins")
        return self.checkpoint(approval)

    def _identity(self, approval, manifest, cp):
        return BendIdentity(backend="bend", item=self._item, subject=manifest.subject, entrypoint=manifest.entrypoint,
                            approval_sha256=approval.native_sha256, snapshot_sha256=manifest.candidate_digest(self._repo),
                            toolchain_sha256=cp.toolchain_sha256, required_laws=manifest.required_laws)

    def _blob(self, kind, pin):
        if self._db is None:
            raise RuntimeError("Bend item lease has ended")
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
            return None
        row = self._db.execute("SELECT payload FROM evidence WHERE digest=? AND kind=?", (pin, kind)).fetchone()
        if row and type(row[0]) is bytes and hashlib.sha256(row[0]).hexdigest() == pin:
            return row[0]
        return None

    def _store(self, kind, data):
        """Insert immutable evidence in the caller's checkpoint transaction; never replace old bytes."""
        pin = hashlib.sha256(data).hexdigest()
        self._db.execute("INSERT INTO evidence(digest,kind,payload) VALUES(?,?,?) ON CONFLICT(digest) DO NOTHING",
                         (pin, kind, data))
        if self._blob(kind, pin) != data:
            raise ValueError("corrupt Bend evidence store")
        return pin

    def _kernel(self, approval, cp, manifest):
        data = self._blob("kernel", cp.record_sha256)
        if cp.status != BendOutcome.KERNEL_ACCEPTED or data is None:
            return None
        ev = BendEvidence.from_bytes(data)
        if (ev.outcome == BendOutcome.KERNEL_ACCEPTED and ev.diagnostics_sha256 == cp.diagnostics_sha256
                and ev.identity.snapshot_sha256 == cp.snapshot_sha256
                and ev.identity == self._identity(approval, manifest, cp)
                and _pins(self._repo, manifest) == (approval.native_sha256, approval.spec_sha256)):
            return data
        return None

    def kernel_evidence(self, approval) -> bytes | None:
        """Exact pinned verifier bytes for the active kernel inputs, not an application pass."""
        if self._active() != approval or not isinstance(approval, Approval):
            return None
        cp = self.checkpoint(approval)
        if not cp.record_sha256:
            return None
        try:
            return self._kernel(approval, cp, load_manifest(self._repo, approval.specs_dir, self._item))
        except (ValueError, OSError):
            return None

    def invalidate_application(self, approval) -> None:
        """Commit before *any* application attempt, including early config failures. Preserve kernel history."""
        self._require(approval)  # invalidate even when the working contract changed
        self._publish_kernel = None
        self._checking = False
        with self._db:
            self._db.execute("UPDATE checkpoint SET application=NULL WHERE epoch=? AND application IS NOT NULL",
                             (approval.epoch,))

    def _gate_pins_match(self, gate, approval, cp):
        return (gate["item"] == self._item and gate["epoch"] == approval.epoch and gate["revision"] == cp.revision
                and gate["approval_sha256"] == approval.native_sha256 and gate["spec_sha256"] == approval.spec_sha256
                and gate["kernel_sha256"] == cp.record_sha256 and gate["toolchain_sha256"] == cp.toolchain_sha256
                and gate["snapshot_sha256"] == cp.snapshot_sha256)

    def record_application(self, approval, *, revision, gate: dict) -> None:
        """Publish direct host successes once, after this lease's kernel pass at the tested HEAD.

        ``boundary`` lists all passed manifest node IDs. The trusted caller supplies
        the suite summary, fail-to-pass observation, static rule results, pinned
        Python image and built ELF digest. For a profiled backend it also supplies the observed service
        image references and the digest of the operator profile, never the profile itself.
        Never reconstruct these observations from a receipt.
        No test or executable is run by this method.
        """
        pending, self._publish_kernel = self._publish_kernel, None
        ready, diagnostics = pending if pending else (None, None)
        cp = self.checkpoint(approval)
        if not ready or ready != cp.record_sha256 or cp.application_sha256 is not None:
            raise ValueError("application publication requires a new kernel pass on this lease")
        if (type(gate) is not dict or type(gate.get("version")) is not int
                or type(gate.get("boundary")) is not list or type(gate.get("rules")) is not dict):
            raise ValueError("invalid application observations")
        try:
            data = json.dumps(gate, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            gate = json.loads(data, object_pairs_hook=_unique_pairs)  # validate the exact bytes being pinned
        except (TypeError, RecursionError) as exc:
            raise ValueError("expected JSON application evidence") from exc
        _validate_gate_schema(gate)
        if revision != gate["revision"] or not self._gate_pins_match(gate, approval, cp):
            raise ValueError("application result does not match approved kernel checkpoint")
        base = gate["base"]
        manifest = load_manifest(self._repo, approval.specs_dir, self._item)
        if not self._kernel(approval, cp, manifest):
            raise ValueError("missing or stale host kernel evidence")
        tree = _tree(self._repo, revision)
        if (gate["content_sha256"] != _content_sha256(tree, manifest.spec)
                or _read_git(self._repo, "merge-base", base, revision).strip() != base.encode()):
            raise ValueError("wrong tested Git content or base")
        _committed_inputs(self._repo, manifest, tree)
        _test_evidence(self._repo, manifest, tree, gate)
        if _head(self._repo) != revision:
            raise ValueError("tested candidate is no longer HEAD")
        # A crash can conservatively register an owner, never publish a v2 gate without discovery on resume.
        if gate["version"] == 2:
            _register_log_owner(self._repo, self._item, self._state_dir, revision)
        with self._db:
            if self._store("diagnostics", diagnostics) != cp.diagnostics_sha256:
                raise ValueError("application diagnostics differ from the accepted kernel result")
            pin = self._store("application", data)
            updated = self._db.execute("UPDATE checkpoint SET application=? WHERE epoch=? AND record=? "
                                       "AND application IS NULL", (pin, approval.epoch, ready))
            if updated.rowcount != 1:
                raise ValueError("application checkpoint changed before publication")

    def provenance(self, gate_sha256) -> tuple[dict, bytes] | None:
        """Historical lookup by checkpoint.application_sha256; no new run or freshness claim.

        The gate pin covers UTF-8 json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=True),
        without a trailing newline. Both byte digests come from the host database, not the receipt.
        """
        data = self._blob("application", gate_sha256)
        if data is not None:
            try:
                gate = json.loads(data, object_pairs_hook=_unique_pairs)
                _validate_gate_schema(gate)
            except (ValueError, RecursionError):
                return None
            kernel = self._blob("kernel", gate["kernel_sha256"])
            if kernel is not None:
                return gate, kernel
        return None

    def archived_inputs(self, gate_sha256):
        """Stored result, native verdict bytes, and approved spec location. Verify the raw checker log too."""
        pair = self.provenance(gate_sha256)
        if pair is None:
            return None
        gate, kernel = pair
        verdict = BendEvidence.from_bytes(kernel)
        log = self._blob("diagnostics", verdict.diagnostics_sha256)
        row = self._db.execute("SELECT specs_dir,native,spec FROM approval WHERE epoch=?",
                               (gate["epoch"],)).fetchone()
        if not row or row[1:] != (gate["approval_sha256"], gate["spec_sha256"]) or not log:
            return None
        events = json.loads(log, object_pairs_hook=_unique_pairs)
        if not isinstance(events, list) or not events or events[0] != {"commit": gate["revision"]}:
            return None
        return gate, kernel, row[0]

    def diagnostics(self, digest):
        data = self._blob("diagnostics", _digest(digest))
        if data is None:
            raise ValueError("no matching protected Bend diagnostics for this item")
        return data

    def _publication(self, gate_sha256, receipt_commit):
        return json.dumps(["bend-receipt/v1", self._item, _digest(gate_sha256), _commit(receipt_commit)],
                          separators=(",", ":")).encode()

    def remember_publication(self, approval, gate_sha256, receipt_commit):
        """Bind the host's receipt-only commit to the still-current checkpoint; never accept a Git file as a grant."""
        self._require(approval, current=True)
        if self.checkpoint(approval).application_sha256 != gate_sha256 or _head(self._repo) != receipt_commit:
            raise ValueError("publication no longer matches the current Bend gate and checkout")
        with self._db:
            self._store("receipt-publication", self._publication(gate_sha256, receipt_commit))

    def has_publication(self, gate_sha256, receipt_commit):
        data = self._publication(gate_sha256, receipt_commit)
        return self._blob("receipt-publication", hashlib.sha256(data).hexdigest()) == data

    def delivery_checkpoint(self):
        """Optional release extension, provisioned only after a host has selected an enrolled release destination."""
        if not self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery'").fetchone():
            return {}
        row = self._db.execute("SELECT payload FROM delivery WHERE slot=1").fetchone()
        return json.loads(row[0], object_pairs_hook=_unique_pairs) if row else {}

    def save_delivery(self, record, *, blobs=()):
        """Replace the host journal and persist any immutable CI payloads in the same transaction."""
        data = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS delivery(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
            for kind, pin, payload in blobs:
                if kind not in {"ci-gate", "release-file", "kernel", "diagnostics"} or self._store(kind, payload) != pin:
                    raise ValueError("Bend release payload does not match the host pin")
            self._db.execute("INSERT INTO delivery VALUES(1,?) ON CONFLICT(slot) DO UPDATE SET payload=excluded.payload",
                             (data,))

    def release_blob(self, kind, pin):
        data = self._blob(kind, _digest(pin))
        if data is None:
            raise ValueError("missing or corrupted Bend release evidence: " + kind)
        return data

    def application(self, approval) -> dict | None:
        """Freshness of committed inputs, not of arbitrary working files, external policy or a new run."""
        if self._active() != approval or not isinstance(approval, Approval):
            return None
        cp = self.checkpoint(approval)
        proof = self.provenance(cp.application_sha256)
        if proof is None:
            return None
        gate, evidence = proof
        if not self._gate_pins_match(gate, approval, cp) or self.kernel_evidence(approval) != evidence:
            return None
        try:
            head = _head(self._repo)
            if (head != cp.revision
                    and _read_git(self._repo, "merge-base", cp.revision, head).strip() != cp.revision.encode()):
                return None
            digest = _content_sha256(_tree(self._repo, head), f"{approval.specs_dir}/{self._item}")
            if gate["content_sha256"] == digest and _head(self._repo) == head:
                return gate
        except (ValueError, OSError):
            pass
        return None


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
                db.execute("UPDATE checkpoint SET record=NULL,application=NULL WHERE epoch=?", (a.epoch,))
            db.execute("UPDATE plan SET epoch=?,granted_review=? WHERE slot=1", (a.epoch, review[1]))
        return a
