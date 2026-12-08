"""Version 1 of the Bend work-item manifest, read as data, never executed.

Paths are repository relative. Local Bend imports must come from the files listed
here or the pinned Base library. The checker must independently verify the actual
import and declaration closure: parsing this manifest is *not* a proof.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .intent import bend_requirement_ids

_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", re.I)
_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*")
_RID = re.compile(r"R[1-9][0-9]*")
_TEST = re.compile(r"(?:(?:[A-Za-z_]\w*)::)?test[A-Za-z_0-9]*", re.ASCII)
_KEYS = set("version item subject entrypoint domain interface proof sources law_helpers proof_helpers "
            "glue laws boundary_tests".split())
OPERATOR_REGISTRY = Path.home() / ".ontofactory" / "bend-enrollment.json"


def _parts(value: str) -> list[str]:
    if not isinstance(value, str):
        raise ValueError("expected a repository-relative path")
    parts = value.split("/")
    if any(not _PART.fullmatch(p) or p.endswith(".") or _DEVICE.fullmatch(p.split(".")[0]) for p in parts):
        raise ValueError(f"invalid portable repository path: {value!r}")
    return parts


def validate_items(items: Iterable[str]) -> tuple[str, ...]:
    if isinstance(items, (str, bytes, dict)):
        raise ValueError("expected a list of Bend item IDs")
    result = tuple(items)
    if any(len(_parts(i)) != 1 for i in result) or len({i.lower() for i in result}) != len(result):
        raise ValueError("expected unique, single-component Bend item IDs")
    return result


def _checked_path(root: Path, rel: str, *, must_exist: bool = True, directory: bool = False) -> Path:
    """Only on a caller-owned snapshot. Never follow links, aliases or junctions."""
    cursor = root
    parts = _parts(rel)
    for i, part in enumerate(parts):
        matches = [p for p in cursor.iterdir() if p.name.casefold() == part.casefold()]
        if not matches:
            if must_exist:
                raise ValueError(f"missing {rel}")
            return cursor.joinpath(*parts[i:])
        if len(matches) != 1 or matches[0].name != part:
            raise ValueError(f"ambiguous casing: {rel}")
        cursor = matches[0]
        info = cursor.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"linked path in {rel}")
        if i < len(parts) - 1 or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"not a directory: {cursor.name} in {rel}")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"expected a regular, unlinked file: {rel}")
    return cursor


def _unique_pairs(pairs: list) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _validate_file_set(paths: Iterable[str]) -> None:
    paths = tuple(paths)
    names = {p.lower() for p in paths}
    if len(names) != len(paths):
        raise ValueError("overlapping or case-aliased manifest files")
    seen = {}
    for p in paths:
        parts = _parts(p)
        for n in range(1, len(parts) + 1):
            prefix = "/".join(parts[:n])
            if seen.setdefault(prefix.lower(), prefix) != prefix:
                raise ValueError(f"conflicting portable paths: {p}")
            if n < len(parts) and prefix.lower() in names:
                raise ValueError("overlapping manifest files")


def _strings(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(s, str) and s.strip() for s in value):
        raise ValueError(f"{key}: expected a list of nonblank strings")
    if len(set(value)) != len(value):
        raise ValueError(f"{key}: duplicate value")
    return tuple(value)


def _mapping(data: dict, key: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    value = data[key]
    if not isinstance(value, dict) or not all(_RID.fullmatch(rid) for rid in value):
        raise ValueError(f"{key}: expected a requirement map")
    mapped = tuple((rid, _strings(ids, key)) for rid, ids in sorted(value.items()))
    if any(not ids for _, ids in mapped):
        raise ValueError(f"{key}: empty requirement mapping")
    return mapped


@dataclass(frozen=True)
class BendManifest:
    item: str
    spec: str
    subject: str
    entrypoint: str
    domain: str
    interface: str
    proof: str
    laws: tuple[tuple[str, tuple[str, ...]], ...]
    boundary_tests: tuple[tuple[str, tuple[str, ...]], ...]
    approved_files: tuple[str, ...]
    candidate_files: tuple[str, ...]
    manifest_sha256: str
    intent_sha256: str

    @property
    def required_laws(self) -> tuple[str, ...]:
        return tuple(sorted({law for _, laws in self.laws for law in laws}))

    @property
    def boundary_files(self) -> tuple[str, ...]:
        return tuple(sorted({t.split("::")[0] for _, tests in self.boundary_tests for t in tests}))

    def _digest(self, root: Path, paths: Iterable[str]) -> str:
        pairs = {}
        for name in sorted(paths):
            pairs[name] = hashlib.sha256(_checked_path(root, name).read_bytes()).hexdigest()
        if pairs[f"{self.spec}/bend.json"] != self.manifest_sha256:
            raise ValueError("manifest changed since load")
        if pairs[f"{self.spec}/intent.md"] != self.intent_sha256:
            raise ValueError("intent changed since load")
        # JSON frames the paths and fixed-size hashes without ambiguity.
        return hashlib.sha256(json.dumps(pairs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def approval_digest(self, root: Path) -> str:
        """Native byte-exact inputs; use alongside the existing decision-card/spec freeze."""
        return self._digest(root, self.approved_files)

    def candidate_digest(self, root: Path) -> str:
        """All declared files must now exist. No proof, compiler, or release claim is implied."""
        return self._digest(root, (*self.approved_files, *self.candidate_files))


def load_manifest(root: Path, specs_dir: str, item: str) -> BendManifest:
    validate_items([item])
    spec, proof_dir = f"{specs_dir}/{item}", f"proofs/{item}"
    if _parts(specs_dir)[0].lower() in {"proofs", "factory-runs"}:
        raise ValueError("specs_dir overlaps a reserved root")
    name = f"{spec}/bend.json"
    raw = _checked_path(root, name).read_bytes()
    data = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(data, dict) or set(data) != _KEYS:
        diff = _KEYS.symmetric_difference(data) if isinstance(data, dict) else _KEYS
        raise ValueError(f"unexpected/missing manifest fields: {sorted(diff)}")
    if type(data["version"]) is not int or data["version"] != 1 or data["item"] != item:
        raise ValueError("wrong Bend manifest version or item")
    if not all(isinstance(data[k], str) and data[k].strip() for k in ("domain", "interface", "entrypoint")):
        raise ValueError("domain, interface and entrypoint are required")
    if not _SYMBOL.fullmatch(data["entrypoint"]):
        raise ValueError("invalid entrypoint")
    laws, tests = _mapping(data, "laws"), _mapping(data, "boundary_tests")
    symbols = [law for _, ids in laws for law in ids]
    if len(set(symbols)) != len(symbols):
        raise ValueError("duplicate law across requirements")
    if not symbols or any(not _SYMBOL.fullmatch(law) for law in symbols):
        raise ValueError("expected at least one named law")
    intent_path = f"{spec}/intent.md"
    intent_bytes = _checked_path(root, intent_path).read_bytes()
    text = intent_bytes.decode("utf-8-sig")
    if bend_requirement_ids(text) != {rid for rid, _ in (*laws, *tests)}:
        raise ValueError("law/test coverage does not match intent.md")

    subject, proof = data["subject"], data["proof"]
    groups = {k: _strings(data[k], k) for k in ("law_helpers", "proof_helpers", "sources", "glue")}
    if proof != f"{proof_dir}/PROOF.bend":
        raise ValueError("proof must be the current item's PROOF.bend")
    test_paths = set()
    for _, ids in tests:
        for test in ids:
            file, _, selector = test.partition("::")
            if not _TEST.fullmatch(selector):
                raise ValueError(f"invalid boundary test id: {test}")
            test_paths.add(file)
    approved = (name, intent_path, f"{spec}/LAWS.bend", *groups["law_helpers"])
    candidate = (subject, proof, *groups["proof_helpers"], *groups["sources"], *groups["glue"], *sorted(test_paths))
    for path in (subject, *groups["sources"], *groups["law_helpers"], *groups["proof_helpers"]):
        if not isinstance(path, str) or not path.endswith(".bend"):
            raise ValueError(f"expected a Bend source file: {path!r}")
    for path in (*groups["glue"], *test_paths):
        if not path.endswith(".py"):
            raise ValueError(f"expected a Python file: {path}")
    for key, prefix in (("law_helpers", spec), ("proof_helpers", proof_dir)):
        if any(not p.startswith(prefix + "/") for p in groups[key]):
            raise ValueError(f"{key} outside current item")
    for p in (subject, *groups["sources"], *groups["glue"], *test_paths):
        parts = _parts(p)
        if parts[0].lower() in {"proofs", "factory-runs"} or (p.lower() + "/").startswith(specs_dir.lower() + "/"):
            raise ValueError(f"source/test overlaps protected area: {p}")
    paths = (*approved, *candidate)
    _validate_file_set(paths)
    for p in paths:
        _checked_path(root, p, must_exist=p in approved)
    return BendManifest(item, spec, subject, data["entrypoint"], data["domain"], data["interface"],
                        proof, laws, tests, approved, candidate, hashlib.sha256(raw).hexdigest(),
                        hashlib.sha256(intent_bytes).hexdigest())


def discover(root: Path, specs_dir: str, enrolled: Iterable[str]) -> dict[str, BendManifest]:
    """Use enrollment from a trusted configuration/revision, not the set of manifests on disk."""
    items = validate_items(enrolled)
    directory = _checked_path(root, specs_dir, must_exist=False, directory=True)
    if directory.exists():
        for p in directory.iterdir():
            if p.is_symlink() or getattr(p.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"linked spec entry: {p.name}")
            if p.is_dir() and p.name not in items and any(x.name.lower() == "bend.json" for x in p.iterdir()):
                raise ValueError(f"{p.name}: Bend manifest without enrollment")
    return {i: load_manifest(root, specs_dir, i) for i in items}


def enrolled_items(root: Path, config) -> set[str]:
    """Protected enrollment survives candidate deletions. Candidate declarations can only add obligations."""
    root = root.resolve()
    for p in (OPERATOR_REGISTRY, *OPERATOR_REGISTRY.parents):
        try:
            info = p.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("linked Bend operator registry path")
        if p == OPERATOR_REGISTRY and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("Bend operator registry must be a regular, unlinked file")
    if OPERATOR_REGISTRY.resolve().is_relative_to(root):
        raise ValueError("Bend operator registry must be outside the candidate repository")
    try:
        raw = OPERATOR_REGISTRY.read_bytes()
    except FileNotFoundError:
        return set(config.bend_items)
    data = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(data, dict):
        raise ValueError("invalid Bend operator registry")
    known = set()
    matched = False
    for location, items in data.items():
        path = Path(location)
        if not path.is_absolute() or not isinstance(items, list):
            raise ValueError("Bend enrollment requires absolute checkout roots and item lists")
        ids = validate_items(items)
        if path.resolve() == root:
            if matched:
                raise ValueError("duplicate checkout in Bend operator registry")
            known.update(ids)
            matched = True
    return set(validate_items(sorted(known | set(config.bend_items))))


def has_manifest(spec_root: Path, item: str) -> bool:
    directory = spec_root / item
    if directory.is_symlink() or (directory.exists() and
            getattr(directory.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"linked item directory: {item}")
    return directory.is_dir() and any(f.name.casefold() == "bend.json" for f in directory.iterdir())


def proof_inventory(root: Path, config, *, discover=False) -> tuple[set[str], bool]:
    """Protected obligations survive deletions. A stray manifest can block host execution, never authorize Bend."""
    specs = root / config.specs_dir
    enrolled = enrolled_items(root, config)
    found = set(enrolled)
    bend_checkout = bool(enrolled)
    if (discover or not enrolled) and specs.is_dir():
        for path in specs.iterdir():
            if path.name in enrolled:
                continue
            try:
                marker = has_manifest(specs, path.name)
            except (ValueError, OSError):
                # Per-item dispatch reports an unreadable or linked entry without hiding other obligations.
                marker = True
            if marker:
                bend_checkout = True
                if not discover:
                    break
                found.add(path.name)
            elif discover and (path / "contracts.py").is_file():
                found.add(path.name)
    return found, bend_checkout


def requires_bend(root: Path, config, item: str) -> bool:
    validate_items([item])
    expected = enrolled_items(root, config)
    if item in expected:
        return True
    if item.casefold() in {i.casefold() for i in expected} or has_manifest(root / config.specs_dir, item):
        raise ValueError(f"{item}: Bend verification is required; missing or mismatched enrollment")
    return False


def refuse_python_fallback(root: Path, config, items: Iterable[str]) -> None:
    """Interim interlock for legacy-only consumers."""
    for item in validate_items(items):
        if requires_bend(root, config, item):
            raise ValueError(f"{item}: Bend verification is required; refusing the legacy Python-only path")


def frozen_bend_paths(root: Path, config, item: str) -> list[str]:
    """Require the selected manifest and check all freeze targets, including legacy smoke paths, on this snapshot."""
    from ..lifecycle.integrity import frozen_paths

    validate_items([item])
    enrolled = enrolled_items(root, config)
    directory = root / config.specs_dir / item
    if item not in enrolled:
        if item.casefold() in {i.casefold() for i in enrolled} or has_manifest(root / config.specs_dir, item):
            raise ValueError(f"{item}: missing or mismatched Bend enrollment")
        return frozen_paths(directory)
    manifest = load_manifest(root, config.specs_dir, item)
    for name in ("contracts.py", "build-plan.md"):
        _checked_path(root, f"{manifest.spec}/{name}", must_exist=False)
    paths = frozen_paths(directory, bend=manifest)
    _validate_file_set(paths)
    for path in paths:
        _checked_path(root, path, must_exist=False)
    return paths
