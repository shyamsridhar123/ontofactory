"""Private cold-site journal. A checkpoint is a recovery input, never a release grant."""
from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from ...config import _outside_git, _release_path
from ...lifecycle import bend_state as state
from ...lifecycle.bend_deploy import _disjoint, _require_local_volume, _sync_dir
from ...lifecycle.checkout_lease import checkout_lease
from ...pdd.bend_app_snapshot import GitInputs
from ...pdd.bend_app_tests import _program
from ...pdd.bend_build import CPU_IMAGE, _elf, _MAX_BINARY
from ...pdd.bend_manifest import _unique_pairs
from . import frappe_bench_cell as bench
from .frappe_gate import _hash, _stage, copy_reporter, runtime_digest, runtime_files
from .frappe_recovery import _FILES, _LIMIT, _backup, _idle, _mounted, _probe, _verify_backup

_NAME = "frappe-checkpoint"
_FILE = _NAME + ".sqlite3"


def _wire(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


@contextmanager
def journal(directory, profile, revision, pins, binary_sha256, *, create):
    """The store itself is never mounted. A second process must acquire the same directory lease."""
    context = dict(schema=1, profile=profile.sha256, revision=revision, base=profile.base_commit,
                   native=state._digest(pins[0]), frozen=state._digest(pins[1]), images=bench.service_images(),
                   compiler=CPU_IMAGE, binary=state._digest(binary_sha256))
    with _database(directory, profile.checkout, context if create else None, profile.reporter) as store:
        if store.context != context:
            raise ValueError("cold-site binding changed: check profile, commits, tools and pins")
        yield store


@contextmanager
def _database(directory, checkout, initial=None, reporter=None):
    """Status and cancellation can reopen the catalog without authorizing any application execution."""
    root = state._directory(_release_path(str(directory)), private=True)
    _outside_git(root)
    _require_local_volume(root)
    if any(path is not None and not _disjoint(root, path) for path in
           (checkout, reporter, Path.home() / ".ontofactory", Path(tempfile.gettempdir()).resolve())):
        raise ValueError("use a dedicated checkpoint directory outside temporary files and operator state")
    create = initial is not None
    with checkout_lease(root):
        names = {p.name for p in root.iterdir()}
        if create and names:
            raise ValueError("use a new, empty directory for each cold-site journal")
        if not create and (_FILE not in names or names - {_FILE, _FILE + "-journal"}):
            raise ValueError("missing or unexpected cold-site journal files")
        path = state._database(checkout, _NAME, root, create=create)
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=FULL")
                if create:
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute("CREATE TABLE site(slot INTEGER PRIMARY KEY CHECK(slot=1), binding BLOB NOT NULL,"
                                   " owner TEXT, active TEXT, manifest BLOB)")
                        db.execute("CREATE TABLE blobs(pin TEXT PRIMARY KEY, data BLOB NOT NULL)")
                        db.execute("INSERT INTO site(slot,binding) VALUES(1,?)", (_wire(initial),))
                    _sync_dir(root)
                binding = db.execute("SELECT binding FROM site WHERE slot=1").fetchone()
                if not binding or type(binding[0]) is not bytes:
                    raise ValueError("missing cold-site binding")
                yield Journal(db, json.loads(binding[0], object_pairs_hook=_unique_pairs))
        except sqlite3.Error as exc:
            raise ValueError("unavailable or invalid cold-site journal") from exc


class Journal:
    def __init__(self, db, context):
        self.db, self.context = db, context

    def _read(self, pin, limit):
        row = self.db.execute("SELECT data FROM blobs WHERE pin=? AND length(data) <= ?",
                              (state._digest(pin), limit)).fetchone()
        if row is None or type(row[0]) is not bytes or _hash(row[0]) != pin:
            raise ValueError("missing or corrupted cold-site artifact")
        return row[0]

    def _put(self, data):
        pin = _hash(data)
        self.db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)", (pin, data))
        self._read(pin, len(data))
        return pin

    def begin(self, client):
        old = self.owner()
        if old is not None:
            # An interrupted host may have left a stack behind. Never adopt or delete it by name.
            if not re.fullmatch("[a-f0-9]{32}", old):
                raise ValueError("invalid interrupted site owner")
            for role in ("app", "db", "redis", "network"):
                query = ("network", "ls") if role == "network" else ("ps", "--all")
                result = client.call("check interrupted site", *query, "--quiet", "--filter",
                                     f"label={bench._OWNER}={old}.{role}")
                if result.stderr or result.stdout.strip():
                    raise ValueError(f"verify cleanup of interrupted site owner {old} before restoring")
        with self.db:
            self.db.execute("UPDATE site SET owner=? WHERE slot=1", (client.owner,))
        return old

    def owner(self):
        return self.db.execute("SELECT owner FROM site WHERE slot=1").fetchone()[0]

    def finish(self, owner):
        with self.db:
            self._clear(owner)

    def _clear(self, owner):
        if self.db.execute("UPDATE site SET owner=NULL WHERE slot=1 AND owner=?", (owner,)).rowcount != 1:
            raise ValueError("cold-site owner changed")

    def publish(self, owner, snapshot, files, binary, backup, *, pending=None):
        """Commit the package, executable, database, both archives and selector in one transaction."""
        _verify_backup(backup, snapshot["archives"])
        if _hash(binary) != self.context["binary"]:
            raise ValueError("changed cold-site executable")
        with self.db:
            self._put(binary)
            index = {name: self._put(data) for name, data in files.items()}
            for name in _FILES:
                if self._put((backup / name).read_bytes()) != snapshot["archives"][name]:
                    raise ValueError("changed cold-site archive")
            data = _wire(dict(binding=self.context, snapshot=snapshot, files=index))
            pin = _hash(data)
            if pending is None:
                self.db.execute("UPDATE site SET active=?,manifest=? WHERE slot=1", (pin, data))
            else:
                # One authorized upgrade per disposable sandbox. Never replace the verified
                # baseline until a fresh stack has restored and smoked the pending generation.
                self.db.execute("CREATE TABLE delivery(slot INTEGER PRIMARY KEY CHECK(slot=1),"
                                " rid TEXT NOT NULL, candidate TEXT NOT NULL, status TEXT NOT NULL)")
                self.db.execute("INSERT INTO delivery VALUES(1,?,?,'pending')", (state._digest(pending), self._put(data)))
            self._clear(owner)
        return pin

    def active(self):
        pin, data = self.db.execute("SELECT active,manifest FROM site WHERE slot=1").fetchone()
        if not pin or type(data) is not bytes or _hash(data) != pin:
            raise ValueError("no intact last-good cold-site checkpoint")
        return self._manifest(pin, data)

    def _manifest(self, pin, data):
        record = json.loads(data, object_pairs_hook=_unique_pairs)
        if record["binding"] != self.context:
            raise ValueError("cold-site checkpoint binding mismatch")
        return pin, record["snapshot"], record["files"]

    def delivery(self):
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery'").fetchone():
            return None
        row = self.db.execute("SELECT rid,candidate,status FROM delivery WHERE slot=1").fetchone()
        if not row or row[2] not in ("pending", "passed", "failed", "aborted"):
            raise ValueError("invalid cold-site activation record")
        return state._digest(row[0]), state._digest(row[1]), row[2]

    def generation(self, rid):
        record = self.delivery()
        if not record or record[0] != rid:
            raise ValueError("wrong cold-site release")
        pin = record[1]
        data = self._read(pin, 2 * 1024**2)
        pin, saved, files = self._manifest(pin, data)
        if saved.get("release") != rid:
            raise ValueError("cold-site generation belongs to another release")
        return pin, saved, files

    def decide(self, rid, outcome):
        if outcome not in ("passed", "failed", "aborted"):
            raise ValueError("invalid cold-site decision")
        with self.db:
            if self.db.execute("UPDATE delivery SET status=? WHERE rid=? AND status='pending'",
                               (outcome, rid)).rowcount != 1:
                raise ValueError("expected this pending cold-site release")
            if outcome == "passed":
                pin, saved, _ = self.generation(rid)
                if self.active()[0] != saved["baseline"]:
                    raise ValueError("baseline changed during cold-site activation")
                self.db.execute("UPDATE site SET active=?,manifest=? WHERE slot=1",
                                (pin, self._read(pin, 2 * 1024**2)))


