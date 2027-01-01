"""The shift: one scheduled pass of the factory, which moves at most one item on.

    ontofactory shift --repo PATH

Task Scheduler starts it (tools/shift_task.py registers the task). It starts no item while the kill switch,
runner.STOP_FILE, exists; without [intake] allow or [engine] day_cap_usd, or in cell mode without [engine]
usd_per_mtok; while another shift holds the lease, an OS lock on LEASE that ends with its process; or once the day's
agent calls cost the day cap. Otherwise it runs the first ready item. Merged items come first, from the run record: the
merge's `Closes <issue>` closed their issue, so the issue list no longer shows them. Then come the open factory:go
issues, oldest first, that an allowed login opened, whose item is new, waits at a stage, or never started its next
stage (a run that STOP ended). A failed stage waits for a person, so the shift passes over it. An item that waits for a
person at decide or approve is run to check it again, and when that run ran no other stage and the item still waits
there, the shift goes on to the next ready item in the same pass. While the clone has uncommitted changes to tracked
files, such as a person's answers to decision cards or what an agent left when its stage failed, only the item of the
branch checked out runs, so the shift may run no item until a person commits or undoes them. The intake stage then
checks the issue in full, its labeler too (lifecycle/intake.py).

With [crew] repository set, `ontofactory shift` starts the card program, `ontofactory crew`, as a child process after
each pass: crew(). It does so after a pass that started no item and after a pass that failed too, and not while STOP
exists. The card program runs in its own process: a shift loads neither it (lifecycle/crew.py) nor the client of the
local Gitea server (engine/gitea.py).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ..config import Config
from . import runner as runner_mod
from .intake import GO_LABEL
from .model import Item, load

LEASE = Path.home() / ".ontofactory" / "shift.lease"
# `ontofactory shift` writes it: one line for each pass, and a second line for the card program (cli.cmd_shift)
LOG = Path.home() / ".ontofactory" / "shift.log"
PERSON = ("decide", "approve")  # the stages that wait for a person (lifecycle/runner.py)
# -P: the working folder of a shift can be the target checkout, where an agent writes files, so it stays off the path
CREW = ("-P", "-m", "ontofactory", "crew")
CREW_LIMIT_S = 120  # the shift kills the card program at this time, and its leases end with it


@contextmanager
def lease() -> Iterator[bool]:
    """True while this process holds the lease; False when another holder has it."""
    LEASE.parent.mkdir(parents=True, exist_ok=True)
    with open(LEASE, "a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            if os.name == "nt":  # Windows may release a closed file's lock late
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def ready(runner, allow: list[str]) -> Iterator[tuple[str, int | None, str | None]]:
    """Each item the shift may run, in the order it takes them: (item id, issue number for a new item else None, the
    stage at which the item waits for a person else None)."""
    items = load(runner.record_path).items
    for item in items:
        if item.done("merge") and _resumes(runner, item):
            yield item.id, None, None  # deploy and smoke never wait for a person
    by_url, allowed = {item.issue_url: item for item in items}, {login.lower() for login in allow}
    for issue in sorted(runner.github.issue_list(GO_LABEL), key=lambda i: i["number"]):
        if str((issue.get("author") or {}).get("login", "")).lower() not in allowed:
            continue
        item = by_url.get(issue["url"])
        if item is None:
            yield f"GH-{issue['number']}", issue["number"], None
        elif not item.done("merge") and _resumes(runner, item):
            yield item.id, None, _waits_for_a_person(runner, item)


def _resumes(runner, item: Item) -> str | None:
    """The stage a run of item starts at, when that stage never started or waits; None when nothing is left to run or
    the next stage failed or runs."""
    todo = runner.pending(item)
    stage = item.stage(todo[0]) if todo else None
    return todo[0] if todo and (stage is None or stage.status == "waiting") else None


def _waits_for_a_person(runner, item: Item) -> str | None:
    at = _resumes(runner, item)
    return at if at in PERSON and item.stage(at) is not None else None


def _stages(item: Item, person: str) -> list:
    """The item's stages as a run leaves them. A run that checks the person stage again rewrites its times and
    evidence, so that stage counts by status only."""
    return [(stage.name, stage.status) if stage.name == person else stage for stage in item.stages]


def shift(repo: Path, config: Config, make_runner=None) -> str:
    """One pass; returns what it did, in one line."""
    if runner_mod.STOP_FILE.exists():
        return "STOP is set: nothing starts"
    if not config.intake.allow:
        raise ValueError("the shift needs [intake] allow: anyone can open an issue on a public repository")
    if config.engine.day_cap_usd <= 0:
        raise ValueError("the shift needs [engine] day_cap_usd, the most a day's agent calls may cost")
    if config.engine.cell and not config.engine.usd_per_mtok:
        raise ValueError("the shift needs [engine] usd_per_mtok in cell mode: the model gateway meters every model "
                         "call at these prices, and the day cap counts what it metered")
    with lease() as held:
        if not held:
            return "another shift holds the lease: nothing starts"
        runner = (make_runner or runner_mod.Runner)(repo, config)
        spent, cap = runner.day_spent(), config.engine.day_cap_usd
        if spent >= cap:
            return f"today's agent calls cost {spent:.4f} USD, the day cap of {cap:g} USD: nothing starts"
        dirty = runner.dirty_branch()  # a person's uncommitted edits, such as answers to decision cards
        waiting, said = [], f"no {GO_LABEL} issue is ready"
        for item_id, number, person in ready(runner, config.intake.allow):
            if dirty and dirty != f"factory/{item_id}":  # its checkout would fail on the edits or take them along
                said = (f"{dirty} has uncommitted changes: no item on another branch runs until a person commits or "
                        "undoes them")
                continue
            before = _stages(load(runner.record_path).item(item_id), person) if person else None
            item = runner.run(item_id, issue=number)
            if person and _stages(item, person) == before:  # no other stage ran and it still waits: the next item
                waiting.append(f"{item.id} at {person}")
                continue
            todo = runner.pending(item)
            stage = item.stage(todo[0]) if todo else None
            said = f"ran {item.id}: " + (f"{todo[0]} {stage.status if stage else 'not started'}" if todo else "done")
            break
        return (f"still waiting for a person: {', '.join(waiting)}; " if waiting else "") + said


def crew(repo: Path) -> str | None:
    """Run the card program on repo as a child process, wait for it up to CREW_LIMIT_S, and return what it said, in
    one line; None, with no start, while STOP exists. The line is the last line of the child's output that is not
    empty, read from the last 65,536 bytes of it, with each run of white space as one space and cut to 500
    characters. The read goes through the open file that the child wrote to, so the line can be cut, mixed or lost
    while a process that the child started still writes to the output. When what the function read holds no line
    that is not empty, also after a lost line, it returns `exit code <n>, no output`. A child that runs to the limit
    is killed, and the line names the limit."""
    if runner_mod.STOP_FILE.exists():
        return None
    with tempfile.TemporaryFile() as out:  # a file, not a pipe: a process that the child started can hold a pipe open
        proc = subprocess.Popen([sys.executable, *CREW, "--repo", str(repo)], env={**os.environ, "PYTHONUTF8": "1"},
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            code = proc.wait(timeout=CREW_LIMIT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return f"ended at its limit of {CREW_LIMIT_S} s"
        out.seek(max(0, out.seek(0, os.SEEK_END) - 65536))
        lines = [" ".join(line.split()) for line in out.read(65536).decode("utf-8", "replace").splitlines()]
    said = [line for line in lines if line]
    return said[-1][:500] if said else f"exit code {code}, no output"
