"""Measure the preregistered Python fixtures with the actual incumbent verifier. No image acquisition."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))  # Host transport comes from the tool checkout, never the subject.
try:
    from ontofactory.pdd import bend_cell as cell
    from ontofactory.pdd.bend_app_tests import PYTHON_IMAGE, _mount
    from ontofactory.pdd.bend_manifest import _unique_pairs
finally:
    sys.path.pop(0)


_BASE = "e976158a0f99f4d5e6588ca51b8dfc6a7c3c5d0b"
_FACTORY_FILES = ("src/ontofactory/__init__.py", *("src/ontofactory/pdd/" + n + ".py" for n in
                  ("__init__", "spec", "verify", "intent", "landscape", "mutate", "receipt")))
_CASES = ("discount", "access", "natural")
_FIX = "tests/fixtures/bend/incumbent"
_ROLES = {"contract": "contracts.py", "valid": "policy.py", "mutant": "mutant/policy.py"}
_DRIVER = f"{_FIX}/driver.py"
# SHA256 of compact, key-sorted JSON {repo-relative path: SHA256 of exact file bytes}.
_FACTORY_PIN = "3dfe02fc80f7bd93f075ff19abb74869306f0cbf722cf94f969a229ecce743e6"
_FIXTURE_PIN = "a2377a0bcf6449820411a372e51726dc63ba3a20748172ca65c498dcd22e9bce"
_IMAGE_FORMAT = '{{.Id}} {{.Os}}/{{.Architecture}}{{if index .Config "Volumes"}} volumes{{end}}'
_OUTPUT_LIMIT = 65_536  # Shared by stdout and stderr, before base64 encoding.
_EXEC = ("import os,sys,time; args=[sys.executable,'-ISB',*sys.argv[1:]]; "
         "os.execv(args[0],[*args,str(time.monotonic_ns())])")
_BOUNDARIES = {
    "wall_s": "Linux monotonic elapsed seconds around verify(), including target resolution, input generation, "
              "checking or cap refusal. Excludes startup, contract loading and reporting.",
    "cpu_s": "Linux process_time delta (user + system seconds) bracketing the same verify() call, not container CPU.",
    "peak_rss_kib": "Linux getrusage(RUSAGE_SELF).ru_maxrss after verify() or refusal, before reporting. "
                    "Process lifetime high-water KiB, including launcher, interpreter, imports and spec; not a delta.",
    "startup_wall_s": "Linux monotonic seconds from immediately before exec of the fresh measurement interpreter "
                      "through imports and contract loading to immediately before verify(). Excludes Docker startup.",
    "cell_wall_s": "Host elapsed seconds for the docker run capture, including CLI, container, launcher, startup, "
                   "verification, reporting and teardown. Excludes image inspection and staging. Not pure Docker time.",
    "inputs_checked": "Verifier input rows, not function calls. Exhaustive checks determinism by calling twice. "
                      "Refuted clauses stop early; other open clauses can continue.",
    "first_repeat": "Same snapshot and arguments, fresh offline container and Python process each time. "
                    "No claim of a cold host, image or filesystem cache.",
    "source_size": "Exact file bytes and physical lines (including blank lines); contract files only for the "
                   "authoring proxy. No observed human authoring time. No application compilation measured.",
    "scope": "Finite Python domains only. Natural sampling uses draws with replacement, not a proof over Nat. "
             "Bend and Python are separate subjects.",
}


def _read(root, name):
    path = root / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"expected unlinked regular input: {name}")
    with path.open("rb") as f:
        data = f.read(256 * 1024 + 1)
    if len(data) > 256 * 1024:
        raise ValueError(f"oversized measurement input: {name}")
    return data


def _identity(path, data):
    return dict(path=path, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), lines=len(data.splitlines()))


def _pinned(root, names, expected, kind):
    files = {n: _read(root, n) for n in names}
    hashes = {n: hashlib.sha256(data).hexdigest() for n, data in files.items()}
    if hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != expected:
        raise ValueError(f"{kind} differs from the fixed measurement inputs")
    return files, hashes


def _stage(root, snapshot):
    factory, factory_hashes = _pinned(ROOT, _FACTORY_FILES, _FACTORY_PIN, "factory source")
    fixtures, _ = _pinned(root, (f"{_FIX}/{case}/{f}" for case in _CASES for f in _ROLES.values()),
                          _FIXTURE_PIN, "fixture")
    driver = _read(ROOT, _DRIVER)
    for path, data in (factory | fixtures | {_DRIVER: driver}).items():
        dest = snapshot / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o644)
    # Readable to the cell's unrelated uid even on a host with a restrictive umask.
    for directory in (snapshot, *(p for p in snapshot.rglob("*") if p.is_dir())):
        directory.chmod(0o755)
    cases = {}
    for case in _CASES:
        files = {role: f"{_FIX}/{case}/{f}" for role, f in _ROLES.items()}
        cases[case] = {"fixture": {role: _identity(p, fixtures[p]) for role, p in files.items()}}
    return dict(image=PYTHON_IMAGE, factory_source=dict(base_commit=_BASE, sha256=_FACTORY_PIN, files=factory_hashes),
                fixture_sha256=_FIXTURE_PIN, driver=_identity(_DRIVER, driver), measurement=dict(_BOUNDARIES),
                workloads=cases)


def _client(root, work, private):
    folders = [Path(p).resolve() for p in os.get_exec_path() if Path(p).is_absolute()]
    folders = [p for p in folders if cell._outside_inputs(p, root) and not p.is_relative_to(work)]
    docker = cell._docker_cli(root, folders)
    if docker is None:
        raise RuntimeError("local trusted Docker CLI required for the Python measurement")
    config = private / "client"
    config.mkdir()
    # No inherited Docker context, credentials, proxy settings or remote daemon. Never mount this client directory.
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATHEXT"}}
    env.update(PATH=os.pathsep.join(map(str, folders)), HOME=str(private), USERPROFILE=str(private),
               TEMP=str(private), TMP=str(private), DOCKER_CONFIG=str(config),
               DOCKER_HOST="npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
    info = cell._capture([str(docker), "image", "inspect", "--format", _IMAGE_FORMAT, PYTHON_IMAGE],
                         private, env, time.monotonic() + 15, 4096)
    if (info.error or info.returncode != 0 or info.stderr
            or info.stdout.splitlines() != [(PYTHON_IMAGE + " linux/amd64").encode()]):
        raise RuntimeError(f"local pinned Python image unavailable, wrong platform or volumes: {info!r}")
    return docker, env


def _write_new(path, obj):
    data = (json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return hashlib.sha256(data).hexdigest()


class _Evidence:
    def __init__(self, work):
        self.folder = work / "cells"
        self.folder.mkdir(mode=0o700)  # Reserve exclusively. Never replace another run's files.
        self.files = {}

    def save(self, name, obj):
        path = self.folder / (name + ".json")
        self.files["cells/" + path.name] = _write_new(path, obj)
        # The previous complete index stays readable until the new records are durable.
        pending = self.folder / "artifacts.pending"
        self.index_sha = _write_new(pending, self.files)
        pending.replace(self.folder / "artifacts.json")

    def rollup(self):
        return {**self.files, "cells/artifacts.json": self.index_sha}


def _valid_clause(c, method):
    return (isinstance(c, dict) and c.keys() == {
        "clause", "status", "method", "inputs_checked", "counterexample", "requirement", "text", "detail", "target_raised"}
        and c["method"] == method and c["status"] in ("proved", "refuted", "checked")
        and all(isinstance(c[k], str) for k in ("clause", "requirement", "text", "detail"))
        and type(c["inputs_checked"]) is int and c["inputs_checked"] >= 0 and type(c["target_raised"]) is bool
        and (c["counterexample"] is None or isinstance(c["counterexample"], dict)))


def _observation(out, method, elapsed):
    obs = json.loads(out.decode("utf-8"), object_pairs_hook=_unique_pairs)
    # Validate the driver wire, not the experiment's expected verdict. The campaign owns acceptance.
    if (not isinstance(obs, dict) or obs.keys() != {
            "target", "domain", "domain_size", "max_exhaustive", "examples", "seed", "wall_s", "cpu_s",
            "peak_rss_kib", "startup_wall_s", "python_version", "status", "method", "inputs_checked",
            "inputs_skipped", "clauses", "counterexample", "detail"}
            or obs["method"] != method or obs["status"] not in ("proved", "checked", "refuted", "refused")
            or not all(isinstance(obs[k], str) for k in ("target", "domain", "python_version", "detail"))
            or not all(type(obs[k]) is int and obs[k] >= 0 for k in
                       ("domain_size", "max_exhaustive", "inputs_checked", "inputs_skipped", "peak_rss_kib"))
            or not all(type(obs[k]) in (int, float) and math.isfinite(obs[k]) and obs[k] >= 0 for k in
                       ("cpu_s", "wall_s", "startup_wall_s"))
            or not all(obs[k] is None or type(obs[k]) is int for k in ("examples", "seed"))
            or not (obs["counterexample"] is None or isinstance(obs["counterexample"], dict))
            or not isinstance(obs["clauses"], list) or bool(obs["clauses"]) == (obs["status"] == "refused")
            or not all(_valid_clause(c, method) for c in obs["clauses"])):
        raise ValueError("invalid driver record")
    return {**obs, "cell_wall_s": elapsed}


def _run_cell(docker, env, private, snapshot, evidence, attempt, case, variant, method):
    owner = uuid.uuid4().hex
    label, cid = "ontofactory.incumbent.owner=" + owner, private / (owner + ".cid")
    argv = [str(docker), "run", "--rm", "--label", label, "--cidfile", str(cid), "--platform=linux/amd64",
            "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user=65534:65534", "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
            "--log-driver=none", "--no-healthcheck", "--ipc=none", "--workdir=/measure",
            "--mount", _mount(snapshot, "/measure"), "--entrypoint=/usr/bin/env", PYTHON_IMAGE,
            "-i", "HOME=/tmp", "PATH=/usr/local/bin:/usr/bin:/bin", "/usr/local/bin/python", "-ISB", "-c", _EXEC,
            "/measure/" + _DRIVER, case, variant, method]
    stem = f"{case}.{attempt}"
    identity = dict(fixture=case, attempt=attempt, variant=variant, method=method)
    reason = "capture-raised"
    observed = None
    try:
        start = time.monotonic()
        try:
            observed = cell._capture(argv, private, env, start + 30, _OUTPUT_LIMIT)
        finally:
            elapsed = time.monotonic() - start  # No evidence I/O inside the original capture boundary.
            owned = bool(cell._owned_id(cid))
            out = observed.stdout[:_OUTPUT_LIMIT] if observed else b""
            err = observed.stderr[:_OUTPUT_LIMIT - len(out)] if observed else b""
            clipped = bool(observed and len(observed.stdout) + len(observed.stderr) > _OUTPUT_LIMIT)
            error = observed.error if observed else "no-capture-result"
            evidence.save(stem + ".capture", dict(
                identity, cell_wall_s=elapsed, cid_confirmed=owned, returncode=observed.returncode if observed else None,
                capture_error=error if error in (None, "no-capture-result", "protocol-error", "cancelled",
                                                  "timeout", "unavailable") else "other-transport-error",
                raw_limit_bytes=_OUTPUT_LIMIT, clipped_by_writer=clipped,
                stdout_b64=base64.b64encode(out).decode("ascii"), stderr_b64=base64.b64encode(err).decode("ascii")))
        reason = "cell-failed"
        if observed.error or observed.returncode != 0 or err or clipped or not owned:
            raise RuntimeError(f"{stem} Python cell failed; see cells/{stem}.capture.json")
        reason = "invalid-observation"
        try:
            result = _observation(out, method, elapsed)
            evidence.save(stem + ".observation", result)
        except (ValueError, RecursionError, OverflowError):
            raise ValueError(f"{stem}: invalid Python observation; see cells/{stem}.capture.json") from None
        return result
    except BaseException as exc:
        try:
            evidence.save(stem + ".failure", dict(identity, reason=reason, exception_type=type(exc).__name__))
        finally:
            cell._remove_owned(docker, private, env, label, cell._owned_id(cid))
        if reason == "capture-raised" and isinstance(exc, Exception):
            raise RuntimeError(f"{stem} Python capture failed; see cells/{stem}.capture.json") from None
        raise


def run_python(root: Path, work: Path) -> dict:
    """Run ten fresh cells; keep evidence under a new `work/cells`, never mounted into a cell.

    The result includes the image, factory_source, fixture_sha256, driver, measurement
    boundaries and workloads. Each workload's fixture.{contract,valid,mutant} describes
    the path, sha256, bytes and lines. first, repeat, mutant and natural.exhaustive_refusal
    contain the actual observations; clauses are the incumbent's ClauseResult records.
    `artifacts` maps paths relative to work to SHA256, including cells/artifacts.json.
    That index (excluding its own digest) also survives exceptions. Capture records store
    the two byte streams as base64, jointly limited to 65,536 bytes; a transport error can
    mean the capture itself is partial. If the transport raises without returning bytes,
    its empty streams are explicitly marked no-capture-result, not a confirmed empty response.
    Infrastructure failure raises, never falls back to running Python targets on the host.
    """
    root, work = root.resolve(strict=True), work.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="incumbent-", dir=work) as tmp:
        private = Path(tmp)
        snapshot = private / "snapshot"
        report = _stage(root, snapshot)
        evidence = _Evidence(work)
        evidence.save("inputs", report)
        docker, env = _client(root, work, private)
        for case, w in report["workloads"].items():
            method = "sampled" if case == "natural" else "exhaustive"
            args = (docker, env, private, snapshot, evidence)
            if case == "natural":
                w["exhaustive_refusal"] = _run_cell(*args, "exhaustive_refusal", case, "valid", "exhaustive")
            for label, variant in (("first", "valid"), ("repeat", "valid"), ("mutant", "mutant")):
                w[label] = _run_cell(*args, label, case, variant, method)
        report["artifacts"] = evidence.rollup()
        return report
