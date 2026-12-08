"""Offline measurements on the fixed native comparison corpus, not release authority.

first/repeat.wall_s times the entire production check_bend call (Git staging, Docker,
inspection, verdict and cleanup). First use is not a cold machine or download. Build
wall_s separately times build_bend, including artifact transfer. kernel_sha256 hashes
the exact serialized host kernel record, not the checker executable. proof_bytes and
proof_lines count the bytes and physical lines of PROOF.bend, including imports and
blank lines; none of these fixed fixtures has a separate proof helper.
"""
import base64
import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import NamedTuple

from ontofactory.pdd import bend_cell as cell
from ontofactory.pdd.bend import _copy_blobs, check_bend
from ontofactory.pdd.bend_build import CPU_IMAGE, build_bend
from ontofactory.pdd.bend_manifest import BendManifest, _checked_path, load_manifest


class Fixture(NamedTuple):
    item: str
    laws: tuple[str, ...]
    snapshot: str
    before: bytes
    after: bytes


_FIXTURES = {
    "discount": Fixture("SALE", ("approved_allowed", "unapproved_limit"),
                        "4b4f917d95c0981330f124205936b2b7fbe28eabece0b0dee2d0ecc974acc3d9",
                        b"U32.is_le(basis_points, 1000)", b"U32.is_lt(basis_points, 1000)"),
    "access": Fixture("ACCESS", ("both_required",),
                      "58763a3c83d59890481de969eceac1295716942dca88192bb9aab6d7a393772c",
                      b"Bool.and(enabled, granted)", b"Bool.or(enabled, granted)"),
    "natural": Fixture("NAT", ("right_zero",),
                       "78e64f318b212de2f676d866b071d4642e6a343767a34f62f021d9643487047e",
                       b"Nat.add(x, 0n)", b"Nat.add(x, 1n)"),
}
_DISCOUNT_EXTRA = ("app/main.bend", "bridge.py", "tests/test_bridge.py",
                   "tests/test_bridge_contract.py", "tests/test_oracle.py")


def _git(repo: Path, *args: str) -> str:
    # Private fixture commits only. No inherited Git directory, hooks, attributes,
    # signing, user timestamps, templates, credentials or network transports.
    git = shutil.which("git.exe" if os.name == "nt" else "git")
    if not git or not Path(git).is_absolute() or not cell._outside_inputs(Path(git).resolve(), repo):
        raise ValueError("trusted Git executable outside fixture required")
    env = dict(cell.host_env(), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_ATTR_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    for role in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{role}_NAME": "Fixture", f"GIT_{role}_EMAIL": "fixture@example.invalid",
                    f"GIT_{role}_DATE": "2000-01-01T00:00:00+0000"})
    return subprocess.run([git, "-c", "core.autocrlf=false", "-c", f"core.attributesFile={os.devnull}",
                           "-c", "gc.auto=0", *args], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, check=True, timeout=30, creationflags=cell._NO_WINDOW
                          ).stdout.decode("ascii").strip()


def _commit(repo: Path, paths, message: str) -> str:
    _git(repo, "add", "--", *paths)
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _stage(root: Path, repo: Path, name: str) -> tuple[BendManifest, str]:
    fixture = _FIXTURES[name]
    prefix = "examples/bend_discount" if name == "discount" else f"tests/fixtures/bend/native/{name}"
    spec = f"specs/{fixture.item}"
    paths = (f"{spec}/bend.json", f"{spec}/intent.md", f"{spec}/LAWS.bend", "app/policy.bend",
             f"proofs/{fixture.item}/PROOF.bend", *(_DISCOUNT_EXTRA if name == "discount" else ()))
    repo.mkdir(mode=0o700)
    for rel in paths:
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(_checked_path(root, f"{prefix}/{rel}").read_bytes())
    m = load_manifest(repo, "specs", fixture.item)
    if m.candidate_digest(repo) != fixture.snapshot or m.required_laws != fixture.laws:
        raise ValueError(f"{name}: staged files do not match the pinned snapshot and law set")
    _git(repo, "init", "--template=", "--object-format=sha1", "-qb", "main")
    return m, _commit(repo, paths, "Fixed comparison fixture")


