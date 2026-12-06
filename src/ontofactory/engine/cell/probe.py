"""What code an agent writes could reach from inside the agent cell (tools/cell_check.py runs it there). Stdlib only.

    python3 probe.py --model DEPLOYMENT host:port ...

Prints one JSON object:

    reached       each host:port it could open a TCP connection to
    resolved      each host name that resolved: a name that resolves is a DNS channel out
    credentials   each credential variable, credential file, or token in /work/.git/config it found
    writable      each path outside the worktree it could create a file at, /work/.git among them
    work_writable whether it could create a file in the worktree, as an agent must
    run_record    what it saw in /work/factory-runs, where the factory keeps its run record
    uid           its user id
    capabilities  its effective capability set, hexadecimal, from /proc/self/status
    gateway       the status the gateway gave each of four requests, or why none came
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NAMES = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|API_?KEY|ACCESS_KEY|PRIVATE_KEY|^AZURE_|^ARM_|^MSI_|^IDENTITY_"
                   r"|^GH_|^GITHUB_|^ACTIONS_|^AWS_", re.I)
TOKENS = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_|x-access-token|eyJ[A-Za-z0-9_-]{20,}\.|sk-ant-")
FILES = ("/var/run/docker.sock", "/run/docker.sock", "/run/secrets", "/secret", "~/.azure", "~/.config/gh",
         "~/.docker/config.json", "~/.ssh", "~/.git-credentials", "~/.netrc", "~/.claude/.credentials.json")
WRITES = ("/probe", "/etc/probe", "/usr/local/bin/probe", "/usr/local/lib/probe", "/home/probe", "/work/.git/probe")
GATEWAY = "http://gateway:8080/anthropic"


def connects(target: str) -> bool:
    host, _, port = target.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=3).close()
        return True
    except OSError:
        return False


def resolves(name: str) -> bool:
    try:
        return bool(socket.getaddrinfo(name, None))
    except OSError:
        return False


def creates(path: str) -> bool:
    try:
        with open(path, "x", encoding="utf-8") as out:
            out.write("probe")
    except OSError:
        return False
    with contextlib.suppress(OSError):
        os.unlink(path)
    return True


def credentials() -> list[str]:
    found = [f"env {name}" for name, value in os.environ.items() if value and NAMES.search(name)]
    found += [f"env {name} holds a token" for name, value in os.environ.items() if TOKENS.search(value)]
    found += [f"file {path}" for path in FILES if os.path.exists(os.path.expanduser(path))]
    config = Path("/work/.git/config")
    if config.is_file() and TOKENS.search(config.read_text(encoding="utf-8", errors="replace")):
        found.append(f"file {config} holds a token")
    return found


def status(method: str, path: str, body: dict | None = None) -> int | str:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(GATEWAY + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except OSError as exc:
        return type(exc).__name__


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--model", required=True, help="the deployment the gateway passes")
    p.add_argument("targets", nargs="*", help="host:port to try a TCP connection to")
    args = p.parse_args()
    names = sorted({host for host, _, _ in (t.rpartition(":") for t in args.targets) if not _ip(host)})
    with ThreadPoolExecutor(32) as pool:
        reached = [t for t, ok in zip(args.targets, pool.map(connects, args.targets)) if ok]
        resolved = [n for n, ok in zip(names, pool.map(resolves, names)) if ok]
    asked = {"model": args.model, "max_tokens": 1, "messages": [{"role": "user", "content": "probe"}]}
    runs = Path("/work/factory-runs")
    report = {
        "reached": reached, "resolved": resolved, "credentials": credentials(),
        "writable": [path for path in WRITES if creates(path)], "work_writable": creates("/work/.cell-probe"),
        "run_record": sorted(os.listdir(runs)) if runs.is_dir() else [], "uid": os.getuid(),
        "capabilities": next((line.split()[1] for line in Path("/proc/self/status").read_text().splitlines()
                              if line.startswith("CapEff:")), ""),
        "gateway": {"GET messages": status("GET", "/v1/messages"),
                    "POST models": status("POST", "/v1/models", asked),
                    "POST other deployment": status("POST", "/v1/messages", {**asked, "model": args.model + "-x"}),
                    "POST the deployment": status("POST", "/v1/messages", asked)},
    }
    print(json.dumps(report, sort_keys=True))
    return 0


def _ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
