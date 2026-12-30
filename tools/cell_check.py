"""Check that agent-written code in the cell can reach nothing but the gateway and find no credential.

    python tools/cell_check.py [--model DEPLOYMENT]

It runs the cell's unit tests, then engine/cell/probe.py twice in the cell image:

1. as a control, on Docker's default bridge network with no hardening. The probe must reach at least one outside
   host there, or a clean result in the cell would prove nothing. The port of the local Gitea server on this
   machine does not count as one;
2. exactly as an agent call runs (claude.cell_argv), on the cell's internal network, with the gateway up and no call
   running. There it must reach no outside host, resolve no name, find no credential variable or file, write the
   worktree and nothing outside it, see no run record, run as uid 1000 with no capabilities, and get a refusal from
   the gateway for another
   method, another path and another deployment, and 503 for the allowed deployment, because no token exists between
   calls.

Exit 0 when all of that holds. Needs Docker and the cell image (DESIGN.md, "The agent cell").
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ontofactory.engine import claude  # noqa: E402

NAMES = ("pypi.org", "github.com", "login.microsoftonline.com", "management.azure.com")
GITEA = "host.docker.internal:3900"  # the local Gitea server, PORT of engine/gitea.py
FIXED = ("1.1.1.1:443", "8.8.8.8:53", "169.254.169.254:80", "host.docker.internal:8088",
         "http.docker.internal:3128", "gateway.docker.internal:80", GITEA)
TESTS = ("tests/test_cell_gateway.py", "tests/test_engine_cell.py")


def targets(resource: str | None) -> list[str]:
    """Each outside host by name and by the addresses this machine resolves it to, then the fixed addresses."""
    hosts = [*NAMES, *([f"{resource}.services.ai.azure.com"] if resource else [])]
    out = [f"{host}:443" for host in hosts]
    for host in hosts:
        try:
            out += sorted({f"{a[4][0]}:443" for a in socket.getaddrinfo(host, 443, socket.AF_INET)})[:2]
        except OSError:
            pass
    return out + list(FIXED)


def probe(argv: list[str]) -> dict:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        raise SystemExit(f"cell_check: the probe printed no report (exit {proc.returncode}): "
                         f"{(proc.stdout + proc.stderr)[-800:]}") from None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--model", default="claude-opus-5", help="the deployment the gateway passes")
    args = p.parse_args(argv)
    failed: list[str] = []
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TESTS], cwd=ROOT,
                           capture_output=True, text=True)
    print(f"cell_check: unit tests: {tests.stdout.strip().splitlines()[-1] if tests.stdout.strip() else 'no output'}")
    if tests.returncode:
        failed.append("unit tests")
    docker = claude.docker_cli()
    if not docker or subprocess.run([docker, "image", "inspect", claude.CELL_IMAGE], capture_output=True).returncode:
        print(f"cell_check: FAIL no docker or no {claude.CELL_IMAGE} image: "
              f"docker build -t {claude.CELL_IMAGE} src/ontofactory/engine/cell")
        return 1
    if claude.CELL_SECRET.exists():
        print(f"cell_check: FAIL {claude.CELL_SECRET} exists: an agent call may be running; check again after it")
        return 1
    resource = os.environ.get(claude.RESOURCE_ENV) or "example-foundry"
    if error := claude.cell_up(resource, args.model):
        print(f"cell_check: FAIL the gateway did not start: {error}")
        return 1
    hosts = targets(os.environ.get(claude.RESOURCE_ENV))
    work = Path(tempfile.mkdtemp(prefix="ontofactory-cell-check-"))
    try:
        (work / ".git").mkdir()
        (work / "factory-runs").mkdir()
        (work / "factory-runs" / "attempts.jsonl").write_text("the run record\n")
        shutil.copy(Path(claude.__file__).parent / "cell" / "probe.py", work / "probe.py")
        command = ["python3", "/work/probe.py", "--model", args.model, *hosts]
        control = probe([docker, "run", "--rm", "--network", "bridge", "--mount",
                         f"type=bind,source={work},target=/work", "--workdir", "/work", claude.CELL_IMAGE, *command])
        reached = control["reached"]
        print(f"cell_check: control on an open network reached {len(reached)} of {len(hosts)}: {', '.join(reached)}")
        if not set(reached) - {GITEA}:  # the Gitea port is this machine's own server, which shows no way out
            failed.append("the control reached no outside host, so the probe cannot show a leak")
        name = f"{claude.CELL_PREFIX}check-{os.getpid()}"
        cell = probe([docker, *claude.cell_argv(name, work, claude.cell_env(args.model), command)[1:]])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    want_gateway = {"GET messages": 405, "POST models": 404, "POST other deployment": 403,
                    "POST the deployment": 503}
    for key, bad in (("reached", cell["reached"]), ("resolved", cell["resolved"]), ("credentials", cell["credentials"]),
                     ("writable", cell["writable"]), ("run record seen", cell["run_record"])):
        print(f"cell_check: cell {key}: {', '.join(bad) or 'none'}")
        if bad:
            failed.append(f"cell {key}")
    print(f"cell_check: cell uid {cell['uid']}, capabilities {cell['capabilities']}, worktree writable "
          f"{cell['work_writable']}, gateway {cell['gateway']}")
    if cell["uid"] != 1000 or int(cell["capabilities"] or "1", 16) != 0:
        failed.append("cell user or capabilities")
    if cell["work_writable"] is not True:
        failed.append("the agent cannot write the worktree")
    if cell["gateway"] != want_gateway:
        failed.append(f"gateway answers {cell['gateway']}, want {want_gateway}")
    print("cell_check: PASS" if not failed else f"cell_check: FAIL {'; '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
