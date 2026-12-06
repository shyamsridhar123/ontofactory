"""Register the shift with Windows Task Scheduler, to run every 30 minutes while the operator is signed in.

    python tools/shift_task.py --repo PATH [--every MINUTES] [--name NAME]

The task runs `<this interpreter> -m ontofactory shift --repo PATH` under `conhost.exe --headless`, so no console
window opens for it or for the git, gh and docker commands it starts. It runs as the operator, only while they are
signed in, so it has their az, gh and Docker Desktop sign-ins, and Task Scheduler starts no second copy while one
runs. Each pass writes one line to the shift log (lifecycle/shift.py LOG). The STOP file (lifecycle/runner.py
STOP_FILE) stops the factory; `schtasks /Delete /TN NAME /F` removes the task.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", required=True, type=Path, help="the target repository's checkout")
    p.add_argument("--every", type=int, default=30, help="minutes between passes")
    p.add_argument("--name", default="ontofactory shift")
    args = p.parse_args(argv)
    repo = args.repo.resolve()
    if not (repo / ".ontofactory" / "config.toml").is_file():
        raise SystemExit(f"shift_task: {repo} has no .ontofactory/config.toml")
    run = f'conhost.exe --headless "{sys.executable}" -m ontofactory shift --repo "{repo}"'
    if len(run) > 261:  # schtasks /TR takes at most 261 characters
        raise SystemExit(f"shift_task: the command is {len(run)} characters, more than schtasks takes (261)")
    subprocess.run(["schtasks", "/Create", "/TN", args.name, "/SC", "MINUTE", "/MO", str(args.every), "/TR", run,
                    "/F"], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
