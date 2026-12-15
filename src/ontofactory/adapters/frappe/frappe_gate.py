"""Qualification of host-reviewed Frappe application inputs. No checkout commands are executed."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path, PurePosixPath

from ...lifecycle import integrity
from ...pdd import bend_app_tests as checks
from ...pdd.bend_app_snapshot import GitInputs
from ...pdd.bend_manifest import _checked_path, _validate_file_set


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def runtime_files(git, tree, app, runtime_tests):
    """The app distribution plus a frozen Python adapter test. Never stage arbitrary checkout files."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", app):
        raise ValueError("invalid Frappe package")
    selected, aliases = {}, {}
    for path, meta in tree.items():
        p = PurePosixPath(path)
        if not (path.startswith(app + "/") or path in ("pyproject.toml", runtime_tests)):
            if integrity.TEST_FILE.search(path) or p.name == "conftest.py":
                raise ValueError("unsupported additional Python test outside the Frappe app")
            continue
        if meta[0] not in (b"100644", b"100755") or meta[1] != b"blob":
            raise ValueError("Frappe runtime requires regular Git blobs")
        if (
            p.name == "conftest.py"
            or "__pycache__" in p.parts
            or p.suffix.lower() in {".key", ".pem", ".p12", ".pfx", ".kdbx", ".pyc"}
            or p.name.lower() in {"site_config.json", "common_site_config.json", "id_rsa", "id_ed25519"}
            or any(term in path.lower() for term in ("credential", "secret", "private_key"))
        ):
            raise ValueError("unsupported or potentially sensitive Frappe runtime input")
        # Two conventional empty source markers only. Unknown dot-files are never exposed to candidate code.
        if any(part.startswith(".") for part in p.parts):
            if (
                p.name not in (".frappe", ".gitkeep")
                or any(s.startswith(".") for s in p.parts[:-1])
                or git.blob(tree, path)
            ):
                raise ValueError("unsupported hidden Frappe runtime input")
            alias = str(p.with_name("__qualified_marker__" + p.name[1:]))
        else:
            alias = path
        if alias in aliases.values():
            raise ValueError("colliding Frappe runtime path")
        aliases[path] = alias
        selected[path] = meta
    _validate_file_set(tuple(aliases.values()))
    if app + "/__init__.py" not in selected or "pyproject.toml" not in selected or len(selected) > 2048:
        raise ValueError("incomplete or oversized Frappe distribution")
    return selected


def runtime_digest(git, tree):
    """Bind names, Git modes and exact file bytes; includes all package data, not just Python."""
    framed = {n: [meta[0].decode("ascii"), _hash(git.blob(tree, n))] for n, meta in tree.items()}
    return _hash(json.dumps(framed, sort_keys=True, separators=(",", ":")).encode())


def _stage(git, tree, dest):
    markers = {n for n in tree if PurePosixPath(n).name in (".frappe", ".gitkeep")}
    git.stage(tree, set(tree) - markers, dest)
    for path in markers:
        p = dest / path
        p.parent.mkdir(parents=True, exist_ok=True)
        if git.blob(tree, path):
            raise ValueError("nonempty Frappe marker")
        p.touch(exist_ok=False)
        if os.name != "nt":
            p.chmod(0o755 if tree[path][0] == b"100755" else 0o644)
            for parent in PurePosixPath(path).parents:
                (dest / parent).chmod(0o755)


def _test_ids(git, tree, path):
    data = git.blob(tree, path)
    ast.parse(data)  # integrity._tests alone treats unreadable Python as an empty inventory.
    return {path + "::" + n for n in integrity._tests(data)}


def _dotted(node):
    path, cls, method = node.split("::")
    parts = (*PurePosixPath(path.removesuffix(".py")).parts, cls, method)
    if not path.endswith(".py") or not all(p.isidentifier() for p in parts) or not method.startswith("test"):
        raise ValueError("invalid Frappe test selector")
    return ".".join(parts)


def inventory(git, tree, app, runtime_tests):
    bench, adapter = set(), set()
    for path in tree:
        if not integrity.TEST_FILE.search(path):
            continue
        nodes = _test_ids(git, tree, path)
        if path == runtime_tests:
            adapter.update(nodes)
        else:
            if not path.startswith(app + "/"):
                raise ValueError("unknown test scope")
            for node in nodes:
                ident = _dotted(node)
                if ident in bench:
                    raise ValueError("duplicate Frappe test")
                bench.add(ident)
    return bench, adapter


def required(manifest, profile, bench, adapter):
    goals = {g for _, ns in manifest.boundary_tests for g in ns}
    if (
        profile.witness not in goals
        or not adapter
        or not bench
        or not adapter <= goals
        or any(_dotted(g) not in bench for g in goals - adapter)
    ):
        raise ValueError("missing frozen Frappe or runtime adapter boundary")
    return tuple(sorted(goals))


def copy_reporter(source, dest, expected):
    """Copy only the pinned reporter sources into a fresh mount, never operator directories."""
    files = sorted(path.relative_to(source).as_posix() for path in source.rglob("*") if not path.is_dir())
    if not files or len(files) > 80 or "xmlrunner/__init__.py" not in files:
        raise ValueError("incomplete or oversized Frappe test reporter")
    _validate_file_set(files)
    hashes, total = {}, 0
    for n in files:
        if not n.startswith("xmlrunner/") or not n.endswith(".py"):
            raise ValueError("unexpected Frappe test reporter input")
        path = _checked_path(source, n)
        with path.open("rb") as f:
            if not os.path.samestat(path.lstat(), os.fstat(f.fileno())):
                raise ValueError("Frappe reporter input changed")
            data = f.read(1024 * 1024 + 1)
        total += len(data)
        if len(data) > 1024 * 1024 or total > 4 * 1024 * 1024:
            raise ValueError("oversized Frappe reporter sources")
        hashes[n] = _hash(data)
        target = dest / n
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as f:
            f.write(data)
        if os.name != "nt":
            target.chmod(0o644)
    if os.name != "nt":
        dest.chmod(0o755)
        for d in dest.rglob("*"):
            if d.is_dir():
                d.chmod(0o755)
    if _hash(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()) != expected:
        raise ValueError("Frappe reporter digest mismatch")


