"""Application evidence for a host-issued Bend artifact, not a second proof or an approval."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
import tomllib
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..lifecycle import integrity
from . import bend_build, bend_cell as cell
from .bend_app_snapshot import GitInputs
from .bend_build import CPU_IMAGE, BendArtifact
from .bend_manifest import BendManifest, _unique_pairs, _validate_file_set, load_manifest


PYTHON_IMAGE = "sha256:b04758b8a2b35a5b293844628385120c34f0c936858880e439e785c9c950ea22"
_SHA = r"[0-9a-f]{64}"


@dataclass(frozen=True, slots=True)
class AppResults:
    boundary: tuple[str, ...]
    suite: str
    fail_to_pass: str


# Runs only in the pinned Python image. Use pytest events and actual exception types,
# not terminal text (which includes arbitrary test output). Collect all three test phases.
_DRIVER = r"""
import contextlib, json, os, sys
import pytest
import _hypothesis_pytestplugin

events = dict(nodes=[], deselected=[], collection=[], phases=[], faults=[])

class Observer:
    def pytest_collection_finish(self, session):
        events["nodes"] = [i.nodeid for i in session.items]

    def pytest_deselected(self, items):
        events["deselected"].extend(i.nodeid for i in items)

    def pytest_collectreport(self, report):
        if not report.passed:
            events["collection"].append([report.nodeid, report.outcome])

    def pytest_runtest_logreport(self, report):
        events["phases"].append([report.nodeid, report.when,
            "xfail" if hasattr(report, "wasxfail") else report.outcome])

    def pytest_exception_interact(self, node, call, report):
        exc = call.excinfo.value
        if call.when == "collect" and isinstance(exc.__cause__, ImportError):
            exc = exc.__cause__
        trace = exc.__traceback__
        file = app_caller = ""
        while trace:
            file = trace.tb_frame.f_code.co_filename
            if file.startswith("/app/"):
                app_caller = file[len("/app/"):]
            trace = trace.tb_next
        kind, detail = "other", ""
        if isinstance(exc, FileNotFoundError) and str(exc.filename) == "/policy":
            # pathlib or subprocess may own the innermost frame. The host checks the
            # deepest application caller against declared glue AND independently established absence.
            kind, detail = "missing-program", app_caller
        elif file.startswith("/app/") and not file.endswith("/conftest.py"):
            if isinstance(exc, AssertionError):
                kind = "assertion"
            elif isinstance(exc, ModuleNotFoundError):
                kind, detail = "missing-module", exc.name
            elif isinstance(exc, ImportError) and str(exc).startswith("cannot import name ") and (
                    exc.path or "").startswith("/app/"):
                kind, detail = "missing-symbol", exc.name
        events["faults"].append([report.nodeid, call.when, kind, detail or ""])

with open("/goals.json") as f:
    goals = json.load(f)
if os.environ["DISCOUNT_POLICY_SHA256"] == "0" * 64 and os.path.lexists("/policy"):
    sys.exit("absent-product control already contains a program")
sys.path[:0] = ["/app", "/app/src"]
# Empty goals mean actual repository discovery, including its committed pytest configuration.
# Targeted boundary and differential runs use the same fixed settings, independent of both trees.
config = ["-c", "/dev/null"] if goals else []
if goals and all("::" in g for g in goals):
    config.append("--noconftest")  # Frozen checks are independent of candidate collection hooks.
with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
    rc = pytest.main([*config, "--rootdir=/app", "--assert=plain", "-p", "no:cacheprovider", "--", *goals],
                     plugins=[Observer(), _hypothesis_pytestplugin])
