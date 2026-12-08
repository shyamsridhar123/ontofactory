"""Fixed discount smoke protocol. Only two release files cross into the local Linux cell."""
from __future__ import annotations

import os
import tempfile
import time
import uuid
from pathlib import Path

from . import bend_cell as cell
from .bend_app_tests import _mount


_SUCCESS = b"discount-smoke-v1: passed\n"
_DRIVER = r"""
import hashlib, os, runpy, sys
from pathlib import Path

program, adapter = Path("/policy"), Path("/bridge.py")
binary_hash, bridge_hash = sys.argv[1:]
for path, pin in ((program, binary_hash), (adapter, bridge_hash)):
    if hashlib.sha256(path.read_bytes()).hexdigest() != pin or not os.statvfs(path).f_flag & os.ST_RDONLY:
        sys.exit("release mount mismatch")

# Observe the reference bridge's native calls as well as its returned decisions. A Python-only
# implementation is not this interface. This is a runtime observation, not hostile-code attestation.
calls = []
def audit(event, args):
    if event == "subprocess.Popen":
        exe, argv, _, _ = args
        if os.path.samefile(exe, program):
            calls.append(tuple(argv[1:]))
sys.addaudithook(audit)
permit = runpy.run_path(str(adapter))["permit"]
for amount, approved, expected in ((500, False, True), (0, False, True), (999, False, True),
        (1000, False, True), (1001, False, False), (1001, True, True),
        (10000, False, False), (10000, True, True)):
    calls.clear()
    value = permit(amount, approved, executable=program, expected_sha256=binary_hash)
    if value is not expected or calls != [(str(amount), str(int(approved)))]:
        sys.exit("discount decision or native invocation mismatch")
wrong_hash = ("0" if binary_hash[0] != "0" else "1") + binary_hash[1:]
for amount, approved, pin in ((-1, False, binary_hash), (10001, True, binary_hash),
                              (500, 1, binary_hash), (500, False, wrong_hash)):
    calls.clear()
    try:
        permit(amount, approved, executable=program, expected_sha256=pin)
    except ValueError:
        if not calls:
            continue
    sys.exit("invalid discount request accepted")
print("discount-smoke-v1: passed", flush=True)
"""


def run_discount_smoke(repo: Path, folder: Path, image: str, binary_hash: str, bridge_hash: str) -> None:
    """Run on a trusted local Docker engine with a preinstalled credential-free Linux/amd64 image."""
    repo, destination = repo.resolve(strict=True), folder.parent.parent.resolve(strict=True)
    tmp = Path(tempfile.gettempdir()).resolve(strict=True)
    if tmp.is_relative_to(repo) or tmp.is_relative_to(destination):
        raise ValueError("smoke client staging overlaps protected inputs")
    dirs = (Path(s).resolve() for s in os.get_exec_path() if Path(s).is_absolute())
    folders = [p for p in dirs if cell._outside_inputs(p, repo) and not p.is_relative_to(destination)]
    docker = cell._docker_cli(repo, folders)
    if docker is None or docker.is_relative_to(destination):
        raise RuntimeError("trusted local Docker client required for smoke")
    with tempfile.TemporaryDirectory(prefix="ontofactory-smoke-", dir=tmp) as name:
        private = Path(name)
        # Do not follow a remote context, load registry credentials or inherit client proxy settings.
        env = cell.host_env()
        env.update(PATH=os.pathsep.join(map(str, folders)), DOCKER_CONFIG=name,
                   DOCKER_HOST="npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
        until = time.monotonic() + 75
        fmt = '{{.Id}} {{.Os}}/{{.Architecture}}{{if index .Config "Volumes"}} volumes{{end}}'
        meta = cell._capture([str(docker), "image", "inspect", "--format", fmt, image], private, env, until, 512)
        if meta.error or meta.returncode or meta.stderr or meta.stdout.splitlines() != [(image + " linux/amd64").encode()]:
            raise RuntimeError("unavailable or unsupported local Python image")
        cidfile, label = private / "cid", "ontofactory.smoke.owner=" + uuid.uuid4().hex
        argv = [str(docker), "run", "--rm", "--label", label, "--cidfile", str(cidfile),
                "--platform=linux/amd64", "--pull=never", "--network=none", "--read-only",
                "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
                "--log-driver=none", "--no-healthcheck", "--workdir=/tmp",
                "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
                "--mount", _mount(folder / "bridge.py", "/bridge.py"), "--mount", _mount(folder / "policy", "/policy"),
                "--entrypoint=/usr/bin/env", image, "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/tmp",
                "timeout", "-s", "KILL", "50", "python", "-I", "-B", "-S", "-c", _DRIVER, binary_hash, bridge_hash]
        try:
            result = cell._capture(argv, private, env, until, 4096)
            if result.error or not cell._owned_id(cidfile) or result.returncode in (None, 125, 126, 127):
                raise RuntimeError("discount smoke cell failed: " + (result.error or "unavailable"))
        except BaseException:
            cell._remove_owned(docker, private, env, label, cell._owned_id(cidfile))
            raise
        if result.returncode or result.stderr or result.stdout != _SUCCESS:
            raise RuntimeError("deployed discount interface failed smoke")