def _exercise_sites(base_app, app, elf, witness, expected, options):
    from .frappe_bench_cell import run_site
    from .frappe_observations import passing_suite, failing_witness

    module, class_name, method = witness.rsplit(".", 2)
    selection = (module, class_name, method)
    red_rc, red_xml = run_site(base_app, elf, selection=selection, **options)
    failing_witness(red_xml, red_rc, witness)
    green_rc, green_xml = run_site(app, elf, selection=selection, **options)
    passing_suite(green_xml, green_rc, {witness})
    head_rc, head_xml = run_site(app, elf, selection=None, **options)
    passing_suite(head_xml, head_rc, expected)


def run_frappe_tests(
    repo, manifest, *, revision, base, artifact, python_image, profile, original_checkout=None
):
    if (
        base != profile.base_commit
        or revision == base
        or not re.fullmatch("[a-f0-9]{40}", revision)
        or python_image != checks.PYTHON_IMAGE
        or manifest.item != profile.item
    ):
        raise ValueError("Frappe verification requires the authorized base and pinned runtime")
    tmp = Path(tempfile.gettempdir()).resolve(strict=True)
    if tmp.is_relative_to(Path(repo).resolve()) or tmp.is_relative_to(profile.reporter):
        raise ValueError("private Frappe staging overlaps inputs")
    with tempfile.TemporaryDirectory(prefix="factory-frappe-", dir=tmp) as raw:
        private = Path(raw)
        git = GitInputs(repo, private, time.monotonic() + 4200)
        git.head(revision)
        if git.git("merge-base", base, revision).decode().strip() != base:
            raise ValueError("Frappe base must be an ancestor of head")
        head, old = git.tree(revision), git.tree(base)
        roles = checks._declared(git, head, manifest, artifact, revision, private)
        if not all(p.startswith(profile.app + "/") for p in roles["glue"]):
            raise ValueError("Frappe glue must live in the tested app")
        candidate = runtime_files(git, head, profile.app, profile.runtime_tests)
        previous = runtime_files(git, old, profile.app, profile.runtime_tests)
        if (
            runtime_digest(git, candidate) != profile.head_runtime_sha256
            or runtime_digest(git, previous) != profile.base_runtime_sha256
        ):
            raise ValueError("Frappe Git inputs differ from the operator-reviewed runtime digests")
        expected, adapters = inventory(git, candidate, profile.app, profile.runtime_tests)
        before, previous_adapters = inventory(git, previous, profile.app, profile.runtime_tests)
        if not before <= expected or not previous_adapters <= adapters:
            raise ValueError("Frappe test removed from head")
        goals = required(manifest, profile, expected, adapters)
        test_file = profile.witness.split("::")[0]
        if (
            not test_file.startswith(profile.app + "/")
            or test_file not in candidate
            or integrity._tests(git.blob(candidate, test_file)).get(profile.witness.split("::", 1)[1])
            == integrity._tests(git.blob(previous, test_file) if test_file in previous else None).get(
                profile.witness.split("::", 1)[1]
            )
            or any(
                set(integrity._tests(git.blob(old, n))) - set(integrity._tests(git.blob(head, n)))
                for n in previous
                if integrity.TEST_FILE.search(n) and n in candidate
            )
        ):
            raise ValueError("missing changed Frappe test or test integrity failure")
        # Only the single frozen test module may be projected onto the pristine base product.
        if test_file in roles["glue"] or not integrity.TEST_FILE.search(test_file):
            raise ValueError("cannot overlay a production module on the Frappe base")
        changes = {**previous, test_file: candidate[test_file]}
        if not before <= inventory(git, changes, profile.app, profile.runtime_tests)[0]:
            raise ValueError("Frappe witness overlay drops base tests")
        report_lib = private / "reporter"
        copy_reporter(profile.reporter, report_lib, profile.reporter_sha256)
        app, base_app = private / "head", private / "base"
        _stage(git, candidate, app)
        _stage(git, changes, base_app)
        elf = checks._program(private, "program", artifact.binary)
        options = dict(
            app=profile.app,
            executable_sha256=artifact.binding.binary_sha256,
            reporter=report_lib,
            executable_path=profile.executable_path,
            pin_env=profile.pin_env,
        )
        # Separate clean sites, fixed host commands; the same binary is present for the red and green runs.
        options["checkout_roots"] = tuple(
            {Path(repo).resolve(), Path(original_checkout or profile.checkout).resolve()}
        )
        _exercise_sites(base_app, app, elf, _dotted(profile.witness), expected, options)
        result = checks._run_pytest(
            repo,
            app,
            elf,
            python_image,
            tuple(sorted(adapters)),
            time.monotonic() + 180,
            executable_path=profile.executable_path,
            pin_env=profile.pin_env,
        )
        checks._passing(result, adapters, exact=True)
        git.head(revision)
        return checks.AppResults(goals, f"{len(expected) + len(adapters)} passed", profile.witness)
