"""Build and smoke-test the isolated Linux/amd64 Bend verifier, without downloading its inputs."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CELL = ROOT / "src/ontofactory/engine/cell"
CACHE = ROOT / ".tools/bend-eval"
UPSTREAM = "7ac3ae514b9b3f7caf9ba579e3a3fab012072554"
BUN = "bun-linux-x64.zip"
LEAN = "lean-4.34.0-linux.tar.zst"
ARCHIVES = {
    BUN: "2d03fb5fb83ac8b567aca0a281b2ce1a1a19d488f56c2968d88c3f25e92fe452",
    LEAN: "caaa98356098c85dc0fcbbd28e1ec66f39eb6551829972b752ff20e1286b646b",
}
BASES = (
    "python:3.14-slim-bookworm@sha256:59f6892d5620527923071f2ae8c374f90a9208728b70ff6e72e80d75ae2dc8ff",
    "golang:1.26-bookworm@sha256:d9c68c2c51161e12fd77e4c6320687c9cd86e1af1e3ad6e6cd63ff970641453c",
)
SOURCES = ("LICENSE", "bend2/main.ts", "bend2/bend.ts", "bend2/comp.ts", "bend2/safe.ts",
           "bend2/bendtt.lean", "bend2/base.bend")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")


def run(args, **kwargs):
    return subprocess.run(args, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          check=True, **kwargs)


def executable(name: str) -> str:
    # Windows may still interpret a batch file via cmd.exe even with shell=False.
    found = shutil.which(name + ".exe" if os.name == "nt" else name)
    if (not found or not os.path.isabs(found) or Path(found).resolve().is_relative_to(ROOT)
            or (os.name == "nt" and Path(found).suffix.lower() != ".exe")):
        raise ValueError(f"{name} must be available at an absolute path outside the checkout")
    return found


def stage_sources(repo: Path, dest: Path) -> None:
    # GIT_ALLOW_PROTOCOL is also enforced by older Git versions that do not
    # recognize --no-lazy-fetch. This build has no reason to use any transport.
    git = [executable("git"), "--no-replace-objects", "-C", str(repo)]
    local_env = {**os.environ, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
    # Read raw blobs, not checkout files, git archive filters, smudge filters, or replacement objects.
    effects = run([*git, "ls-tree", "--name-only", f"{UPSTREAM}:bend2/effs"], capture_output=True, env=local_env)
    names = effects.stdout.decode("ascii").splitlines()
    if not names or not all(re.fullmatch(r"[a-z0-9_]+\.(c|js)", name) for name in names):
        raise ValueError("unexpected upstream effect file inventory")
    for name in (*SOURCES, *("bend2/effs/" + n for n in names)):
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(run([*git, "cat-file", "blob", f"{UPSTREAM}:{name}"],
                               stdout=subprocess.PIPE, env=local_env).stdout)


def copy_checked(source: Path, dest: Path, expected: str) -> None:
    shutil.copyfile(source, dest)
    with dest.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA256 mismatch: {source.name}")


def no_proxies(option: str) -> list[str]:
    # Docker can otherwise inject the user's proxy URLs from its client configuration.
    return [arg for var in PROXIES for key in (var, var.lower()) for arg in (option, key + "=")]


def build(docker: str) -> str:
    for ref in BASES:
        run([docker, "image", "inspect", ref], stdout=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory(prefix="image-", dir=CACHE) as tmp:
        ctx = Path(tmp) / "context"
        ctx.mkdir()
        shutil.copyfile(CELL / "bend.Dockerfile", ctx / "Dockerfile")
        # This is factory-owned source, not a file from the upstream tree or a candidate.
        inspector = ctx / "bend_inspect.ts"
        shutil.copyfile(CELL / inspector.name, inspector)
        print(f"Inspector source SHA256: {hashlib.sha256(inspector.read_bytes()).hexdigest()}", file=sys.stderr)
        stage_sources(CACHE / "upstream", ctx)
        for name, digest in ARCHIVES.items():
            copy_checked(CACHE / "downloads" / name, ctx / name, digest)
        iid = Path(tmp) / "image.id"
        run([docker, "build", "--platform=linux/amd64", "--network=none", "--pull=false",
             "--load", "--provenance=false", "--progress=plain", "--build-arg", "SOURCE_DATE_EPOCH=0",
             *no_proxies("--build-arg"), "--iidfile", str(iid), str(ctx)], stdout=sys.stderr)
        ref = iid.read_text("ascii").strip()
        if not IMAGE_ID.fullmatch(ref):
            raise ValueError("Docker did not return an immutable image ID")
        return ref


# Stdin is the only input to these probes. No host files, Docker socket, variables or credentials.
SMOKE = r'''
import hashlib, json, os, subprocess
from pathlib import Path

bin = Path("/opt/bend/bin")
def check(args, expected):
    p = subprocess.run(args, capture_output=True, timeout=90)
    if (p.returncode, p.stdout, p.stderr) != (0, expected, b""):
        raise SystemExit(f"{args}: exit {p.returncode}, stdout={p.stdout!r}, stderr={p.stderr!r}")

assert os.geteuid() == 65532 and os.environ["BENDTT"] == str(bin / "bendtt")
assert os.environ["BEND_NO_TELEMETRY"] == "1"
Path("bunfig.toml").write_text('preload = ["./preload.js"]\n')
Path("preload.js").write_text('throw new Error("project preload ran");\n')
Path(".env").write_text("TMPDIR=/nonexistent/tmp\n")
check([bin/"bend", "version"], b"bend 2.0.40\n")
Path("policy.bend").write_text("import Base\n\ndef permit(manager: Bool) -> Bool:\n  manager\n")
Path("LAWS.bend").write_text("import Base\nimport ./policy.bend as P\n\nlaw identity:\n"
                             "  for x: Bool\n  {P.permit(x) == x : Bool}\n")
Path("PROOF.bend").write_text("import Base\nimport ./LAWS.bend as Laws\n\ndef Laws.identity(x):\n  {==}\n")
Path("CHECK.bend").write_text("import ./LAWS.bend as Laws\nimport ./PROOF.bend as Proof\n")
Path("verify-input.json").write_text(json.dumps(dict(laws="LAWS.bend", proof="PROOF.bend", subject="policy.bend",
    entrypoint="permit", required=["identity"], allowed=["LAWS.bend","PROOF.bend","policy.bend"], lawHelpers=[])))
check([bin/"inspect", "/work/verify-input.json"], b'{"version":1,"laws":["identity"]}\n')
os.environ["BENDTT"] = "/nonexistent/not-the-kernel"
check([bin/"bend", "/work/CHECK.bend", "--verdict"], b"ALL PROOFS CHECK\n")
print("inspect: identity; --verdict: exit 0, stdout='ALL PROOFS CHECK\\n', stderr empty", flush=True)
Path("policy.bend").write_text("import Base\n\ndef permit(manager: Bool) -> Bool:\n  False{}\n")
p = subprocess.run([bin/"bend", "/work/CHECK.bend", "--verdict"], capture_output=True, timeout=90)
if p.returncode != 1 or p.stdout or not p.stderr.startswith(b"SOME PROOFS FAIL\n"):
    raise SystemExit(f"false law: exit {p.returncode}, stdout={p.stdout!r}, stderr={p.stderr!r}")
print("false law: exit 1, empty stdout; stderr:", p.stderr.decode().splitlines()[:2])
for name in ("bend", "inspect", "bendtt"):
    with (bin/name).open("rb") as f:
        print(hashlib.file_digest(f, "sha256").hexdigest(), bin/name)
'''

CPU_SMOKE = r'''
import subprocess
from pathlib import Path
Path("cpu.bend").write_text("import Base\n\ndef main() -> IO(Unit):\n  IO.print(U32.show(42))\n")
subprocess.run(["/opt/bend/bin/bend", "/work/cpu.bend", "-o", "/work/cpu"], check=True, timeout=90)
with Path("cpu").open("rb") as f:
    elf = f.read(20)
if elf[:6] != b"\x7fELF\x02\x01" or int.from_bytes(elf[18:20], "little") != 62:
    raise SystemExit("native CPU output is not an x86-64 ELF")
p = subprocess.run(["/work/cpu"], capture_output=True, timeout=30)
if (p.returncode, p.stdout, p.stderr) != (0, b"42\n", b""):
    raise SystemExit(f"native CPU executable: exit {p.returncode}, stdout={p.stdout!r}, stderr={p.stderr!r}")
print("native x86-64 ELF: 42")
'''


def verify(docker: str, ref: str) -> None:
    if not IMAGE_ID.fullmatch(ref):
        raise ValueError("verify requires a full immutable sha256: image ID")
    meta = run([docker, "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", ref], capture_output=True)
    if meta.stdout.decode().strip() != "linux/amd64":
        raise ValueError("image is not linux/amd64")
    for probe, work_exec in ((SMOKE, "noexec"), (CPU_SMOKE, "exec")):
        run([docker, "run", "--rm", "-i", "--pull=never", "--platform=linux/amd64", "--network=none",
             "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65532:65532",
             "--pids-limit=128", "--memory=1g", "--cpus=2",
             "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777",
             f"--tmpfs=/work:rw,{work_exec},nosuid,nodev,size=32m,uid=65532,gid=65532,mode=0700",
             *no_proxies("--env"), "--entrypoint=/usr/local/bin/python3", ref, "-I", "-"],
            input=probe.encode(), stdout=sys.stderr)


def main() -> int:
    help_text = f"""One-time trusted acquisition (from the repo root):
  git clone --no-checkout https://github.com/bendlang/bend.git .tools/bend-eval/upstream
  The clone must contain commit {UPSTREAM}; a checkout is not needed.
  Save these exact release assets under .tools/bend-eval/downloads/:
    https://github.com/oven-sh/bun/releases/download/bun-v1.4.0/{BUN}
      SHA256 {ARCHIVES[BUN]}
    https://github.com/leanprover/lean4/releases/download/v4.34.0/{LEAN}
      SHA256 {ARCHIVES[LEAN]}
  docker pull --platform=linux/amd64 {BASES[0]}
  docker pull --platform=linux/amd64 {BASES[1]}

BuildKit's local Docker driver is required. Reuse these cached inputs for every build.
The default build smoke-tests the local image and prints only its immutable ID to stdout.
Repeat the isolated probes with: python tools/bend_image.py verify sha256:<64 hex digits>
"""
    parser = argparse.ArgumentParser(description=__doc__, epilog=help_text, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("build", "verify"), nargs="?", default="build")
    parser.add_argument("image_id", nargs="?")
    args = parser.parse_args()
    if (args.command == "verify") != bool(args.image_id):
        parser.error("only verify takes a required image ID")
    try:
        docker = executable("docker")
        ref = args.image_id or build(docker)
        print(f"Checking {ref}", file=sys.stderr, flush=True)
        verify(docker, ref)
        print(ref)
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        parser.exit(1, f"bend_image: {err}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