def _mutate(repo: Path, m: BendManifest, name: str) -> str:
    subject = repo / m.subject
    before, after = _FIXTURES[name].before, _FIXTURES[name].after
    raw = subject.read_bytes()
    if raw.count(before) != 1:
        raise ValueError(f"{name}: cannot identify the fixed subject mutation")
    subject.write_bytes(raw.replace(before, after))
    return _commit(repo, (m.subject,), "Change only the production subject")


def _measure(repo, m, revision, approval, name, label):
    start = time.perf_counter()
    check = check_bend(repo, m, revision=revision, expected_approval=approval, image=CPU_IMAGE)
    elapsed = time.perf_counter() - start
    ev = check.evidence
    wire = ev.to_bytes()
    (repo.parent / f"{label}.kernel.json").write_bytes(wire)
    (repo.parent / f"{label}.diagnostics.json").write_bytes(check.diagnostics)
    last = json.loads(check.diagnostics)[-1]
    valid = label != "mutant"
    expected = "kernel-accepted" if valid else "invalid-or-incomplete"
    if (ev.outcome != expected or ev.accepted_laws != (_FIXTURES[name].laws if valid else ())
            or last.get("action") != "verdict" or ev.identity.approval_sha256 != approval):
        reason = base64.b64decode(last.get("stderr", "")).decode(errors="replace")[:2000]
        raise RuntimeError(f"{name}/{label}: expected {expected} at verdict, got {ev.outcome} "
                           f"at {last.get('action')}: {reason}; see {repo.parent}")
    snapshot = ev.identity.snapshot_sha256
    if snapshot != m.candidate_digest(repo) or valid != (snapshot == _FIXTURES[name].snapshot):
        raise RuntimeError(f"{name}/{label}: unexpected committed snapshot identity {snapshot}")
    record = dict(outcome=ev.outcome.value, laws=list(ev.accepted_laws), wall_s=elapsed, snapshot_sha256=snapshot)
    if valid:
        record["kernel_sha256"] = hashlib.sha256(wire).hexdigest()
    return record, wire


# Runs *inside* the pinned Linux cell. Inherit its bounded stdout/stderr; do not
# capture arbitrary-sized output inside the profiler. Nothing is imported from /work.
_PROFILE = """\
import json, resource, subprocess, sys
subprocess.run(sys.argv[1:], check=True)
r = resource.getrusage(resource.RUSAGE_CHILDREN)
print(json.dumps([r.ru_utime + r.ru_stime, r.ru_maxrss]))
"""
_SCOPE = ("Separate Linux bend --verdict process and waited descendants (including BendTT); "
          "user + system CPU seconds and largest single-process peak RSS in KiB, not summed RSS. "
          "Excludes inspection, Git, Docker startup, profiler and build; not gate acceptance or a limit.")


