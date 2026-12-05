"""The shift: one scheduled pass of the factory, which runs at most one item.

    ontofactory shift --repo PATH

Task Scheduler starts it (tools/shift_task.py registers the task). It starts nothing while the kill switch,
runner.STOP_FILE, exists; without [intake] allow or [engine] day_cap_usd; while another shift holds the lease, an OS
lock on LEASE that ends with its process; or once the day's agent calls cost the day cap. Otherwise it lists the open
factory:go issues, oldest first, and runs the first one an allowed login opened whose item is new, waits at a stage, or
never started its next stage (a run that STOP ended). A failed stage waits for a person, so the shift passes over it.
The intake stage then checks the issue in full, its labeler too (lifecycle/intake.py).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ..config import Config
from . import runner as runner_mod
from .intake import GO_LABEL
from .model import load

LEASE = Path.home() / ".ontofactory" / "shift.lease"
LOG = Path.home() / ".ontofactory" / "shift.log"  # one line per pass, written by `ontofactory shift`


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


def ready(runner, allow: list[str]) -> tuple[str, int | None] | None:
    """(item id, issue number for a new item, else None) of the first ready issue, or None."""
    items = {item.issue_url: item for item in load(runner.record_path).items}
    allowed = {login.lower() for login in allow}
    for issue in sorted(runner.github.issue_list(GO_LABEL), key=lambda i: i["number"]):
        if str((issue.get("author") or {}).get("login", "")).lower() not in allowed:
            continue
        item = items.get(issue["url"])
        if item is None:
            return f"GH-{issue['number']}", issue["number"]
        todo = runner.pending(item)
        if todo and (item.stage(todo[0]) is None or item.stage(todo[0]).status == "waiting"):
            return item.id, None
    return None


def shift(repo: Path, config: Config, make_runner=None) -> str:
    """One pass; returns what it did, in one line."""
    if runner_mod.STOP_FILE.exists():
        return "STOP is set: nothing starts"
    if not config.intake.allow:
        raise ValueError("the shift needs [intake] allow: anyone can open an issue on a public repository")
    if config.engine.day_cap_usd <= 0:
        raise ValueError("the shift needs [engine] day_cap_usd, the most a day's agent calls may cost")
    with lease() as held:
        if not held:
            return "another shift holds the lease: nothing starts"
        runner = (make_runner or runner_mod.Runner)(repo, config)
        spent, cap = runner.day_spent(), config.engine.day_cap_usd
        if spent >= cap:
            return f"today's agent calls cost {spent:.4f} USD, the day cap of {cap:g} USD: nothing starts"
        if (chosen := ready(runner, config.intake.allow)) is None:
            return f"no {GO_LABEL} issue is ready"
        item_id, number = chosen
        item = runner.run(item_id, issue=number)
        todo = runner.pending(item)
        stage = item.stage(todo[0]) if todo else None
        return f"ran {item.id}: " + (f"{todo[0]} {stage.status if stage else 'not started'}" if todo else "done")