print(json.dumps(events, separators=(",", ":")), flush=True)
sys.exit(rc)
"""


def _mount(path, target):
    record = io.StringIO(newline="")
    csv.writer(record).writerow(("type=bind", f"source={path}", f"target={target}", "readonly",
                                "bind-recursive=disabled"))
    return record.getvalue().removesuffix("\r\n")


def _run_pytest(repo, work, binary, image, goals, deadline, *, executable_path="/policy", pin_env="DISCOUNT_POLICY_SHA256"):
    if executable_path != "/policy" or pin_env != "DISCOUNT_POLICY_SHA256":
        match = re.fullmatch(r"/opt/([a-z][a-z0-9_]{0,127})/discount", executable_path)
        if not match or pin_env != match[1].upper() + "_BEND_SHA256" or binary is None:
            raise ValueError("unsupported adapter protocol")
    private = work.parent
    dirs = (Path(s).resolve() for s in os.get_exec_path() if Path(s).is_absolute())
    folders = [p for p in dirs if cell._outside_inputs(p, repo) and not p.is_relative_to(private)]
    docker = cell._docker_cli(repo, folders)
    if not docker:
        raise RuntimeError("trusted Docker required for application tests")
    env = cell.host_env()
    env.update((k, os.environ[k]) for k in cell._CLIENT_SETTINGS if k in os.environ)
    env["PATH"] = os.pathsep.join(map(str, folders))
    if executable_path != "/policy":
        env.update(DOCKER_CONFIG=str(private), DOCKER_HOST="npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
        for key in ("DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
            env.pop(key, None)
    until = min(deadline, time.monotonic() + 180)
    if time.monotonic() >= until:
        raise RuntimeError("application test timeout")
    meta = cell._capture([str(docker), "image", "inspect", "--format",
                          '{{.Id}} {{.Os}}/{{.Architecture}}{{if index .Config "Volumes"}} volumes{{end}}', image],
                         private, env, until, 512)
    if meta.error or meta.returncode or meta.stderr or meta.stdout.splitlines() != [(image + " linux/amd64").encode()]:
        raise RuntimeError("unavailable or wrong local Python image/platform")
    owner = uuid.uuid4().hex
    cidfile, request = private / (owner + ".cid"), private / (owner + ".json")
    label = "ontofactory.app.owner=" + owner
    request.write_text(json.dumps(goals), encoding="utf-8")
    request.chmod(0o644)
    mounts = ["--mount", _mount(work, "/app"), "--mount", _mount(request, "/goals.json")]
    digest = "0" * 64  # Absent base: valid bridge arguments, genuinely no executable at /policy.
    if binary is not None:
        mounts += ["--mount", _mount(binary, executable_path)]
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    proxies = [v for k in cell._PROXIES for key in (k, k.lower()) for v in ("--env", key + "=")]
    cmd = [str(docker), "run", "--rm", "--label", label, "--cidfile", str(cidfile),
           "--platform=linux/amd64", "--pull=never", "--network=none", "--read-only",
           "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
           "--pids-limit=100", "--memory=512m", "--memory-swap=512m", "--cpus=1",
           "--log-driver=none", "--no-healthcheck", "--workdir=/app",
           "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", *proxies, *mounts,
           "--entrypoint=/usr/bin/env", image, "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/tmp",
           "HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
           "DISCOUNT_POLICY_BIN=" + executable_path, "DISCOUNT_POLICY_SHA256=" + digest,
           *([pin_env + "=" + digest] if pin_env != "DISCOUNT_POLICY_SHA256" else []), "python", "-I", "-B", "-c", _DRIVER]
    try:
        result = cell._capture(cmd, private, env, until, 1024 * 1024)
        if result.error or not cell._owned_id(cidfile) or result.returncode not in (0, 1, 2):
            raise RuntimeError(f"application cell failed: {result.error or result.returncode}; {result.stderr[:256]!r}")
        return result
    except BaseException:
        cell._remove_owned(docker, private, env, label, cell._owned_id(cidfile))
        raise


def _safe_scope(path, specs):
    parts = path.casefold().split("/")
    return not (any(p.startswith(".") or p in {"__pycache__", "node_modules", "factory-runs", "proofs", "specs"}
                    for p in parts) or path.casefold().startswith(specs.casefold() + "/"))


def _runtime(tree, specs):
    if {".pytest.ini", ".pytest.toml"} & tree.keys():
        raise ValueError("hidden pytest configuration is not supported by the application snapshot")
    files = {}
    for path, meta in tree.items():
        if not _safe_scope(path, specs):
            continue
        if meta[0] not in (b"100644", b"100755"):
            # A link/submodule can hide a package or a whole suite, even without a .py suffix.
            raise ValueError(f"not a regular Git blob: {path}")
        # Stage application code AND regular product data, including data needed only by the
        # old implementation. Do not silently drop an unknown input and manufacture a red base.
        rel = PurePosixPath(path.casefold())
        if (rel.suffix in {".pem", ".key", ".pfx", ".p12", ".kdbx"} or rel.name in {"id_rsa", "id_ed25519"}
                or any(s in path.casefold() for s in ("credential", "secret", "private_key"))):
            raise ValueError(f"refusing potentially credential-bearing application input: {path}")
        files[path] = meta
    return files


def _declared(git, tree, m, artifact, revision, private):
    files = (*m.approved_files, *m.candidate_files)
    specs = m.spec.rsplit("/", 1)[0]
    frozen = m.spec + "/checks.json"
    names = (*files, frozen) if m.boundary_files or frozen in tree else files
    work = private / "identity"
    git.stage(tree, names, work)
    if load_manifest(work, specs, m.item) != m:
        raise ValueError("application manifest differs from selected commit")
    if frozen in names:
        expected = {p: integrity.check_digest((work / p).read_bytes()) for p in m.boundary_files}
        freeze = json.loads((work / frozen).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_pairs)
        if freeze != {"checks": expected} or integrity.check_digest(b"") in expected.values():
            raise ValueError("missing, changed or unexpected frozen application checks")
    roles = json.loads((work / m.spec / "bend.json").read_bytes())
    binding = artifact.binding
    if (binding.compiler_image != CPU_IMAGE or binding.revision != revision or binding.entry not in roles["sources"]
            or not isinstance(binding.evidence_sha256, str) or not re.fullmatch(_SHA, binding.evidence_sha256)
            or binding.snapshot_sha256 != m.candidate_digest(work)
            or type(artifact.binary) is not bytes or len(artifact.binary) > bend_build._MAX_BINARY
            or hashlib.sha256(artifact.binary).hexdigest() != binding.binary_sha256):
        raise ValueError("stale or invalid host artifact binding")
    bend_build._elf(artifact.binary)
    return roles


def _program(private, name, data):
    path = private / name
    path.write_bytes(data)
    path.chmod(0o755)
    return path


def _base_program(git, tree, m, old_roles, entry, private, deadline):
    sources = {p for p in tree if p.endswith(".bend") and _safe_scope(p, m.spec.rsplit("/", 1)[0])}
    if not sources:
        return None
    if old_roles is not None:
        # A previous version may use different helpers or a renamed IO entry.
        declared = old_roles["sources"]
        if not isinstance(declared, list) or not all(isinstance(s, str) for s in declared):
            raise ValueError("invalid base Bend source declarations")
        production = [old_roles["subject"], *declared]
        _validate_file_set(production)
        if not set(production) <= sources:
            raise ValueError("incomplete or ambiguous base Bend component")
        if entry not in declared:
            choices = [p for p in declared if PurePosixPath(p).name == "main.bend"] or declared
            if len(choices) != 1:
                raise ValueError("cannot identify base Bend IO entry")
            entry = choices[0]
        sources = production
    if entry not in sources:
        raise ValueError("cannot identify base Bend IO entry")
    # No proof claim for the base. Give the same pinned compiler only real *base* production blobs.
    work = private / "base-sources"
    git.stage(tree, sources, work)
    remaining = min(120, deadline - time.monotonic())
    if remaining <= 0:
        raise RuntimeError("base compile timeout")
    data = bend_build._compile(git.repo, work, CPU_IMAGE, entry, remaining)
    return _program(private, "base-program", data)


def _observed(result):
    if result.error or result.stderr or result.returncode not in (0, 1, 2):
        raise RuntimeError(f"application tests unavailable: {result.error or result.returncode}; {result.stderr[:256]!r}")
    try:
        data = json.loads(result.stdout, object_pairs_hook=_unique_pairs)
        if set(data) != {"nodes", "phases", "deselected", "collection", "faults"} or not all(
                isinstance(v, list) for v in data.values()):
            raise ValueError
        nodes = data["nodes"]
        if len(set(nodes)) != len(nodes) or data["deselected"] or not all(isinstance(n, str) and "::" in n for n in nodes):
            raise ValueError
        for field, size in (("phases", 3), ("collection", 2), ("faults", 4)):
            if any(not isinstance(row, list) or len(row) != size or not all(isinstance(v, str) for v in row)
                   for row in data[field]):
                raise ValueError
    except (TypeError, KeyError, ValueError) as exc:
        raise RuntimeError("incomplete or ambiguous application test report") from exc
    return data


def _phases(data, *, allow_failure=False):
    phases = defaultdict(dict)
    for n, when, status in data["phases"]:
        valid = ("passed", "failed") if allow_failure and when == "call" else ("passed",)
        if status not in valid or when in phases[n]:
            raise RuntimeError(f"nonpassing or duplicate application test: {n} ({when}: {status})")
        phases[n][when] = status
    if (not phases or set(data["nodes"]) != phases.keys()
            or any(set(p) != {"setup", "call", "teardown"} for p in phases.values())):
        raise RuntimeError("missing application test execution")
    return phases


def _passing(result, expected, *, exact=False):
    data = _observed(result)
    if result.returncode or data["faults"] or data["collection"]:
        raise RuntimeError(f"application test failed: {(data['faults'] or data['collection'])[:2]!r}")
    passed = _phases(data)
    names = {node.partition("[")[0] for node in passed}
    if not set(expected) <= names or (exact and set(expected) != names):
        raise RuntimeError("missing or unexpected required application tests")
    return set(passed)


def _witness(result, file, eligible, passed, modules, new_modules, absent, glue):
    data = _observed(result)

    def product(kind, detail):
        return (kind == "missing-module" and detail in new_modules
                or kind == "missing-symbol" and detail in modules)

    if data["collection"]:
        if (result.returncode == 2 and data["collection"] == [[file, "failed"]] and not data["nodes"]
                and not data["phases"] and len(data["faults"]) == 1):
            node, when, kind, detail = data["faults"][0]
            if node == file and when == "collect" and product(kind, detail):
                return eligible[0]
        raise RuntimeError(f"base application collection failed: {data['collection'][:1]!r}")

    phases = _phases(data, allow_failure=True)
    if set(phases) != {n for n in passed if n.partition("::")[0] == file}:
        raise RuntimeError("base and head did not run the same application test cases")
    failed = {n for n, p in phases.items() if p["call"] == "failed"}
    if result.returncode != int(bool(failed)) or Counter(f[0] for f in data["faults"]) != Counter(failed):
        raise RuntimeError("inconsistent base application failure report")
    witnesses = set()
    for n, when, kind, detail in data["faults"]:
        if when != "call" or not (kind == "assertion" or product(kind, detail)
                                  or (absent and kind == "missing-program" and detail in glue)):
            raise RuntimeError(f"base application infrastructure or unclassified failure: {n} ({kind})")
        witnesses.add(n.partition("[")[0])
    return next((goal for goal in eligible if goal in witnesses), None)


def _modules(paths):
    modules = set()
    for p in paths:
        if p.endswith(".py") and not integrity.test_side(p):
            name = p.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").split("/")
            modules.update(".".join(name[:i]) for i in range(1, len(name) + 1))
    return modules


def run_application_tests(repo: Path, manifest: BendManifest, *, revision: str, base: str,
                          artifact: BendArtifact, python_image: str) -> AppResults:
    """Run frozen checks and the repository's pytest suite, then find a changed test red at base.

    The caller owns approval, the independent base pin, and provenance of the in-memory U3 artifact
    and Python image. No candidate commands, host plugins, working-tree files or credentials are inputs.
    Enroll only repositories and images whose product/test inputs contain no secrets. Dot paths,
    spec/proof trees and factory records are never application mounts. A result describes observed
    pytest behavior, not the correctness or honesty of arbitrary Python.
    """
    if (not all(isinstance(r, str) and re.fullmatch(r"[a-f0-9]{40}", r) for r in (revision, base))
            or revision == base or not isinstance(python_image, str) or not re.fullmatch("sha256:" + _SHA, python_image)
            or type(artifact) is not BendArtifact or type(artifact.binding) is not bend_build.BendBinding):
        raise ValueError("distinct full commits, an immutable Python image and a host Bend artifact required")
    repo = Path(repo).resolve(strict=True)
    tmp = Path(tempfile.gettempdir()).resolve(strict=True)
    if tmp.is_relative_to(repo) or any(c in str(tmp) for c in "\r\n"):
        raise ValueError("private staging must be outside the checkout")
    deadline = time.monotonic() + 600
    with tempfile.TemporaryDirectory(prefix="ontofactory-application-", dir=tmp) as name:
        private = Path(name)
        git = GitInputs(repo, private, deadline)
        git.head(revision)
        if git.git("cat-file", "-t", base) != b"commit\n" or git.git("merge-base", base, revision).decode().strip() != base:
            raise ValueError("application base must be an ancestor commit")
        head, old = git.tree(revision), git.tree(base)
        config = ".ontofactory/config.toml"
        if config in head:
            tests = tomllib.loads(git.blob(head, config).decode("utf-8-sig")).get("tests", {})
            if any(tests.get(k) for k in ("command", "reset_command", "trusted_command")):
                raise ValueError("custom test commands are not supported by the isolated application gate")
        m = manifest
        roles = _declared(git, head, m, artifact, revision, private)
        goals = tuple(sorted(goal for _, group in m.boundary_tests for goal in group))
        if len(set(goals)) != len(goals):
            raise ValueError("duplicate expected boundary test")
        specs = m.spec.rsplit("/", 1)[0]
        runtime, previous = _runtime(head, specs), _runtime(old, specs)
        if not set((*roles["glue"], *m.boundary_files)) <= runtime.keys() or any(
                integrity.test_side(p) or p in m.boundary_files for p in roles["glue"]):
            raise ValueError("unsupported application source or overlapping production/test roles")
        app = private / "app"
        git.stage(head, runtime, app)
        binary = _program(private, "head-program", artifact.binary)

        def run(work, program, selectors):
            return _run_pytest(repo, work, program, python_image, tuple(selectors), deadline)

        frozen = _passing(run(app, binary, goals), goals, exact=True) if goals else set()
        passed = _passing(run(app, binary, ()), ())
        discovered = {n.partition("::")[0] for n in passed}
        if not discovered <= runtime.keys():
            raise RuntimeError("suite reported tests outside the committed application")
        # A nonstandard smoke file may legitimately belong only to the separate boundary run.
        if not {n for n in frozen if n.partition("::")[0] in discovered} <= passed:
            raise RuntimeError("suite omitted frozen parameter cases")
        suites = discovered | set(m.boundary_files) | {p for p in runtime.keys() | previous.keys()
                                                      if integrity.TEST_FILE.search(p)}
        expected, changed = set(), {}
        for p in sorted(suites):
            if p not in runtime:
                raise ValueError(f"repository test removed: {p}")
            before = git.blob(old, p) if p in old else None
            after = git.blob(head, p)
            older, newer = integrity._tests(before), integrity._tests(after)
            if older.keys() - newer.keys():
                raise ValueError(f"repository test removed from {p}")
            if integrity.TEST_FILE.search(p) or p in discovered:
                expected.update(f"{p}::{n}" for n in newer)
            eligible = [f"{p}::{n}" for n, ast in newer.items() if older.get(n) != ast]
            if eligible:
                changed[p] = eligible
        if not expected <= {n.partition("[")[0] for n in passed}:
            raise RuntimeError("missing expected repository tests")
        if not changed:
            raise ValueError("no new or changed application test for fail-to-pass")
        base_app = private / "base-app"
        overlay = {p: v for p, v in runtime.items() if previous.get(p) != v
                   and (p in discovered or p in m.boundary_files or integrity.test_side(p))}
        old_spec = m.spec + "/bend.json"
        old_roles = json.loads(git.blob(old, old_spec), object_pairs_hook=_unique_pairs) if old_spec in old else None
        production = {m.subject, *roles["sources"], *roles["glue"]}
        if old_roles is not None:
            production.update((old_roles["subject"], *old_roles["sources"], *old_roles["glue"]))
        if overlay.keys() & production:
            raise ValueError("test overlay would replace production inputs")
        for path in overlay.keys() & previous.keys():
            if not integrity.test_side(path):
                raise ValueError(f"cannot overlay a base production path with a nonstandard head test: {path}")
        merged = {**previous, **overlay}
        git.stage(merged, merged, base_app)
        base_binary = _base_program(git, old, m, old_roles, artifact.binding.entry, private, deadline)
        modules = _modules(roles["glue"])
        for file in sorted(changed, key=lambda p: (p not in m.boundary_files, p)):
            eligible = changed[file]
            # Compare like with like. A suite-order effect is not a product improvement.
            alone = _passing(run(app, binary, [file]), eligible)
            together = {n for n in passed | frozen if n.partition("::")[0] == file}
            if not together <= alone or (file in discovered and together != alone):
                raise RuntimeError("inconsistent head application test cases")
            witness = _witness(run(base_app, base_binary, [file]), file, eligible, alone, modules,
                               modules - _modules(previous), base_binary is None, roles["glue"])
            if witness:
                git.head(revision)
                return AppResults(goals, f"{len(passed)} passed", witness)
        raise RuntimeError("no changed application test failed on the base and passed at head")