def _profile(repo: Path, m: BendManifest, revision: str, snapshot: str) -> dict:
    # Reconstruct the accepted closure from its immutable commit, not the current
    # worktree. Mount only that closure and the same two-import driver as check_bend.
    with tempfile.TemporaryDirectory(dir=repo.parent, prefix="profile-") as directory:
        private = Path(directory)
        source = private / "inputs"
        _copy_blobs(repo, revision, (*m.approved_files, *m.candidate_files), source)
        if m.candidate_digest(source) != snapshot:
            raise RuntimeError("profiling inputs differ from accepted snapshot")
        (source / "CHECK.bend").write_bytes(
            f"import ./{m.spec}/LAWS.bend as Laws\nimport ./{m.proof} as Proof\n".encode("ascii"))
        if os.name != "nt":
            source.chmod(0o755)
            for path in source.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
        folders = [Path(p).resolve() for p in os.get_exec_path() if Path(p).is_absolute()]
        folders = [p for p in folders if cell._outside_inputs(p, repo.parent)]
        docker = cell._docker_cli(repo.parent, folders)
        if docker is None:
            raise RuntimeError("trusted Docker client required for native profile")
        env = cell.host_env()
        env.update((k, os.environ[k]) for k in cell._CLIENT_SETTINGS if k in os.environ)
        env["PATH"] = os.pathsep.join(map(str, folders))
        cid = private / "cid"
        owner = "ontofactory.bend.profile=" + uuid.uuid4().hex
        args = cell._argv(docker, cid, owner, source, CPU_IMAGE, "verdict")
        # Wrap exactly the verifier's fixed argv; retain all production cell isolation.
        index = args.index("--entrypoint") + 1
        program, image, *arguments = args[index:]
        args[index:] = ["/usr/local/bin/python3", image, "-I", "-B", "-c", _PROFILE, program, *arguments]
        try:
            result = cell._capture(args, private, env, time.monotonic() + 30, 4096)
            if result.error or result.returncode != 0 or result.stderr or not cell._owned_id(cid):
                raise RuntimeError(f"diagnostic native profile failed: {result!r}")
        except BaseException:
            cell._remove_owned(docker, private, env, owner, cell._owned_id(cid))
            raise
        lines = result.stdout.splitlines()
        if len(lines) != 2 or lines[0] != b"ALL PROOFS CHECK":
            raise RuntimeError(f"unexpected diagnostic verdict output: {result.stdout!r}")
        cpu, rss = json.loads(lines[1])
        if type(cpu) not in (int, float) or not math.isfinite(cpu) or cpu <= 0 or type(rss) != int or rss <= 0:
            raise RuntimeError("missing measured Linux CPU or peak RSS")
        return dict(cpu_s=cpu, peak_rss_kib=rss, scope=_SCOPE)


def run_native(root: Path, work: Path) -> dict:
    """Run only the three pinned fixtures; work must be a new, empty private temp directory.

    Raw kernel records and diagnostics, including unexpected outcomes, stay under
    work/<name>/ beside its disposable Git repo. No changes to the factory checkout.
    """
    root, work = root.resolve(strict=True), work.resolve(strict=True)
    if work.is_relative_to(root) or not work.is_dir() or any(work.iterdir()):
        raise ValueError("native measurements need an empty private work directory outside the source checkout")
    workloads = {}
    for name in _FIXTURES:
        store = work / name
        store.mkdir(mode=0o700)
        repo = store / "repo"
        m, revision = _stage(root, repo, name)
        approval = m.approval_digest(repo)
        proof = (repo / m.proof).read_bytes()
        data = dict(proof_bytes=len(proof), proof_lines=len(proof.splitlines()), approval_sha256=approval)
        for label in ("first", "repeat"):
            record, wire = _measure(repo, m, revision, approval, name, label)
            data[label] = record
            if name == "discount":
                start = time.perf_counter()
                artifact = build_bend(repo, m, revision=revision, evidence=wire,
                                      host_record_sha256=record["kernel_sha256"], expected_approval=approval,
                                      image=CPU_IMAGE, entry="app/main.bend")
                elapsed = time.perf_counter() - start
                digest = hashlib.sha256(artifact.binary).hexdigest()
                if (artifact.binding.binary_sha256 != digest
                        or artifact.binding.snapshot_sha256 != record["snapshot_sha256"]):
                    raise RuntimeError("compiled discount artifact does not match the build binding")
                data.setdefault("builds", []).append(dict(wall_s=elapsed, binary_sha256=digest))
        if data["first"]["kernel_sha256"] != data["repeat"]["kernel_sha256"]:
            raise RuntimeError(f"{name}: repeated kernel evidence differs at the same commit")
        if name == "discount" and data["builds"][0]["binary_sha256"] != data["builds"][1]["binary_sha256"]:
            raise RuntimeError("discount: compiled binary changed on repeat")
        data["profile"] = _profile(repo, m, revision, data["first"]["snapshot_sha256"])
        revision = _mutate(repo, m, name)
        data["mutant"], _ = _measure(repo, m, revision, approval, name, "mutant")
        workloads[name] = data
    return {"image": CPU_IMAGE, "workloads": workloads}
