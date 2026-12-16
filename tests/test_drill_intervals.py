"""When the drill runner (tools/drill_runner.py, issue #68) runs each drill, and what it reports when a step fails. A
drill runs when its last completed run is older than its interval: 1 day for cell_check.py and the intake drill, and 7
days for spoof_check.py. A line holds the time that its drill ended, so a drill is due 15 minutes, half a turn, before
its interval ends. A turn that runs no drill is no completed run. A drill that failed or could not start is no
completed run, and a skip is a completed run only while the config key stays off.

The world fixture and its fakes come from the gate, tests/test_drill_schedule.py, so no drill, gh, docker or schtasks
command runs."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle import shift as shift_mod
from ontofactory.lifecycle.intake import GO_LABEL
from test_drill_schedule import configure, line, load, log_lines, ran, stop_text, turn, world  # noqa: F401  (fixture)


def runs(world):
    """How many times cell_check.py, the intake drill and spoof_check.py ran. Each intake drill adds one labeled event
    to the probe issue, and each spoof_check.py drill runs the script twice, the second time with --cleanup."""
    labeled = [event for event in world.events if event["event"] == "labeled"]
    return len(ran(world, "cell_check.py")), len(labeled), len(ran(world, "spoof_check.py")) // 2


def age(delta):
    """Move each line of the drill log back in time by delta."""
    log = load("drill_runner.py").LOG
    lines = []
    for text in log.read_text(encoding="utf-8").splitlines():
        stamp, _, rest = text.partition(" ")
        lines.append(f"{(datetime.fromisoformat(stamp) - delta).isoformat(timespec='seconds')} {rest}\n")
    log.write_text("".join(lines), encoding="utf-8")


def test_a_second_turn_in_a_row_runs_no_drill(world):
    turn(world)
    first = log_lines()
    turn(world)
    assert runs(world) == (1, 1, 1)
    assert log_lines() == first


def test_a_turn_that_a_shift_holds_back_is_no_run_so_the_next_free_turn_runs_each_drill(world):
    with shift_mod.lease() as held:
        assert held
        turn(world)
    assert runs(world) == (0, 0, 0)
    turn(world)
    assert runs(world) == (1, 1, 1)


@pytest.mark.parametrize("ago, want", [(timedelta(hours=23, minutes=30), (1, 1, 1)),
                                       (timedelta(hours=23, minutes=50), (2, 2, 1)),
                                       (timedelta(days=8), (2, 2, 2))],
                         ids=["the turn before a day", "a day less 10 minutes", "8 days"])
def test_a_drill_runs_again_when_its_last_pass_is_older_than_its_interval(world, ago, want):
    """23 hours 30 minutes is the turn before the same turn a day later, so no drill is due. At 23 hours 50 minutes,
    the daily drills are due and spoof_check.py is not. At 8 days, each drill is due."""
    turn(world)
    age(ago)
    turn(world)
    assert runs(world) == want


@pytest.mark.parametrize("cell", ["fail", "cannot start"])
def test_a_drill_that_failed_or_could_not_start_runs_again_on_the_first_turn_after_stop_is_deleted(world, cell):
    world.cell = cell
    turn(world)
    runner_mod.STOP_FILE.unlink()  # the operator read the drill's output and deleted STOP
    world.cell = "pass"
    turn(world)
    results = [text.split()[3] for text in log_lines() if " cell_check " in text]
    assert results == ["fail", "pass"]
    assert not runner_mod.STOP_FILE.exists()


def test_a_skip_line_is_a_completed_run_only_while_the_config_key_stays_off(world):
    configure(world.repo, github_app=False)
    turn(world)
    turn(world)  # the key is still off, so the first skip line counts, and no second skip line comes
    assert len([text for text in log_lines() if " spoof_check " in text]) == 1
    assert ran(world, "spoof_check.py") == []
    configure(world.repo, github_app=True)
    turn(world)  # the key is on now, so the skip line counts no more and spoof_check.py runs at once
    assert len(ran(world, "spoof_check.py")) == 2


@pytest.mark.parametrize("case, cause", [("open", "probe issue 7 is OPEN"),
                                         ("issue view fails", "HTTP 502: the fake GitHub is down"),
                                         ("labeled", "intake admitted probe issue 7")])
def test_when_the_label_removal_fails_stop_keeps_the_first_result_and_says_the_label_may_still_be_on(
        world, case, cause):
    """open: the drill fails before it puts the label on. issue view fails: the drill stops on a GhError. labeled:
    the drill passes. In each case, the failed removal makes the drill fail."""
    configure(world.repo, cell=False, github_app=False)
    world.state, world.view_fails = "OPEN" if case == "open" else "CLOSED", case == "issue view fails"
    gh = world.gh

    def no_removal(args, actor, stdin):
        if "--remove-label" in args:
            return 1, f"could not remove the label: '{GO_LABEL}' not found"
        return gh(args, actor, stdin)

    world.gh = no_removal
    turn(world)
    assert "fail" in line("intake").lower()
    assert cause in stop_text()
    assert f"the {GO_LABEL} label may still be on probe issue 7" in stop_text()


def test_each_drill_script_runs_in_utf_8_mode(world, monkeypatch):
    """The drill runner reads the output of a drill as UTF-8. On Windows, a Python whose output is a pipe writes in the
    ANSI code page, and fails on a character outside it, unless UTF-8 mode is on."""
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    turn(world)
    scripts = ran(world, "cell_check.py") + ran(world, "spoof_check.py")
    assert len(scripts) == 3
    assert all(env.get("PYTHONUTF8") == "1" for _, env in scripts)


def test_when_schtasks_cannot_register_the_drill_task_shift_task_says_that_the_shift_task_is_registered(
        world, monkeypatch):
    """shift_task.py registers the shift first, so a failed second schtasks call leaves the shift task registered."""
    monkeypatch.setattr(sys, "executable", "C:/py/python.exe")  # schtasks takes at most 261 characters of command
    handle = world.handle

    def no_drill_task(argv, env, stdin):
        if Path(argv[0]).stem.lower() == "schtasks" and argv[argv.index("/TN") + 1].endswith(" drills"):
            return 1, "", "ERROR: Access is denied.\n"
        return handle(argv, env, stdin)

    world.handle = no_drill_task
    with pytest.raises(SystemExit) as stopped:
        load("shift_task.py").main(["--repo", str(world.repo), "--probe-issue", "7"])
    said = str(stopped.value)
    assert "did not register the task 'ontofactory shift drills'" in said
    assert "The task 'ontofactory shift' is registered" in said
