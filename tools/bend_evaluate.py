"""Run the preregistered local Bend/Python acceptance campaign. Never operates a live provider or sandbox."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import platform
import re
import stat
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src")]
from ontofactory.lifecycle.model import STAGES
from ontofactory.pdd.bend_app_snapshot import GitInputs
from ontofactory.pdd.bend_app_tests import PYTHON_IMAGE
from ontofactory.pdd.bend_build import CPU_IMAGE


PROTOCOL = "docs/evaluations/bend-campaign-protocol.md"
PROTOCOL_SHA = "f95b849d04970c4ce534f90b7980b500359345f66a663b37652b8f3cc11ff543"
PROTOCOL_COMMIT = "e976158a0f99f4d5e6588ca51b8dfc6a7c3c5d0b"
LAWS = {"discount": ["approved_allowed", "unapproved_limit"], "access": ["both_required"], "natural": ["right_zero"]}
PY_CASES = {"discount": ("proved", "exhaustive", 20002), "access": ("proved", "exhaustive", 4),
            "natural": ("checked", "sampled", 2000)}
CONTROL_LABELS = {"wrong_implementation", "unfinished_proof", "omitted_law", "unsafe", "undeclared_dependency",
                  "wrong_subject", "missing_tool", "deleted_manifest", "unrelated_repository_test", "wrapper_regression",
                  "stale_receipt", "rollback", "repair_rounds", "unchanged_laws", "same_elf", "twelve_stages"}


def _wire(obj):
    return (json.dumps(obj, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _pin(value, n=64):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{n}}}", value) is not None


def _metric(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def _require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def reserve_output(directory, root):
    from ontofactory.lifecycle.bend_state import _directory
    requested = Path(directory).expanduser()
    if not requested.name or requested.name in (".", ".."):
        raise ValueError("name a new directory")
    parent = _directory(Path(os.path.abspath(requested.parent)))
    if parent != requested.parent.resolve(strict=True):
        raise ValueError("ambiguous campaign output parent")
    path = parent / requested.name
    if path.exists() or path.is_symlink():
        raise FileExistsError("campaign output must be new; never reuse an old result")
    if (path.is_relative_to(Path(root).resolve())
            or any(os.path.lexists(p / ".git") for p in path.parents)
            or path.is_relative_to(Path.home() / ".ontofactory")):
        raise ValueError("use a new directory outside Git checkouts and operator state, with an existing unlinked parent")
    path.mkdir(mode=0o700)
    return _directory(path, private=True)


def fingerprint(root, archive=None):
    """Hash actual tracked bytes against HEAD; ignore untracked prose but refuse untracked execution inputs."""
    root = Path(root).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ontofactory-eval-source-") as raw:
        git = GitInputs(root, Path(raw), time.monotonic() + 120)
        rev = git.git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        tree = git.git("rev-parse", rev + "^{tree}").decode().strip()
        _require(not git.git("diff", "--cached", "--no-ext-diff", "--no-renames", "--name-only", "-z", rev, "--",
                             limit=2*1024**2), "Git index differs from the measured source commit")
        stray = git.git("ls-files", "--others", "--exclude-standard", "-z", "--", "tools", "src", "tests",
                        "tests_bend", "tests_extras", "examples", ".github", "pytest.ini", "conftest.py", "setup.cfg",
                        limit=2*1024**2)
        _require(not stray, "untracked campaign input; use a clean, trusted factory checkout")
        hashes = {}
        with tarfile.open(archive, "x") if archive else nullcontext() as tar:
            for name, (mode, kind, oid, _) in sorted(git.tree(rev).items()):
                path = root / name
                _require(mode in (b"100644", b"100755") and kind == b"blob" and path.resolve(strict=True) == path
                         and stat.S_ISREG(path.lstat().st_mode), "nonregular committed input: " + name)
                data = path.read_bytes()
                blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
                _require(oid == blob, "input differs from committed bytes: " + name)
                hashes[name] = _sha(data)
                if tar is not None:
                    info = tarfile.TarInfo(name)
                    info.mode, info.size = int(mode, 8) & 0o777, len(data)
                    tar.addfile(info, io.BytesIO(data))
        _require(git.git("rev-parse", "HEAD").decode().strip() == rev, "factory revision moved")
    return {"factory_commit": rev, "git_tree": tree, "tracked_files": len(hashes), "inputs_sha256": _sha(_wire(hashes)),
            "protocol_sha256": hashes.get(PROTOCOL)}


def source_identity(root):
    obj = fingerprint(root)
    _require(obj["protocol_sha256"] == PROTOCOL_SHA, "unknown campaign protocol; predeclare a new version first")
    return {**obj, "protocol_commit": PROTOCOL_COMMIT}


def validate_native(report):
    _require(report["image"] == CPU_IMAGE and set(report["workloads"]) == set(LAWS), "wrong Bend corpus or image")
    for name, laws in LAWS.items():
        workload = report["workloads"][name]
        first, repeat, bad = (workload[k] for k in ("first", "repeat", "mutant"))
        for sample in (first, repeat):
            _require(sample["outcome"] == "kernel-accepted" and sample["laws"] == laws
                     and _metric(sample["wall_s"]) and _pin(sample["kernel_sha256"]) and _pin(sample["snapshot_sha256"]),
                     f"{name}: missing complete native acceptance")
        _require(all(first[k] == repeat[k] for k in ("snapshot_sha256", "kernel_sha256"))
                 and _pin(workload["approval_sha256"]), f"{name}: native repeat did not reproduce")
        _require(bad["outcome"] == "invalid-or-incomplete" and bad["laws"] == [] and _metric(bad["wall_s"])
                 and _pin(bad["snapshot_sha256"]) and bad["snapshot_sha256"] != first["snapshot_sha256"],
                 f"{name}: changed implementation was not independently rejected")
        _require(all(type(workload[k]) is int and workload[k] > 0 for k in ("proof_bytes", "proof_lines")),
                 f"{name}: missing proof size")
        profile = workload["profile"]
        _require(_metric(profile["cpu_s"]) and _metric(profile["peak_rss_kib"]) and bool(profile["scope"]),
                 f"{name}: missing scoped native resource measurement")
    builds = report["workloads"]["discount"]["builds"]
    _require(len(builds) == 2 and _pin(builds[0]["binary_sha256"]) and builds[0]["binary_sha256"] == builds[1]["binary_sha256"]
             and all(_metric(b["wall_s"]) for b in builds), "discount binary was not reproduced")


def validate_python(report):
    _require(report["image"] == PYTHON_IMAGE and set(report["workloads"]) == set(PY_CASES), "wrong Python corpus or image")
    for name, (status, method, count) in PY_CASES.items():
        workload = report["workloads"][name]
        for label in ("first", "repeat", "mutant"):
            obs = workload[label]
            _require(obs["method"] == method and all(_metric(obs[k]) for k in ("wall_s", "cpu_s", "peak_rss_kib", "cell_wall_s"))
                     and obs["inputs_skipped"] == 0, f"{name}: missing scoped Python observation")
            if label != "mutant":
                _require(obs["status"] == status and obs["counterexample"] is None and obs["inputs_checked"] == count
                         and obs["clauses"] and all(c["status"] == status for c in obs["clauses"]),
                         f"{name}: incorrect positive Python coverage")
            else:
                _require(obs["status"] == "refuted" and isinstance(obs["counterexample"], dict)
                         and any(c["status"] == "refuted" and c["counterexample"] == obs["counterexample"]
                                 for c in obs["clauses"]), f"{name}: missing Python counterexample")
            if name == "natural":
                _require(obs["seed"] == 0 and obs["examples"] == 2000, "natural sample parameters changed")
        witness = workload["mutant"]["counterexample"]
        if name == "discount":
            _require(witness.get("basis_points") == 1000 and witness.get("manager_approved") is False,
                     "wrong discount witness")
        elif name == "access":
            e, g = witness.get("enabled"), witness.get("granted")
            _require(type(e) is bool and type(g) is bool and e != g, "wrong Boolean witness")
        else:
            _require(type(witness.get("n")) is int and 0 <= witness["n"] <= 2_000_000, "wrong natural witness")
            refusal = workload["exhaustive_refusal"]
            _require(refusal["status"] == "refused" and refusal["method"] == "exhaustive" and not refusal["inputs_checked"]
                     and refusal["domain_size"] == 2_000_001 and refusal["max_exhaustive"] == 2_000_000,
                     "missing incumbent exhaustive-cap observation")
        contract = workload["fixture"]["contract"]
        _require(_pin(contract["sha256"]) and contract["bytes"] > 0 and contract["lines"] > 0, "missing Python source size")


def validate_lifecycle(report, native):
    checks = report["controls"]
    _require(report["complete"] is True and report["live_complete"] is False and report["live_model_cost_usd"] is None
             and report["repair_attempts"] == 1 and report["stages"] == dict.fromkeys(STAGES, "passed")
             and CONTROL_LABELS <= checks.keys() and all(v["observed"] == v["expected"] for v in checks.values()),
             "missing or contradictory factory controls")
    result = report["pytest"]
    _require(result["tests"] == result["passed"] == len(result["nodeids"]) and result["tests"] >= 37
             and result["skipped"] == result["errors"] == result["failures"] == 0, "incomplete real factory test suite")
    _require(report["elf_sha256"] == native["workloads"]["discount"]["builds"][0]["binary_sha256"],
             "benchmark executable differs from the factory release")


def _raw_artifacts(phase, report, work):
    if phase == "native":
        paths = [f"{name}/{label}.{kind}.json" for name in LAWS for label in ("first", "repeat", "mutant")
                 for kind in ("kernel", "diagnostics")]
    elif phase == "lifecycle":
        paths = [report["artifacts"][k] for k in ("junit", "observations")]
    elif phase == "regressions":
        paths = [report[k]["junit"] for k in ("core", "extras")]
        if report["windows"]["status"] == "passed":
            paths.append(report["windows"]["junit"])
    elif phase == "python":
        paths = ["cells/inputs.json", "cells/artifacts.json"]
        attempts = [(name, label) for name in PY_CASES for label in ("first", "repeat", "mutant")]
        attempts.append(("natural", "exhaustive_refusal"))
        paths += [f"cells/{name}.{label}.{kind}.json" for name, label in attempts for kind in ("capture", "observation")]
        _require(set(paths) == set(report["artifacts"]), "missing or unexpected Python cell evidence")
    else:
        paths = []
    records = {}
    for relative in paths:
        path = work / relative
        _require(path.resolve(strict=True) == path and path.is_relative_to(work) and path.is_file()
                 and not Path(relative).is_absolute() and ".." not in Path(relative).parts
                 and 0 < path.stat().st_size <= 8 * 1024**2, "invalid or absent raw evidence")
        records[relative] = _sha(path.read_bytes())
    if phase == "python":
        _require(records == report["artifacts"], "Python cell evidence differs from its capture index")
        for name, label in attempts:
            stem = work / "cells" / (name + "." + label)
            capture = json.loads(Path(str(stem) + ".capture.json").read_bytes())
            obs = json.loads(Path(str(stem) + ".observation.json").read_bytes())
            measured = json.loads(base64.b64decode(capture["stdout_b64"], validate=True))
            measured["cell_wall_s"] = capture["cell_wall_s"]
            _require((capture["fixture"], capture["attempt"], capture["returncode"]) == (name, label, 0)
                     and capture["cid_confirmed"] is True and capture["capture_error"] is None
                     and capture["clipped_by_writer"] is False and capture["stderr_b64"] == ""
                     and _wire(measured) == _wire(obs) == _wire(report["workloads"][name][label]),
                     f"{name}/{label}: raw Python response differs from the measured observation")
    if phase == "native":
        from ontofactory.pdd.bend_evidence import BendEvidence
        for name, row in report["workloads"].items():
            for label in ("first", "repeat", "mutant"):
                base = f"{name}/{label}"
                wire = (work / f"{base}.kernel.json").read_bytes()
                verdict = BendEvidence.from_bytes(wire)
                observation = row[label]
                _require(verdict.outcome.value == observation["outcome"] and list(verdict.accepted_laws) == observation["laws"]
                         and verdict.identity.snapshot_sha256 == observation["snapshot_sha256"]
                         and verdict.identity.approval_sha256 == row["approval_sha256"]
                         and verdict.identity.toolchain_sha256 == CPU_IMAGE[7:]
                         and verdict.diagnostics_sha256 == records[f"{base}.diagnostics.json"]
                         and (label == "mutant" or _sha(wire) == observation["kernel_sha256"]),
                         f"{base}: raw kernel record differs from measurement")
    return records


@contextmanager
def local_daemon(home):
    # All comparative phases must use the operator's *local* daemon, without registry credentials or a remote context.
    set_to = {"DOCKER_CONFIG": str(home), "DOCKER_HOST": "npipe:////./pipe/docker_engine" if os.name == "nt"
              else "unix:///var/run/docker.sock"}
    keys = {*set_to, "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_TLS", "DOCKER_CERT_PATH"}
    old = {key: os.environ.get(key) for key in keys}
    try:
        for key in keys:
            os.environ.pop(key, None)
        os.environ.update(set_to)
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def native_phase(root, work):
    from bend_eval_native import run_native
    return run_native(root, work)


def python_phase(root, work):
    from bend_eval_python import run_python
    return run_python(root, work)


def lifecycle_phase(root, work):
    from bend_eval_lifecycle import run_lifecycle
    return run_lifecycle(root, work)


def execute(root, directory, extras_python):
    from bend_eval_regressions import run_regressions
    dest = reserve_output(directory, root)
    run = {"schema": "ontofactory.local-campaign/v1", "run_id": uuid.uuid4().hex,
           "started_utc": datetime.now(timezone.utc).isoformat(), "host": platform.system() + "/" + platform.machine(),
           "python": platform.python_version(), "local_status": "failed", "live_status": "not-run",
           "live_model_cost_usd": None, "reports": {}}
    phase = "source"
    try:
        identity = run["source"] = source_identity(root)
        with tempfile.TemporaryDirectory(prefix="ontofactory-eval-client-") as trusted:
            with local_daemon(Path(trusted)):
                for phase in ("native", "python", "lifecycle", "regressions"):
                    print(f"Running {phase}...", flush=True)
                    work = dest / phase
                    work.mkdir(mode=0o700)
                    if phase == "regressions":
                        def archive(repo, path):
                            _require(fingerprint(repo, path)["inputs_sha256"] == identity["inputs_sha256"],
                                     "regression snapshot changed")
                        report = run_regressions(root, work, extras_python, archive)
                    else:
                        report = {"native": native_phase, "python": python_phase, "lifecycle": lifecycle_phase}[phase](root, work)
                    data = _wire(report)
                    with (work / "result.json").open("xb") as f:
                        f.write(data)
                    run["reports"][phase] = {"path": f"{phase}/result.json", "sha256": _sha(data)}
                    if phase == "native":
                        native = report
                        validate_native(report)
                    elif phase == "python":
                        validate_python(report)
                    elif phase == "lifecycle":
                        validate_lifecycle(report, native)
                    else:
                        from bend_eval_regressions import CORE_SKIPS, EXTRAS, EXTRAS_REQUIRED
                        core, extra = report["core"], report["extras"]
                        _require(core["passed"] >= 1725 and core["skipped"] == sorted(CORE_SKIPS)
                                 and core["tests"] == core["passed"] + len(CORE_SKIPS) and core["image"] == PYTHON_IMAGE
                                 and extra["versions"] == EXTRAS and extra["tests"] == extra["passed"] >= len(EXTRAS_REQUIRED)
                                 and extra["skipped"] == [], "regression tier is incomplete")
                        if os.name == "nt":
                            windows = report["windows"]
                            _require(windows["status"] == "passed"
                                     and windows["passed"] == windows["tests"] == len(CORE_SKIPS)
                                     and windows["probe"] == {"visible_console_observed": False, "arguments_preserved": True,
                                                              "cwd_preserved": True, "child_exit": 23},
                                     "missing native Windows checks")
                    run["reports"][phase]["artifacts"] = _raw_artifacts(phase, report, work)
        phase = "source-recheck"
        _require(source_identity(root) == identity, "source changed during campaign")
        run["local_status"] = "passed"
    except Exception as exc:
        run.update(failed_phase=phase, error=f"{type(exc).__name__}: {exc}"[:2048])
        if (dest / phase).is_dir():
            run["partial_work_directory"] = phase
        if phase == "python" and (index := dest / "python/cells/artifacts.json").is_file():
            run["partial_python_index"] = {"path": "python/cells/artifacts.json", "sha256": _sha(index.read_bytes())}
        print(f"Local campaign failed in {phase}: {run['error']}", file=sys.stderr)
    run["finished_utc"] = datetime.now(timezone.utc).isoformat()
    with (dest / "campaign.json").open("xb") as f:
        f.write(_wire(run))
    print(f"Local {run['local_status']}; live acceptance not run. Evidence: {dest}", flush=True)
    return int(run["local_status"] != "passed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="new private directory outside Git (parent must exist)")
    parser.add_argument("--extras-python", type=Path, help="interpreter with the pinned semantica extra and pytest")
    args = parser.parse_args(argv)
    try:
        return execute(ROOT, args.output_dir, args.extras_python)
    except (ValueError, OSError) as exc:
        print(f"Cannot start campaign: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
