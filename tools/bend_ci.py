"""Factory-only Linux regression. Run `acquire` on a clean runner or `verify` with cached inputs."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

# No package installation, editable environment, or example modules on sys.path.
TOOLS = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOLS), str(TOOLS.parent / "src")]
import bend_image as image
from ontofactory.pdd import bend_cell as cell
from ontofactory.pdd.bend import _git, check_bend
from ontofactory.pdd.bend_build import _compile
from ontofactory.pdd.bend_evidence import BendOutcome
from ontofactory.pdd.bend_manifest import load_manifest


ASSETS = {
    image.BUN: f"https://github.com/oven-sh/bun/releases/download/bun-v1.4.0/{image.BUN}",
    image.LEAN: f"https://github.com/leanprover/lean4/releases/download/v4.34.0/{image.LEAN}",
}
# Native approval digest of the manifest, intent and laws at 39092cd, NOT computed from the PR.
REFERENCE_SPEC = "eae8cd76210fe8e6c8fd48d9e7a2e3bb29fa76ad07f746db84d4d3351e75eaed"
LAWS = ("approved_allowed", "unapproved_limit")


def acquire(docker: str) -> None:
    cache = image.CACHE
    if cache.resolve() != cache or cache.exists():
        raise ValueError("acquire needs a new, unlinked cache; use verify with existing inputs")
    cache.mkdir(parents=True)
    repo = cache / "upstream"
    git = image.executable("git")
    image.run([git, "init", "--bare", str(repo)])
    image.run([git, "-C", str(repo), "-c", "credential.helper=", "fetch", "--depth=1", "--no-tags",
               "--no-recurse-submodules", "https://github.com/bendlang/bend.git", image.UPSTREAM],
              env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"})
    if _git(repo, "rev-parse", "FETCH_HEAD^{commit}").decode().strip() != image.UPSTREAM:
        raise ValueError("wrong upstream Bend commit")
    downloads = cache / "downloads"
    downloads.mkdir()
    for name, digest in image.ARCHIVES.items():
        dest = downloads / name
        image.run([image.executable("curl"), "--disable", "--proto", "=https", "--proto-redir", "=https",
                   "--fail", "--location", "--silent", "--show-error", "--retry", "3",
                   "--output", str(dest), ASSETS[name]])
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError(f"SHA256 mismatch: {name}")
    for base in image.BASES:
        image.run([docker, "pull", "--platform=linux/amd64", base])


def check_reference_spec(root: Path):
    m = load_manifest(root, "specs", "SALE")
    if m.approval_digest(root) != REFERENCE_SPEC or m.required_laws != LAWS:
        raise ValueError("reference spec changed; review its requirements before changing the regression pin")
    return m


def threshold_mutant(source: bytes) -> bytes:
    marker = b"U32.is_le(basis_points, 1000)"
    if source.count(marker) != 1:
        raise ValueError("cannot identify the reference threshold for the negative control")
    return source.replace(marker, b"U32.is_lt(basis_points, 1000)")


def check_mutant(work: Path, ref: str) -> None:
    subject = work / "app/policy.bend"
    subject.write_bytes(threshold_mutant(subject.read_bytes()))
    inspect = cell.run_bend_cell(work, ref, "inspect")
    inventory = b'{"version":1,"laws":["approved_allowed","unapproved_limit"]}\n'
    if inspect != cell.CellResult(0, inventory, b"", None):
        raise RuntimeError(f"mutant must still pass inspection: {inspect!r}")
    verdict = cell.run_bend_cell(work, ref, "verdict")
    if (verdict.error or verdict.returncode != 1 or verdict.stdout
            or not verdict.stderr.startswith(b"SOME PROOFS FAIL\nError:\n- expected : {Cmp.is_lt(")
            or b"\n- observed : {Cmp.is_le(" not in verdict.stderr
            or b"\nLocation: Laws.unapproved_limit\n" not in verdict.stderr):
        raise RuntimeError(f"expected a proof failure on the changed threshold: {verdict!r}")


def run_binary(docker: str, ref: str, program: Path) -> None:
    # Mount only the compiler output. The host compares exact results and never executes the ELF.
    mount = io.StringIO(newline="")
    csv.writer(mount).writerow(("type=bind", f"source={program}", "target=/policy", "readonly",
                                "bind-recursive=disabled"))
    env = cell.host_env()
    env.update((k, os.environ[k]) for k in cell._CLIENT_SETTINGS if k in os.environ)
    cases = (("999", "0", b"allow\n"), ("1000", "0", b"allow\n"), ("1001", "0", b"deny\n"),
             ("1001", "1", b"allow\n"), ("10000", "1", b"allow\n"), ("10001", "1", b"invalid\n"))
    for amount, approved, expected in cases:
        owner = uuid.uuid4().hex
        label, cid = "ontofactory.bend-ci.owner=" + owner, program.parent / (owner + ".cid")
        args = [docker, "run", "--rm", "--label", label, "--cidfile", str(cid), "--platform=linux/amd64",
                "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--no-healthcheck",
                "--security-opt=no-new-privileges", "--user=65534:65534", "--pids-limit=64", "--memory=256m",
                "--memory-swap=256m", "--cpus=1", "--log-driver=none", *image.no_proxies("--env"),
                "--mount", mount.getvalue().rstrip("\r\n"), "--entrypoint=/policy", ref, "--RTS", amount, approved]
        try:
            actual = cell._capture(args, program.parent, env, time.monotonic() + 30, 4096)
            if not cell._owned_id(cid) or actual != cell.CellResult(0, expected, b"", None):
                raise RuntimeError(f"compiled policy({amount}, {approved}): expected {expected!r}, got {actual!r}")
        except BaseException:
            cell._remove_owned(Path(docker), program.parent, env, label, cell._owned_id(cid))
            raise


def verify(docker: str) -> None:
    # Never substitute a prebuilt local tag, release CPU_IMAGE, or registry image for this build.
    ref = image.build(docker)
    image.verify(docker, ref)
    root = image.ROOT / "examples/bend_discount"
    rev = _git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    m = check_reference_spec(root)
    with tempfile.TemporaryDirectory(prefix="bend-ci-") as directory:
        private = Path(directory).resolve()
        if private.is_relative_to(image.ROOT):
            raise ValueError("private staging must be outside the factory checkout")
        control = private / "control"

        def capture_inputs(snapshot, image_id, action):
            # Keep the verifier's committed input bytes for the negative control and compiler.
            if action == "inspect":
                shutil.copytree(snapshot, control)
            return cell.run_bend_cell(snapshot, image_id, action)

        green = check_bend(root, m, revision=rev, expected_approval=REFERENCE_SPEC, image=ref, cell=capture_inputs)
        if green.evidence.outcome != BendOutcome.KERNEL_ACCEPTED or green.evidence.accepted_laws != LAWS:
            raise RuntimeError(f"reference proof did not pass: {green.diagnostics!r}")
        # Compile production only, never the mutant or the proof. Leave the release compiler pin alone.
        sources = private / "sources"
        shutil.copytree(control / "app", sources / "app")
        check_mutant(control, ref)
        binary = _compile(root, sources, ref, "app/main.bend", 120)
        program = private / "policy"
        program.write_bytes(binary)
        program.chmod(0o755)
        run_binary(docker, ref, program)
        print(f"factory regression passed: commit={rev} image={ref} laws={','.join(LAWS)} "
              f"threshold_mutant=rejected native_cases=6 elf_sha256={hashlib.sha256(binary).hexdigest()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("acquire", "verify"))
    args = parser.parse_args()
    try:
        (acquire if args.command == "acquire" else verify)(image.executable("docker"))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        parser.exit(1, f"bend CI: {err}\n")


if __name__ == "__main__":
    main()