class RestoreFailure(RuntimeError):
    """A host-defined step name safe to retain without private Bench output."""


@contextmanager
def _step(label):
    try:
        yield
    except Exception as exc:
        raise RestoreFailure(label) from exc


def restore(store, profile, *, pending=None, upgrade=None):
    """Boot a retained generation. Only a separately authenticated upgrade stages new CI bytes."""
    pin, saved, files = store.active() if pending is None else store.generation(pending)
    package = saved["package"]
    legacy = package["binary_sha256"] is None
    revision = profile.base_commit if legacy else store.context["revision"]
    runtime_pin = profile.base_runtime_sha256 if legacy else profile.head_runtime_sha256
    if (package != dict(revision=revision, runtime_sha256=runtime_pin,
                        binary_sha256=None if legacy else store.context["binary"])
            or saved["profile"] != profile.sha256 or saved["images"] != bench.service_images()
            or set(saved["archives"]) != set(_FILES) or not re.fullmatch(r"REC-[0-9a-f]{20}", saved["tag"])):
        raise ValueError("wrong cold-site generation")
    if upgrade is not None:
        if pending is not None or not legacy or saved.get("purpose") != "python-site-baseline/v1":
            raise ValueError("upgrade requires a prepared Python site")
        rid, ci_files, ci_binary = upgrade
        legacy, revision, runtime_pin = False, store.context["revision"], profile.head_runtime_sha256
        files = {name: _hash(data) for name, data in ci_files.items()}
    with tempfile.TemporaryDirectory(prefix="frappe-restore-") as tmp:
        work = Path(tmp).resolve()
        repo = profile.checkout
        if work.is_relative_to(repo) or work.is_relative_to(profile.reporter):
            raise ValueError("recovery staging overlaps inputs")
        git = GitInputs(repo, work, time.monotonic() + 4200)
        git.head(store.context["revision"])
        runtime = runtime_files(git, git.tree(revision), profile.app, profile.runtime_tests)
        if set(files) != runtime.keys() or runtime_digest(git, runtime) != runtime_pin:
            raise ValueError("cold-site files differ from reviewed package")
        tree, reporter, backup = work / "app", work / "reporter", work / "backup"
        # Validate names and modes from reviewed Git data, then stage the retained bytes, never checkout files.
        for name, meta in runtime.items():
            data = store._read(files[name], 4 * 1024**2) if upgrade is None else ci_files[name]
            if data != git.blob(runtime, name):
                raise ValueError("changed cold-site package file")
            git.cache[meta[2]] = data
        _stage(git, runtime, tree)
        copy_reporter(profile.reporter, reporter, profile.reporter_sha256)
        digest = store.context["binary"]
        program = store._read(digest, _MAX_BINARY) if upgrade is None else ci_binary
        _elf(program)
        binary = _program(work, "program", program)
        backup.mkdir()
        backup.chmod(0o755)
        for name in _FILES:
            target = backup / name
            target.write_bytes(store._read(saved["archives"][name], _LIMIT))
            target.chmod(0o644)
        _verify_backup(backup, saved["archives"])
        bench._protocol(profile.app, profile.executable_path, profile.pin_env, digest, None)
        bench._inputs(tree, binary, reporter, digest)
        with bench._client(tree, binary, reporter, (repo,)) as d:
            interrupted = store.begin(d)
            with _step("site restore and migration"):
                cid, cli = bench._start(d, tree, binary, reporter, profile.app, profile.executable_path,
                                        profile.pin_env, digest, restore=backup, python_baseline=legacy)
            with _step("mounted package verification"):
                _mounted(d, cid, profile.app, _hash(_wire(files)))
            with _step("Sales Order submission"):
                witnesses = _probe(d, cid, saved["tag"], profile.pin_env, "smoke")
            if witnesses != saved["witnesses"]:
                raise RestoreFailure("restored Sales Order or files did not match the checkpoint")
            if pending is not None:
                with _step("wrong-pin rejection"):
                    refused = _probe(d, cid, saved["tag"], profile.pin_env, "wrong-pin")
                if refused != witnesses:
                    raise RestoreFailure("wrong-pin submission changed the deployed site")
            if upgrade is not None:
                archives = _backup(d, cid, cli, work / "upgraded")
                if _probe(d, cid, saved["tag"], profile.pin_env, "read") != witnesses:
                    raise RuntimeError("site changed during migration backup")
            _idle(d, cid)
        git.head(store.context["revision"])
        if upgrade is not None:
            snapshot = dict(package=dict(revision=revision, runtime_sha256=runtime_pin, binary_sha256=digest),
                            archives=archives, witnesses=witnesses, tag=saved["tag"], profile=profile.sha256,
                            images=bench.service_images(), baseline=pin, release=rid)
            return store.publish(d.owner, snapshot, ci_files, program, work / "upgraded", pending=rid)
        store.finish(d.owner)
        return dict(scope="offline synthetic site restore only; not qualification or release",
                    checkpoint_sha256=pin, package=package, smoke=witnesses, recovered_interruption=interrupted is not None)
