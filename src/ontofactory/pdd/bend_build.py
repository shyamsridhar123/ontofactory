"""Build a Linux CPU artifact for an independently pinned, kernel-accepted source snapshot.

The binding is a host observation of compiler output, not proof of compiler correctness
or of the IO entry's behavior. Treat the binding as trusted only in host-owned storage.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import struct
import sys
import tarfile
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import bend_cell as cell
from .bend import _copy_blobs, _git
from .bend_evidence import BendIdentity, accepted_host_laws
from .bend_manifest import BendManifest, _validate_file_set, load_manifest
from .frappe_profile import FrappeProfile, _require_bound_checkout

CPU_IMAGE = "sha256:b7b61702f045c81e8b9bea8614fd737c7371e9eb95d20e939c1abbb7878bb738"
_OUTPUT = "/var/tmp/bend-runtime"
_MAX_BINARY = 16 * 1024 * 1024
# The pilot IO adapter may parse inputs, but cannot replace the proved decision.
_DISCOUNT_IO = """import Base
import @SUBJECT@ as Policy

def decision(basis_points: U32, approved: Bool, in_range: Bool) -> String:
  match in_range:
    case False{}: "invalid"
    case True{}: Bool.pick(String, Policy.@ENTRYPOINT@(basis_points, approved), "allow", "deny")

def with_amount(amount: Maybe<&2, U32>, approved: Bool) -> String:
  match amount:
    case None{}: "invalid"
    case Some{+bp}: decision(bp, approved, U32.is_le(bp, 10000))

def response(args: List<String>) -> String:
  match args:
    case [_, amount, "0"]: with_amount(U32.read(amount), False{})
    case [_, amount, "1"]: with_amount(U32.read(amount), True{})
    case _: "invalid"

def main() -> IO(Unit):
  do IO<Unit>:
    args : List<String> <- IO.args()
    IO.print(response(args))
