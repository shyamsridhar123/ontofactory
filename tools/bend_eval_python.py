"""Measure the preregistered Python fixtures with the actual incumbent verifier. No image acquisition."""
from __future__ import annotations

import hashlib
import json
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


def _run_cell(docker, env, private, snapshot, case, variant, method):
    owner = uuid.uuid4().hex
    label, cid = "ontofactory.incumbent.owner=" + owner, private / (owner + ".cid")
    argv = [str(docker), "run", "--rm", "--label", label, "--cidfile", str(cid), "--platform=linux/amd64",
            "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user=65534:65534", "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
            "--log-driver=none", "--no-healthcheck", "--ipc=none", "--workdir=/measure",
            "--mount", _mount(snapshot, "/measure"), "--entrypoint=/usr/bin/env", PYTHON_IMAGE,
            "-i", "HOME=/tmp", "PATH=/usr/local/bin:/usr/bin:/bin", "/usr/local/bin/python", "-ISB", "-c", _EXEC,
            "/measure/" + _DRIVER, case, variant, method]
    try:
        start = time.monotonic()
        observed = cell._capture(argv, private, env, start + 30, 65_536)
        elapsed = time.monotonic() - start
        if observed.error or observed.returncode != 0 or observed.stderr or not cell._owned_id(cid):
            raise RuntimeError(f"{case}/{variant}/{method} Python cell failed: {observed!r}")
        return {**json.loads(observed.stdout), "cell_wall_s": elapsed}
    except BaseException:
        cell._remove_owned(docker, private, env, label, cell._owned_id(cid))
        raise


def run_python(root: Path, work: Path) -> dict:
    """Run ten fresh cells; use only a private child of the existing scratch directory `work`.

    The result includes the image, factory_source, fixture_sha256, driver, measurement
    boundaries and workloads. Each workload's fixture.{contract,valid,mutant} describes
    the path, sha256, bytes and lines. first, repeat, mutant and natural.exhaustive_refusal
    contain the actual observations; clauses are the incumbent's ClauseResult records.
    Infrastructure failure raises, never falls back to running Python targets on the host.
    """
    root, work = root.resolve(strict=True), work.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="incumbent-", dir=work) as tmp:
        private = Path(tmp)
        snapshot = private / "snapshot"
        report = _stage(root, snapshot)
        docker, env = _client(root, work, private)
        for case, w in report["workloads"].items():
            method = "sampled" if case == "natural" else "exhaustive"
            args = (docker, env, private, snapshot, case)
            if case == "natural":
                w["exhaustive_refusal"] = _run_cell(*args, "valid", "exhaustive")
            for label, variant in (("first", "valid"), ("repeat", "valid"), ("mutant", "mutant")):
                w[label] = _run_cell(*args, variant, method)
        return report
