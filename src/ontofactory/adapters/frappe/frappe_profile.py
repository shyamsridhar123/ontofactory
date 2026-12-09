"""Explicit operator policy for offline Frappe qualification, not an enrollment or release grant."""
from __future__ import annotations

import hashlib
import json
import keyword
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from ...config import _operator_owned, _outside_git, _release_path
from ...pdd.bend import _git
from ...pdd.bend_manifest import _SYMBOL, _parts, _unique_pairs, _validate_file_set, validate_items

_KEYS = set(("version checkout item app subject entrypoint entry io_sha256 reporter reporter_sha256 witness "
             "runtime_tests base_commit head_runtime_sha256 base_runtime_sha256").split())
_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_TEST_FILE = re.compile(r"(?:test_[A-Za-z0-9_]+|[A-Za-z_][A-Za-z0-9_]*_test)\.py")


@dataclass(frozen=True, slots=True)
class FrappeProfile:
    sha256: str
    checkout: Path
    item: str
    app: str
    subject: str
    entrypoint: str
    entry: str
    io_sha256: str
    reporter: Path
    reporter_sha256: str
    witness: str
    runtime_tests: str
    base_commit: str
    head_runtime_sha256: str
    base_runtime_sha256: str

    @property
    def executable_path(self) -> str:
        return f"/opt/{self.app}/discount"

    @property
    def pin_env(self) -> str:
        return self.app.upper() + "_BEND_SHA256"


def _selectors(data):
    validate_items([data["item"]])
    app = data["app"]
    _parts(app)
    if (not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", app) or keyword.iskeyword(app)
            or app in {"frappe", "erpnext", "bench", "xmlrunner"}):
        raise ValueError("expected a single non-framework Frappe app package")
    subject, entry = data["subject"], data["entry"]
    if not all(s.endswith(".bend") for s in (subject, entry)) or not _SYMBOL.fullmatch(data["entrypoint"]):
        raise ValueError("expected distinct Bend source paths and a literal entrypoint symbol")
    if not _TEST_FILE.fullmatch(_parts(data["runtime_tests"])[-1]):
        raise ValueError("runtime_tests must name one repository-relative adapter unittest file")
    parts = data["witness"].split("::")
    if len(parts) != 3:
        raise ValueError("expected one Frappe file::Class::test_method witness")
    file, cls, method = parts
    _validate_file_set((subject, entry, data["runtime_tests"], file))
    *folders, name = _parts(file)
    if (not folders or folders[0] != app or not _TEST_FILE.fullmatch(name)
            or not all(_IDENT.fullmatch(p) and not keyword.iskeyword(p) for p in (*folders, cls))
            or not re.fullmatch(r"test_[A-Za-z0-9_]+", method)):
        raise ValueError("expected one Frappe test method in the selected app")


def _require_bound_checkout(root: Path, bound: Path) -> None:
    from ...lifecycle.bend_state import _inspect

    if bound != root or not bound.samefile(root):
        raise ValueError("Frappe profile is bound to another checkout")
    marker = root / ".git"
    _inspect(marker, directory=stat.S_ISDIR(marker.lstat().st_mode))
    if Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))) != root:
        raise ValueError("Frappe profile must bind the root of the selected Git checkout")


def load_profile(path: Path, checkout: Path) -> FrappeProfile:
    """Read exactly one private UTF-8 JSON v1 file named by a trusted runner, never by the checkout.

    There is no discovery, default, or environment override. Bind the real checkout root, not a subdirectory.
    The operator must review the exact IO bytes for delegation to the specified subject and symbol. The
    reporter and base/head runtime pins are expected digests: the caller must verify its actual staged trees.
    Loading a profile executes no repository code, provisions nothing and grants no delivery authority.
    """
    from ...lifecycle.bend_state import _digest, _directory, _inspect, _windows_acl
    from ...lifecycle.integrity import _commit

    path = _release_path(str(path))
    root = _directory(checkout)
    parent = _directory(path.parent, private=True)
    if parent.is_relative_to(root):
        raise ValueError("Frappe profile cannot come from the selected checkout")
    _outside_git(parent)
    _operator_owned(parent, parent.stat())
    initial = _inspect(path, directory=False)
    if os.name == "nt":
        _windows_acl(path, private=True)
    _operator_owned(path, initial)
    with path.open("rb") as stream:
        if not os.path.samestat(initial, os.fstat(stream.fileno())):
            raise ValueError("Frappe profile changed during lookup")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Frappe profile exceeds 64 KiB")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if not isinstance(data, dict) or data.keys() != _KEYS:
        raise ValueError("unexpected or missing Frappe profile fields")
    version = data.pop("version")
    if type(version) is not int or version != 1 or not all(isinstance(v, str) for v in data.values()):
        raise ValueError("expected Frappe profile version 1 and literal string fields")
    _selectors(data)
    for key in ("io_sha256", "reporter_sha256", "head_runtime_sha256", "base_runtime_sha256"):
        _digest(data[key])
    _commit(data["base_commit"])

    _require_bound_checkout(root, _release_path(data["checkout"]))
    reporter = _directory(_release_path(data["reporter"]), private=True)
    _outside_git(reporter)
    _operator_owned(reporter, reporter.stat())
    if parent.is_relative_to(reporter) or root.is_relative_to(reporter) or reporter.is_relative_to(root):
        raise ValueError("reporter must be separate from the profile file and checkout")
    data.update(checkout=root, reporter=reporter)
    return FrappeProfile(sha256=hashlib.sha256(raw).hexdigest(), **data)