"""


def _require_delegating_entry(source: Path, manifest: BendManifest, entry: str) -> None:
    subject = posixpath.relpath(manifest.subject, posixpath.dirname(entry))
    if not subject.startswith("."):
        subject = "./" + subject
    expected = _DISCOUNT_IO.replace("@SUBJECT@", subject).replace("@ENTRYPOINT@", manifest.entrypoint).encode()
    if (source / entry).read_bytes().replace(b"\r\n", b"\n") != expected:
        raise ValueError("Bend runtime requires the reviewed delegation-only discount IO entry")


@dataclass(frozen=True, slots=True)
class BendBinding:
    snapshot_sha256: str
    revision: str
    evidence_sha256: str
    compiler_image: str
    entry: str
    binary_sha256: str


@dataclass(frozen=True, slots=True)
class BendArtifact:
    binary: bytes
    binding: BendBinding


def _elf(data: bytes) -> None:
    """Require ELF64 little-endian x86-64, with a file-backed executable entry point."""
    invalid = ValueError("expected an executable Linux x86-64 ELF")
    if len(data) < 64 or data[:7] != b"\x7fELF\x02\x01\x01" or data[7] not in (0, 3):
        raise invalid
    kind, arch, version, entry, phoff, _, _, ehsize, phsize, phnum = struct.unpack_from("<HHIQQQIHHH", data, 16)
    if (kind not in (2, 3) or arch != 62 or version != 1 or not entry or ehsize != 64 or phsize != 56
            or phoff < ehsize or phoff + phsize * phnum > len(data)):
        raise invalid
    executable_entry = False
    for i in range(phnum):
        segment, flags, offset, addr, _, size, memsize, _ = struct.unpack_from("<II6Q", data, phoff + i * phsize)
        if segment == 1:  # PT_LOAD
            if size > memsize or offset + size > len(data):
                raise invalid
            if flags & 1 and addr <= entry < addr + size:
                executable_entry = True
    if not executable_entry:
        raise invalid


def _copied_binary(archive: bytes) -> bytes:
    # docker cp to stdout yields a tar; never extract its paths, links or metadata on the host.
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            member = tar.next()
            if (not member or member.name != "bend-runtime" or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    or member.issparse() or not member.mode & 0o111 or not 0 < member.size <= _MAX_BINARY):
                raise ValueError("expected a single regular compiler output")
            with tar.extractfile(member) as f:
                binary = f.read(member.size)
            if len(binary) != member.size or tar.next() is not None:
                raise ValueError("unexpected compiler output archive")
    except tarfile.TarError as exc:
        raise ValueError("invalid compiler output archive") from exc
    _elf(binary)
    return binary


def _compile(repo: Path, source: Path, image: str, entry: str, timeout_s: float) -> bytes:
    # The host command, output path, mount locations and CPU compiler are not candidate options.
    dirs = (Path(d).resolve() for d in os.get_exec_path() if Path(d).is_absolute())
    folders = [p for p in dirs if cell._outside_inputs(p, repo) and not p.is_relative_to(source.parent)]
    docker = cell._docker_cli(repo, folders)
    if docker is None:
        raise RuntimeError("trusted Docker client unavailable")
    env = cell.host_env()
    env.update((k, os.environ[k]) for k in cell._CLIENT_SETTINGS if k in os.environ)
    env["PATH"] = os.pathsep.join(map(str, folders))
    private = source.parent
    deadline = time.monotonic() + timeout_s

    def command(args, stage, *, limit=65536, until=deadline):
        if time.monotonic() >= until:
            raise RuntimeError(f"Bend {stage} failed: timeout")
        result = cell._capture([str(docker), *args], private, env, until, limit)
        if result.error or result.returncode != 0:
            reason = result.error or f"exit {result.returncode}"
            raise RuntimeError(f"Bend {stage} failed: {reason}; stderr={result.stderr[:512]!r}")
        return result

    meta = command(["image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", image], "image", limit=256)
    expected = (image + " linux/amd64").encode("ascii")
    if meta.stderr or meta.stdout not in (expected + b"\n", expected + b"\r\n"):
        raise RuntimeError("unexpected local Bend compiler image or platform")

    mount = io.StringIO(newline="")
    csv.writer(mount).writerow(("type=bind", f"source={source}", "target=/work", "readonly", "bind-recursive=disabled"))
    cidfile = private / "cid"
    label = "ontofactory.bend.owner=" + uuid.uuid4().hex
    proxy_env = [opt for key in cell._PROXIES for name in (key, key.lower()) for opt in ("--env", name + "=")]
    run = [
        "run", "--cidfile", str(cidfile), "--label", label, "--platform", "linux/amd64", "--pull", "never",
        "--network", "none", "--read-only", "--user", "65534:65534", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "128", "--memory", "512m", "--memory-swap", "512m",
        "--cpus", "1", "--log-driver", "none", "--no-healthcheck", "--ulimit", f"fsize={_MAX_BINARY}:{_MAX_BINARY}",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", "--workdir", "/tmp", "--env", "HOME=/tmp",
        *proxy_env, "--mount", mount.getvalue().removesuffix("\r\n"), "--mount", "type=volume,target=/var/tmp",
        "--entrypoint", "/opt/bend/bin/bend", image, "/work/" + entry, "-o", _OUTPUT,
    ]
    try:
        command(run, "compile")
        cid = cell._owned_id(cidfile)
        if not cid:
            raise RuntimeError("missing compiler container ID")
        # Only the anonymous output volume survives the compile. Bound the raw, uncompressed tar stream.
        copied = command(["cp", f"{cid}:{_OUTPUT}", "-"], "copy", limit=_MAX_BINARY + 65536)
        if copied.stderr:
            raise RuntimeError(f"Bend copy returned diagnostics: {copied.stderr[:512]!r}")
        binary = _copied_binary(copied.stdout)
        # Don't issue a binding if the daemon hasn't confirmed removal of the container and anonymous volume.
        command(["rm", "--force", "--volumes", cid], "cleanup", limit=1024, until=time.monotonic() + 5)
        return binary
    except BaseException:
        cell._remove_owned(docker, private, env, label, cell._owned_id(cidfile))
        raise


def build_bend(root: Path, manifest: BendManifest, *, revision: str, evidence: bytes, host_record_sha256: str,
               expected_approval: str, image: str, entry: str, timeout_s: float = 120,
               reviewed_profile: FrappeProfile | None = None) -> BendArtifact:
    """Build only a declared IO source of the accepted closure, at the still-current full Git commit.

    Supply approval, evidence-byte and image pins independently from trusted host state.
    Revision identifies the checkout being built; v1 evidence authenticates the bytes of a
    closure, not when it was verified. Use a trusted Docker daemon sharing this host's private
    staging directory. The ordinary build accepts only the reference IO. Only a trusted offline
    runner may pass a profile from load_profile: its byte pin records operator review of delegation,
    not structural proof. The binary limit is 16 MiB. Git staging and bounded cleanup are outside
    the Docker deadline.
    Invalid inputs/artifacts raise ValueError; Docker or compiler failures raise RuntimeError.
    """
    if image != CPU_IMAGE:
        raise ValueError("unapproved Bend CPU image ID")
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not re.fullmatch(r"[0-9a-f]{64}", expected_approval):
        raise ValueError("expected a full commit and an approved SHA256")
    if type(timeout_s) not in (int, float) or not 0 < timeout_s <= sys.float_info.max:
        raise ValueError("timeout must be positive and finite")
    if reviewed_profile is None:
        root = root.resolve(strict=True)
    else:
        from ..lifecycle.bend_state import _directory

        root = _directory(root)
        if not isinstance(reviewed_profile, FrappeProfile):
            raise ValueError("expected an operator-reviewed Frappe profile")
        _require_bound_checkout(root, reviewed_profile.checkout)
    git = shutil.which("git")
    if (not git or not Path(git).is_absolute() or not cell._outside_inputs(Path(git).resolve(), root)
            or (os.name == "nt" and Path(git).suffix.lower() != ".exe")):
        raise ValueError("a trusted Git client outside the candidate is required")

    def require_head():
        if _git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip() != revision:
            raise ValueError("requested revision is not the current HEAD")

    require_head()
    files = (*manifest.approved_files, *manifest.candidate_files)
    _validate_file_set(files)  # Do not use caller-supplied paths as host destinations before validation.
    tmp = Path(tempfile.gettempdir()).resolve()
    if tmp.is_relative_to(root) or any(c in str(tmp) for c in "\r\n"):
        raise ValueError("host staging directory must be outside the candidate")
    with tempfile.TemporaryDirectory(prefix="ontofactory-bend-build-", dir=tmp) as private:
        work = Path(private) / "sources"
        work.mkdir()
        _copy_blobs(root, revision, files, work)
        m = load_manifest(work, manifest.spec.rsplit("/", 1)[0], manifest.item)
        if m != manifest:
            raise ValueError("supplied manifest differs from the selected commit")
        identity = BendIdentity(backend="bend", item=m.item, subject=m.subject, entrypoint=m.entrypoint,
                                approval_sha256=m.approval_digest(work), snapshot_sha256=m.candidate_digest(work),
                                toolchain_sha256=image[7:], required_laws=m.required_laws)
        if identity.approval_sha256 != expected_approval or not accepted_host_laws(
                evidence, expected=identity, host_record_sha256=host_record_sha256):
            raise ValueError("accepted host evidence does not match the approved build inputs")
        # BendManifest v1 flattens roles. Use the validated committed manifest, not just its list of candidates.
        sources = json.loads((work / m.spec / "bend.json").read_bytes())["sources"]
        if entry not in sources:
            raise ValueError("IO entry must be explicitly listed in manifest sources")
        if reviewed_profile is None:
            _require_delegating_entry(work, m, entry)
        else:
            p = reviewed_profile
            if (entry != p.entry or m.item != p.item or m.subject != p.subject or m.entrypoint != p.entrypoint
                    or hashlib.sha256((work / entry).read_bytes()).hexdigest() != p.io_sha256):
                raise ValueError("committed IO does not match the operator-reviewed Frappe profile")
        production = {m.subject, *sources}
        for path in set(files) - production:
            (work / path).unlink()
        if os.name != "nt":
            work.chmod(0o755)
            for path in work.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
        require_head()
        binary = _compile(root, work, image, entry, timeout_s)
        binding = BendBinding(identity.snapshot_sha256, revision, host_record_sha256, image, entry,
                              hashlib.sha256(binary).hexdigest())
    require_head()
    return BendArtifact(binary, binding)
