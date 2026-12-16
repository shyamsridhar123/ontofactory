"""Run the live drills that are due, and stop the factory when one fails.

    python tools/drill_runner.py --repo PATH --probe-issue N

Task Scheduler starts one turn every 30 minutes, 15 minutes after the shift (tools/shift_task.py --probe-issue N). A
turn loads the config of the target repository at PATH and the operator's variables file (config.OPERATOR_ENV). It
holds the shift's lease (lifecycle/shift.py) while its drills run, so no shift starts an agent call during a drill. It
runs each drill that has no line in the drill log within the interval of that drill:

- cell_check.py, once a day, with --model [engine] model. It runs only when [engine] cell is on.
- The intake drill, once a day, on probe issue N. The operator opens that issue in the target repository and closes
  it. The drill puts factory:go on the issue with the operator's own gh sign-in. Then intake.check, with the client
  that the factory uses, must admit the issue with the operator's login allowed. It must also refuse the issue with a
  list that leaves the operator out, and name the operator as the author. A finally block removes the label.
- spoof_check.py, once a week, with --repo [project] github, and then spoof_check.py --cleanup. It runs only when
  [project] github_app is on.

Each drill adds one line to the drill log, LOG, beside the shift log. The line holds the time, the repository, the
drill, pass, fail or skip, and how long the drill held the lease. A drill that fails or cannot start adds its output
to the STOP file (lifecycle/runner.py STOP_FILE). While STOP exists, the shift starts nothing. Only the operator
deletes STOP.

A turn runs no drill while STOP exists, while a shift holds the lease, or while the token file or a cell container of
an agent call exists. Such a turn is not a run, so the next turn tries again. cell_live.py and release_drill.py stay
manual. Exit 1 when a drill failed, else 0.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ontofactory.config import load_config, load_operator_env  # noqa: E402
from ontofactory.engine import claude  # noqa: E402
from ontofactory.engine.github import GitHub  # noqa: E402
from ontofactory.lifecycle import intake, runner, shift  # noqa: E402

LOG = shift.LOG.with_name("drill.log")
TIMEOUT_S = 1800  # a drill that hangs gives the shift's lease back after this time
ADMIT_WAIT_S = 30  # GitHub's issue events can show a label some seconds after the label goes on


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def script(name: str, *args: str) -> tuple[str, str]:
    """Run tools/<name> with this interpreter: ("pass" when it exits 0, else "fail", its output)."""
    try:
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / name), *args], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return "fail", f"{name} could not run: {exc}\n"
    return ("pass" if proc.returncode == 0 else "fail"), proc.stdout + proc.stderr


def cell_check(config, issue: int) -> tuple[str, str]:
    if not config.engine.cell:
        return "skip", "[engine] cell is off"
    return script("cell_check.py", "--model", config.engine.model)  # its default is a fixed deployment


def spoof_check(config, issue: int) -> tuple[str, str]:
    if not config.project.github_app:
        return "skip", "[project] github_app is off"
    result, out = script("spoof_check.py", "--repo", config.project.github)
    # always: the App's own factory-ci check run passes the probe pull request, so an open one can be merged
    cleaned, more = script("spoof_check.py", "--repo", config.project.github, "--cleanup")
    if "the person's token merged the probe" in out:
        out += ("drill_runner: the person's token merged the probe pull request, so spoof-probe.txt is on the "
                "default branch. Revert that commit.\n")
    if cleaned == "fail":
        return "fail", f"{out}{more}drill_runner: --cleanup failed, so the probe pull request can be open\n"
    return result, out


def intake_drill(config, issue: int) -> tuple[str, str]:
    operator = GitHub(config.project.github)  # the operator's own gh sign-in, as a person labels a real issue
    try:
        return _intake(operator, runner._default_github(config), issue)
    finally:
        operator._gh("issue", "edit", str(issue), "--remove-label", intake.GO_LABEL)


def _intake(operator: GitHub, factory: GitHub, issue: int) -> tuple[str, str]:
    login = operator._gh("api", "user", "--jq", ".login").strip()
    state = operator.issue_view(issue).get("state")
    if state != "CLOSED":  # the shift lists open issues only, so it never selects a closed probe issue
        return "fail", f"probe issue {issue} is {state}: close it, as the shift selects open {intake.GO_LABEL} issues"
    operator.issue_add_labels(issue, [intake.GO_LABEL])
    deadline = time.monotonic() + ADMIT_WAIT_S
    while (refused := intake.check(factory, issue, [login])) and time.monotonic() < deadline:
        time.sleep(5)
    if refused:
        return "fail", f"with {login} allowed, intake refused probe issue {issue}: {refused}"
    refused = intake.check(factory, issue, [f"not-{login}"])  # a list that leaves the operator out
    if not (refused or "").lower().startswith(f"opened by {login.lower()},"):
        return "fail", (f"with {login} left out, intake must refuse probe issue {issue} as opened by {login}, "
                        f"but it said: {refused or 'admitted'}")
    return "pass", f"intake admitted probe issue {issue} with {login} allowed and refused it with {login} left out"


DRILLS = {"cell_check": (timedelta(days=1), cell_check), "intake": (timedelta(days=1), intake_drill),
          "spoof_check": (timedelta(days=7), spoof_check)}


def last_runs(repo: Path) -> dict[str, datetime]:
    """The time of the last LOG line of each drill on repo: its last run, or its last skip for a config key."""
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    runs = {}
    for line in lines:
        stamp, _, rest = line.partition(" ")
        for name in DRILLS:
            if rest.startswith(f"{repo.name}: {name} "):
                runs[name] = datetime.fromisoformat(stamp)
    return runs


def note(repo: Path, said: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as log:
        log.write(f"{now()} {repo.name}: {' '.join(said.split())}\n")


def stop(repo: Path, name: str, out: str) -> None:
    """Add the output of a failed drill to STOP, after the text that STOP has. STOP is made when it does not exist."""
    runner.STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    with runner.STOP_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{now()} tools/drill_runner.py: the {name} drill failed on {repo.name}. While this file exists, the "
                f"factory starts nothing. Read the output below, fix the cause, and then delete this file.\n"
                f"{out.rstrip()}\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", required=True, type=Path, help="the target repository's checkout")
    p.add_argument("--probe-issue", required=True, type=int, help="the closed issue that the intake drill labels")
    args = p.parse_args(argv)
    repo = args.repo.resolve()
    load_operator_env()  # the Foundry resource, which cell_check.py reads from its environment only
    config = load_config(repo)
    last, at = last_runs(repo), datetime.now(timezone.utc)
    due = [name for name, (every, _) in DRILLS.items() if name not in last or at - last[name] >= every]
    if not due:
        return 0
    if runner.STOP_FILE.exists():
        note(repo, "no drill runs: STOP is set")
        return 0
    failed = False
    with shift.lease() as held:
        if not held:
            note(repo, "no drill runs: a shift holds the lease")
            return 0
        if claude.CELL_SECRET.exists() or claude.cell_containers():
            note(repo, "no drill runs: an agent call runs, because its token file or a cell container exists")
            return 0
        for name in due:
            if runner.STOP_FILE.exists():  # a drill failed, or a person stopped the factory
                break
            started = time.monotonic()
            try:
                result, out = DRILLS[name][1](config, args.probe_issue)
            except Exception as exc:  # a drill that cannot run to its end has failed
                result, out = "fail", f"the drill stopped: {type(exc).__name__}: {exc}"
            said = out.strip().splitlines()
            note(repo, f"{name} {result} lease {time.monotonic() - started:.0f}s: {said[-1] if said else ''}")
            if result == "fail":
                stop(repo, name, out)
                failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
