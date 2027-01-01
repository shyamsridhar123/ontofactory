"""Register the shift with Windows Task Scheduler, to run every 30 minutes while the operator is signed in.

    python tools/shift_task.py --repo PATH [--every MINUTES] [--name NAME] [--probe-issue N]

The task runs `<this interpreter> -m ontofactory shift --repo PATH` under `conhost.exe --headless`, so no console
window opens for it or for the git, gh and docker commands it starts. It runs as the operator, only while they are
signed in, so it has their az, gh and Docker Desktop sign-ins, and Task Scheduler starts no second copy while one
runs. Each pass writes one line to the shift log (lifecycle/shift.py LOG). With [crew] repository set, the shift then
starts the card program as a child process and writes a second line for it, but not while the STOP file exists. The
STOP file (lifecycle/runner.py STOP_FILE) stops the factory; `schtasks /Delete /TN NAME /F` removes the task.

With --probe-issue N, it also registers `tools/drill_runner.py --repo PATH --probe-issue N` as a second task, named
"NAME drills". That task runs every 30 minutes, starting 15 minutes after the shift.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", required=True, type=Path, help="the target repository's checkout")
    p.add_argument("--every", type=int, default=30, help="minutes between passes")
    p.add_argument("--name", default="ontofactory shift")
    p.add_argument("--probe-issue", type=int, help="also register the drill runner, with this closed probe issue")
    args = p.parse_args(argv)
    repo = args.repo.resolve()
    if not (repo / ".ontofactory" / "config.toml").is_file():
        raise SystemExit(f"shift_task: {repo} has no .ontofactory/config.toml")
    tasks = [(args.name, ["/MO", str(args.every)],
              f'conhost.exe --headless "{sys.executable}" -m ontofactory shift --repo "{repo}"')]
    if args.probe_issue is not None:  # the shift starts now, so the drill runner starts 15 minutes from now
        drills = Path(__file__).resolve().with_name("drill_runner.py")
        tasks.append((f"{args.name} drills", ["/MO", "30", "/ST", f"{datetime.now() + timedelta(minutes=15):%H:%M}"],
                      f'conhost.exe --headless "{sys.executable}" "{drills}" --repo "{repo}" '
                      f"--probe-issue {args.probe_issue}"))
    for _, _, run in tasks:
        if len(run) > 261:  # schtasks /TR takes at most 261 characters
            raise SystemExit(f"shift_task: the command is {len(run)} characters, more than schtasks takes (261)")
    for name, schedule, run in tasks:
        try:
            subprocess.run(["schtasks", "/Create", "/TN", name, "/SC", "MINUTE", *schedule, "/TR", run, "/F"],
                           check=True)
        except subprocess.CalledProcessError as exc:  # schtasks printed why
            done = f" The task {args.name!r} is registered." if name != args.name else ""
            raise SystemExit(f"shift_task: schtasks exited {exc.returncode} and did not register the task "
                             f"{name!r}.{done}") from None
    return 0


if __name__ == "__main__":
    sys.exit(main())
