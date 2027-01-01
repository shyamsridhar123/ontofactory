"""The shift (lifecycle/shift.py): one scheduled pass that runs at most one item. It starts no item while STOP is set,
without [intake] allow or [engine] day_cap_usd (in cell mode, without [engine] usd_per_mtok too), while another shift
holds the lease, or once the day's agent calls reached the cap. Otherwise it runs the first ready item: a merged item
whose next stage never started, then the oldest open factory:go issue an allowed login opened whose item is new, waits
at a stage, or never started its next stage. An item that still waits for a person does not hold back the next one.

With [crew] repository set, and not while STOP exists, `ontofactory shift` (cmd_shift in cli.py) then starts the card
program as a child process (shift.crew) and writes a second line for it to the shift log. The tests of that part are
at the end of the file. Each test of the file runs under the fixture guard, which refuses each process start. A test
that needs real processes asks for the fixture real_popen."""

import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ontofactory.cli import main
from ontofactory.config import from_dict
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle import shift as shift_mod
from ontofactory.lifecycle.model import STAGES, Item, Stage, load, save_items
from ontofactory.lifecycle.shift import lease, shift

CONFIG = from_dict({"project": {"github": "o/r"}, "intake": {"allow": ["owner-a"]}, "engine": {"day_cap_usd": 5.0}})


@pytest.fixture(autouse=True)
def paths(monkeypatch, tmp_path):
    monkeypatch.setattr(runner_mod, "STOP_FILE", tmp_path / "STOP")
    monkeypatch.setattr(shift_mod, "LEASE", tmp_path / "shift.lease")


@pytest.fixture(autouse=True)
def guard(monkeypatch, tmp_path):
    """Each test of this file runs with a home folder and a shift log in its own folder, and with a stand-in at
    subprocess.Popen that records each attempt to start a process and refuses it. cmd_shift catches the refusal, so a
    test that expects no child asserts that the record, `attempts`, is empty. A test that expects a child puts its
    own fake there, and a test with real processes asks for the fixture real_popen. Without this fixture a test with
    [crew] repository set and no fake would start a real `ontofactory crew`, which reads the real home folder."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(shift_mod, "LOG", tmp_path / "shift.log")
    found = SimpleNamespace(attempts=[], real=subprocess.Popen)

    def refuse(*args, **kwargs):
        found.attempts.append((args, kwargs))
        raise AssertionError("a test of the shift tried to start a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    return found


@pytest.fixture
def real_popen(guard, monkeypatch):
    """The real subprocess.Popen in place of the guard's stand-in, for a test with real processes. The fixture gives
    the list of the processes that the test started through it, and it ends each of them when the test ends, also
    when the test failed."""
    started = []

    def start(*args, **kwargs):
        started.append(guard.real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", start)
    yield started
    for proc in started:
        proc.kill()
        proc.wait()


def issue(number, author="owner-a"):
    return {"number": number, "url": f"https://github.com/o/r/issues/{number}", "author": {"login": author}}


def item(item_id, number, *stages):
    return Item(id=item_id, issue_url=f"https://github.com/o/r/issues/{number}",
                stages=[Stage(name, status) for name, status in stages])


def passed(*names):
    return [(name, "passed") for name in names]


class FakeRunner:
    """What the shift asks of a runner: the record, the day's spend, the issues, a dirty branch, pending() and run(). A
    run of an item in `still` changes nothing, as when no person acted since it began to wait; a run of an item in
    `after` returns that item."""

    def __init__(self, tmp_path, items=(), issues=(), spent=0.0, still=(), after=None, dirty=None):
        self.record_path = tmp_path / "lifecycle.json"
        self.record_path.unlink(missing_ok=True)  # a record of exactly these items: save_items adds to one that exists
        save_items(self.record_path, list(items))
        self.github = SimpleNamespace(issue_list=lambda label: [dict(i) for i in issues], label=None)
        self.spent, self.runs, self.still, self.after, self.dirty = spent, [], set(still), after or {}, dirty

    def day_spent(self):
        return self.spent

    def dirty_branch(self):
        return self.dirty

    def pending(self, it):
        return runner_mod.Runner.pending(self, it)

    def run(self, item_id, issue=None):
        self.runs.append((item_id, issue))
        if item_id in self.after:
            return self.after[item_id]
        if item_id in self.still:
            return load(self.record_path).item(item_id)
        return Item(id=item_id, stages=[Stage(name, "passed") for name in runner_mod.STAGES])


def never(*args):
    raise AssertionError("the shift built a runner")


def test_stop_starts_nothing(tmp_path):
    runner_mod.STOP_FILE.write_text("stop\n")
    assert "STOP" in shift(tmp_path, CONFIG, make_runner=never)


@pytest.mark.parametrize("table, said", [({"intake": {"allow": []}}, "[intake] allow"),
                                         ({"engine": {"day_cap_usd": 0.0}}, "[engine] day_cap_usd"),
                                         ({"engine": {"day_cap_usd": 5.0, "cell": True}}, "[engine] usd_per_mtok")])
def test_the_shift_refuses_to_start_without_an_allowlist_a_day_cap_or_the_gateways_prices(tmp_path, table, said):
    """In cell mode the model gateway meters every model call at [engine] usd_per_mtok, and the day cap counts that."""
    config = from_dict({"project": {"github": "o/r"}, "intake": {"allow": ["owner-a"]},
                        "engine": {"day_cap_usd": 5.0}} | table)
    with pytest.raises(ValueError, match=said.replace("[", r"\[").replace("]", r"\]")):
        shift(tmp_path, config, make_runner=never)


def test_a_second_shift_finds_the_lease_held_and_starts_nothing(tmp_path):
    with lease() as held:
        assert held
        assert "lease" in shift(tmp_path, CONFIG, make_runner=never)
    with lease() as held:  # released when the first holder ends
        assert held


def test_a_day_that_reached_its_cap_starts_nothing(tmp_path):
    runner = FakeRunner(tmp_path, issues=[issue(6)], spent=5.0)
    assert "day cap" in shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == []


def test_the_shift_runs_the_oldest_ready_issue_and_passes_over_failed_items_and_outsiders(tmp_path):
    items = [item("GH-3", 3, ("intake", "passed"), ("route", "failed")),
             item("GH-5", 5, ("intake", "passed"), ("route", "passed"), ("plan", "passed"), ("decide", "waiting")),
             item("GH-7", 7, ("intake", "passed"))]  # a run STOP ended before route started
    issues = [issue(6), issue(7), issue(5), issue(4, author="someone-else"), issue(3)]
    runner = FakeRunner(tmp_path, items, issues)
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-5", None)] and "GH-5" in said
    runner = FakeRunner(tmp_path, items[:1], [issue(6), issue(3)])
    shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-6", 6)]
    runner = FakeRunner(tmp_path, items[:1], [issue(3), issue(4, author="someone-else")])
    assert "no factory:go issue is ready" in shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == []


def test_an_item_that_waits_for_a_person_does_not_hold_back_newer_issues(tmp_path):
    """decide and approve wait for a person. The shift checks such an item again, and while it still waits, it takes the
    next ready item in the same pass. A stage that waits for no person, such as one that the day cap held back, is that
    next item: the shift runs it and stops there."""
    items = [item("GH-3", 3, *passed("intake", "route", "plan"), ("decide", "waiting")),
             item("GH-4", 4, *passed(*STAGES[:8]), ("approve", "waiting")),
             item("GH-5", 5, *passed(*STAGES[:4]), ("implement", "waiting"))]
    still = {"GH-3", "GH-4", "GH-5"}  # no person acted, and the day cap held implement back again
    runner = FakeRunner(tmp_path, items, [issue(n) for n in (6, 5, 4, 3)], still=still)
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-3", None), ("GH-4", None), ("GH-5", None)]
    assert "GH-3" in said and "GH-4" in said and "ran GH-5" in said
    runner = FakeRunner(tmp_path, items[:2], [issue(n) for n in (3, 4, 6)], still=still)
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-3", None), ("GH-4", None), ("GH-6", 6)] and "ran GH-6" in said
    runner = FakeRunner(tmp_path, items[:2], [issue(3), issue(4)], still=still)
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-3", None), ("GH-4", None)] and "no factory:go issue is ready" in said


def test_a_merged_item_resumes_from_the_run_record_once_the_merge_closed_its_issue(tmp_path):
    """The pull request says `Closes <issue>`, so the merge closes the item's issue, and the issue list no longer shows
    the item. The shift finds a merged item whose next stage never started in the run record, and takes it before any
    issue. A merged item whose deploy failed waits for a person, and a delivered one has nothing left to run."""
    merged = item("GH-8", 8, *passed(*STAGES[:10]))  # STOP ended the run after merge, before deploy started
    failed = item("GH-2", 2, *passed(*STAGES[:10]), ("deploy", "failed"))
    done = item("GH-1", 1, *passed(*STAGES))
    runner = FakeRunner(tmp_path, [done, failed, merged], [issue(6)])
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-8", None)] and "ran GH-8" in said
    runner = FakeRunner(tmp_path, [done, failed], [issue(6)])
    shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-6", 6)]


def test_an_item_that_moved_on_and_waits_for_a_person_again_ends_the_pass(tmp_path):
    """A run that changed an item's stages moved it on, even when the item waits at the same stage again: the implement
    agent can append a decision card, so decide waits for a person again. That run was the pass's one move."""
    waits = item("GH-3", 3, *passed("intake", "route", "plan"), ("decide", "waiting"))
    again = item("GH-3", 3, *passed("intake", "route", "plan"), ("decide", "waiting"), ("implement", "failed"))
    runner = FakeRunner(tmp_path, [waits], [issue(3), issue(6)], after={"GH-3": again})
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-3", None)] and "ran GH-3: decide waiting" in said


def test_uncommitted_changes_on_a_branch_let_only_that_branchs_item_run(tmp_path):
    """A person answers decision cards on the item's branch in the clone, and decide commits the answers. Until then no
    other item runs: checking out another branch would fail on the edits or take them along."""
    waits = item("GH-3", 3, *passed("intake", "route", "plan"), ("decide", "waiting"))
    merged = item("GH-8", 8, *passed(*STAGES[:10]))
    runner = FakeRunner(tmp_path, [waits, merged], [issue(3), issue(6)], still={"GH-3"}, dirty="factory/GH-3")
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-3", None)] and "GH-3 at decide" in said and "factory/GH-3 has uncommitted" in said
    runner = FakeRunner(tmp_path, [waits, merged], [issue(3), issue(6)], still={"GH-3"}, dirty="main")
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [] and "main has uncommitted" in said


def test_an_item_whose_agent_blocked_again_on_a_new_card_ends_the_pass(tmp_path):
    """An agent that appends a decision card fails its stage, and decide waits again. When a person answers the card and
    the next run passes decide, the agent can block on another card: the stages read the same by name and status, but
    the agent's stage ran again. That run was the pass's one move."""
    waits = item("GH-3", 3, *passed("intake", "route", "plan"), ("decide", "waiting"), ("implement", "failed"))
    again = item("GH-3", 3, *passed("intake", "route", "plan"), ("decide", "waiting"), ("implement", "failed"))
    waits.stages[-1].evidence, again.stages[-1].evidence = "blocked on D3", "blocked on D4"
    runner = FakeRunner(tmp_path, [waits], [issue(3), issue(6)], after={"GH-3": again})
    said = shift(tmp_path, CONFIG, make_runner=lambda repo, config: runner)
    assert runner.runs == [("GH-3", None)] and "ran GH-3: decide waiting" in said


# ---------------------------------------------------------------- the child of the shift (cli.cmd_shift, shift.crew)
# the config of a shift, as CONFIG. It ends in its [engine] table, and the two texts after it add to that table
PLAIN = '[project]\ngithub = "o/r"\n\n[intake]\nallow = ["owner-a"]\n\n[engine]\nday_cap_usd = 5.0\n'
KEY = PLAIN + 'cell = true\nusd_per_mtok = [5.0, 6.25, 0.5, 25.0]\n\n[crew]\nrepository = "widgets"\n'
NO_PRICES = PLAIN + 'cell = true\n\n[crew]\nrepository = "widgets"\n'  # the pass fails: cell mode needs the prices
NO_PRICES_SAID = ("failed: ValueError: the shift needs [engine] usd_per_mtok in cell mode: the model gateway meters "
                  "every model call at these prices, and the day cap counts what it metered")
# case 12: the child and the process that it starts. Each ends when the file `release` is there, or after 60 s
STAND_IN = """
import os, subprocess, sys, time
from pathlib import Path

role, folder = sys.argv[1], Path(sys.argv[2])
name = "child" if role == "--repo" else "holder"
if name == "child":
    lock = open(folder / "child.lock", "a+b")
    lock.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    subprocess.Popen([sys.executable, "-I", __file__, "hold", str(folder)], stdin=subprocess.DEVNULL,
                     stdout=sys.stdout, stderr=subprocess.STDOUT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
(folder / f"{name}.started").write_text("")
deadline = time.monotonic() + 60
while not (folder / "release").exists() and time.monotonic() < deadline:
    time.sleep(0.05)
if name == "holder":
    os.write(1, b"the holder still has the output of the child")
(folder / f"{name}.done").write_text("")
"""


class FakeChild:
    """Stands in for subprocess.Popen: records each start, with the lines of the shift log at that time, writes what
    the child prints to the file or files that the caller gave for its two streams, and ends with `code`. With hang,
    its first wait raises TimeoutExpired, as a child that runs to the limit. With wait_error, its first wait raises
    that error. With error, the start raises it."""

    def __init__(self, out=b"", err=b"", code=0, hang=False, error=None, wait_error=None):
        self.out, self.err, self.code, self.hang, self.error = out, err, code, hang, error
        self.wait_error = wait_error
        self.calls, self.events, self.log, self.regular = [], [], None, None

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        self.log = logged() if shift_mod.LOG.exists() else []
        if self.error:
            raise self.error
        self.regular = stat.S_ISREG(os.fstat(kwargs["stdout"].fileno()).st_mode)  # a file, and no pipe
        kwargs["stdout"].write(self.out)
        (kwargs["stdout"] if kwargs["stderr"] is subprocess.STDOUT else kwargs["stderr"]).write(self.err)
        return self

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        if self.hang:
            self.hang = False
            raise subprocess.TimeoutExpired("crew", timeout)
        if self.wait_error:
            error, self.wait_error = self.wait_error, None
            raise error
        return self.code

    def kill(self):
        self.events.append(("kill",))


@pytest.fixture
def child(monkeypatch):
    """Puts a FakeChild in place of the guard's stand-in, and returns it."""
    def install(**kwargs):
        fake = FakeChild(**kwargs)
        monkeypatch.setattr(subprocess, "Popen", fake)
        return fake

    return install


def target(tmp_path):
    """The tests' target checkout, as cli.main resolves its path. Each line of the shift log holds its name."""
    return (tmp_path / "target").resolve()


@pytest.fixture
def run_shift(tmp_path, monkeypatch, capsys):
    """`ontofactory shift --repo <target>` in this process, with `text` as the config of the checkout: (exit code,
    stdout, stderr). The pass is the real one. It gets a FakeRunner, as make_runner gives one to shift()."""
    def run(text, issues=()):
        repo = target(tmp_path)
        (repo / ".ontofactory").mkdir(parents=True, exist_ok=True)
        (repo / ".ontofactory" / "config.toml").write_text(text, encoding="utf-8")
        runner = FakeRunner(tmp_path, issues=issues)
        monkeypatch.setattr(shift_mod, "shift", lambda repo, config: shift(repo, config, make_runner=lambda *a: runner))
        code = main(["shift", "--repo", str(repo)])
        out, err = capsys.readouterr()
        return code, out, err

    return run


def logged():
    """The lines of the shift log, each without its time, which is UTC with seconds."""
    text = shift_mod.LOG.read_text(encoding="utf-8")
    assert text.endswith("\n")
    lines = [line.split(" ", 1) for line in text[:-1].split("\n")]
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", stamp) for stamp, _ in lines)
    return [said for _, said in lines]


def wait_for(done, seconds=30):
    """True once done() is true; False when it is not after `seconds`."""
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.05)
    return done()


def test_with_crew_repository_empty_a_shift_starts_no_process(run_shift, guard):
    """[crew] repository is empty in each real config. A shift is then as it was before the card program: one line in
    the shift log, the same line on the screen and the code of the pass, after a pass that ran an item and after one
    that failed. cmd_shift would catch the guard's refusal of a start, so the test reads the guard's record."""
    assert run_shift(PLAIN, [issue(6)]) == (0, "ran GH-6: done\n", "")
    said = "failed: ValueError: the shift needs [intake] allow: anyone can open an issue on a public repository"
    assert run_shift(PLAIN.replace('"owner-a"', ""), [issue(6)]) == (1, said + "\n", "")
    assert logged() == ["target: ran GH-6: done", f"target: {said}"] and guard.attempts == []


def test_the_guard_records_a_start_that_no_fake_takes_and_refuses_it(tmp_path, run_shift, guard):
    """The guard of this file, in a shift with [crew] repository set and no fake at subprocess.Popen: the stand-in
    records the start and refuses it, so no real `ontofactory crew` runs. cmd_shift takes the refusal as each other
    error of a start, so the `crew:` line names its type. The record holds the argument list of the child."""
    assert run_shift(KEY, [issue(6)]) == (0, "ran GH-6: done\ncrew: could not run: AssertionError\n", "")
    ((args, _),) = guard.attempts
    assert args == ([sys.executable, "-P", "-m", "ontofactory", "crew", "--repo", str(target(tmp_path))],)


def test_with_crew_repository_set_a_shift_starts_the_card_program_after_the_pass(tmp_path, monkeypatch, run_shift,
                                                                                  child):
    """The child is `<this interpreter> -P -m ontofactory crew --repo <the checkout>`. With -P the working folder of
    the shift, which can be the target checkout, is not on the child's import path. The child gets a closed stdin, one
    file and no pipe for its two streams, the environment of the shift with PYTHONUTF8=1, and no window. Here the
    environment of the shift has PYTHONUTF8=0, and that value does not replace the 1. The line of the pass is in the
    shift log when the child starts. What the child said is the second line of the log, after `crew:`, and it is
    printed after the line of the pass."""
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("CREW_TEST_MARK", "kept")
    fake = child(out=b"2 items: 1 made, 0 changed, 1 as they were\n")
    assert run_shift(KEY, [issue(6)]) == (0, "ran GH-6: done\ncrew: 2 items: 1 made, 0 changed, 1 as they were\n", "")
    ((argv, kwargs),) = fake.calls
    assert argv == [sys.executable, "-P", "-m", "ontofactory", "crew", "--repo", str(target(tmp_path))]
    assert shift_mod.CREW == ("-P", "-m", "ontofactory", "crew")
    assert sorted(kwargs) == ["creationflags", "env", "stderr", "stdin", "stdout"]
    assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["stderr"] is subprocess.STDOUT
    assert fake.regular and kwargs["stdout"].closed  # one file for both streams, closed when the child has ended
    assert kwargs["env"] == {**os.environ, "PYTHONUTF8": "1"} and kwargs["env"]["CREW_TEST_MARK"] == "kept"
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert fake.events == [("wait", 120)]
    assert fake.log == ["target: ran GH-6: done"]
    assert logged() == ["target: ran GH-6: done", "target: crew: 2 items: 1 made, 0 changed, 1 as they were"]


@pytest.mark.parametrize("text, said, code", [(KEY, "no factory:go issue is ready", 0), (NO_PRICES, NO_PRICES_SAID, 1)],
                         ids=["no-item", "failed"])
def test_a_pass_that_started_no_item_and_a_pass_that_failed_are_each_followed_by_the_child(run_shift, child, text,
                                                                                            said, code):
    """With the key set, and not while STOP exists, each pass is followed by the child, also one that started no item
    and one that failed. The line of the pass says what the pass did, and the `crew:` line after it says what the
    card program did. The code is the code of the pass: 1 after the failed pass, though the child ended with 0."""
    fake = child(out=b"0 items: 0 made, 0 changed, 0 as they were\n")
    assert run_shift(text) == (code, f"{said}\ncrew: 0 items: 0 made, 0 changed, 0 as they were\n", "")
    assert len(fake.calls) == 1 and fake.log == [f"target: {said}"]
    assert logged() == [f"target: {said}", "target: crew: 0 items: 0 made, 0 changed, 0 as they were"]


@pytest.mark.parametrize("error", [OSError, RuntimeError])
def test_a_pass_that_raises_another_error_than_a_value_error_is_followed_by_the_child(monkeypatch, run_shift, child,
                                                                                      error):
    """cmd_shift takes each Exception of a pass as a failed pass. Each other failed pass of this file raises a
    ValueError. Here the runner raises an error of another type when the pass asks it for the day's spend. The line
    of the pass names the type and the text of the error, the code is 1, and the child starts after it."""
    def broken(self):
        raise error("the text of the error")

    monkeypatch.setattr(FakeRunner, "day_spent", broken)
    fake = child(out=b"0 items: 0 made, 0 changed, 0 as they were\n")
    said = f"failed: {error.__name__}: the text of the error"
    assert run_shift(KEY) == (1, f"{said}\ncrew: 0 items: 0 made, 0 changed, 0 as they were\n", "")
    assert len(fake.calls) == 1 and fake.log == [f"target: {said}"]
    assert logged() == [f"target: {said}", "target: crew: 0 items: 0 made, 0 changed, 0 as they were"]


def test_a_line_of_the_pass_with_a_line_break_is_one_line_of_the_shift_log(monkeypatch, run_shift):
    """The shift log has one line for each pass, so cmd_shift makes each run of white space in the line of the pass
    one space. Here the text of the error of a failed pass has a line break and a run of spaces. Without that step
    the log would get a second line for the pass, with no time and no folder name."""
    def broken(self):
        raise ValueError("first line\nsecond   line")

    monkeypatch.setattr(FakeRunner, "day_spent", broken)
    said = "failed: ValueError: first line second line"
    assert run_shift(PLAIN) == (1, said + "\n", "")
    assert logged() == [f"target: {said}"]


def test_the_exit_code_of_a_shift_is_the_code_of_the_pass_also_when_the_child_failed(run_shift, child):
    """The exit code of `shift` stays the code of the pass. A card program that ended with code 1, and one that ended
    with code 2 and a text on stderr, each leave a passed pass at 0. The test above has the failed pass."""
    child(out=b"the list of cards failed: GET /repos/ontofactory/widgets/issues: no answer: no write\n", code=1)
    assert run_shift(KEY, [issue(6)]) == (0, "ran GH-6: done\ncrew: the list of cards failed: GET "
                                             "/repos/ontofactory/widgets/issues: no answer: no write\n", "")
    child(err=b"ontofactory crew: [crew] repository is empty: the card program is off\n", code=2)
    assert run_shift(KEY, [issue(6)]) == (0, "ran GH-6: done\ncrew: ontofactory crew: [crew] repository is empty: "
                                             "the card program is off\n", "")


def test_while_stop_exists_no_child_starts_and_the_shift_log_gets_no_second_line(tmp_path, run_shift, guard):
    """The shift starts nothing while STOP exists, so it starts no child then, and the pass has its one line. crew()
    looks for the file itself: STOP can appear while a pass runs."""
    runner_mod.STOP_FILE.write_text("stop\n")
    assert run_shift(KEY, [issue(6)]) == (0, "STOP is set: nothing starts\n", "")
    assert logged() == ["target: STOP is set: nothing starts"] and guard.attempts == []
    assert shift_mod.crew(target(tmp_path)) is None and guard.attempts == []


def test_crew_returns_the_last_line_of_the_child_that_is_not_empty_also_when_it_came_on_stderr(tmp_path, child):
    """The two streams of the child go to one file, so its last line counts whichever stream it came on: an error
    text of the card program comes on stderr. A line that holds white space only is empty. Each run of white space is
    one space, and the cut to 500 characters comes after that, so the line is one line of the shift log."""
    child(out=b"1 items: 1 made, 0 changed, 0 as they were\n\n", err=b"  a text  on\tstderr\r\n \t\n\n")
    assert shift_mod.crew(tmp_path) == "a text on stderr"
    child(out=("x" * 298 + " \t" + "y" * 300 + "\n").encode())  # 600 characters, with a space and a tab in them
    assert shift_mod.crew(tmp_path) == "x" * 298 + " " + "y" * 201


def test_after_the_child_ended_no_file_of_its_output_stays_in_the_folder_for_temporary_files(tmp_path, monkeypatch,
                                                                                             child):
    """The output of the child goes to a temporary file. No file of it stays in the folder for temporary files when
    crew() has returned and no other process holds the output. Here that folder is an empty folder of the test, and
    the child is a fake, so nothing else holds the file. The child printed a line, and crew() returns that line.
    After that the folder is empty. A temporary file with a name that crew() does not delete would still be in it."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    child(out=b"a line of the child\n")
    assert shift_mod.crew(tmp_path) == "a line of the child"
    assert list(folder.iterdir()) == []


def test_crew_reads_the_last_65536_bytes_of_the_output_and_no_more(tmp_path, child):
    """A child can print without end, so the shift reads the end of the output only. An output of 65,536 bytes is read
    as a whole, its first byte and its last. Of one byte more, the first byte is not read."""
    child(out=b"a" + b" " * 65534 + b"z")
    assert shift_mod.crew(tmp_path) == "a z"
    child(out=b"a" + b" " * 65535 + b"z")
    assert shift_mod.crew(tmp_path) == "z"


def test_crew_reads_65536_bytes_at_most_of_an_output_that_still_grows(tmp_path, monkeypatch, child):
    """A process that the child started can still write to the output when the child has ended. So the read has an
    upper bound too, 65,536 bytes: without it such a process could make the read long and hold the shift. Here the
    output has that length, and the file gets one more line between the seek and the read. That line is not read."""
    real = tempfile.TemporaryFile

    class Grows:
        """The temporary file of crew(), which gets one more line at its end before each read."""

        def __init__(self):
            self.file = real()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()

        def __getattr__(self, name):
            return getattr(self.file, name)

        def read(self, *size):
            at = self.file.tell()
            self.file.seek(0, os.SEEK_END)
            self.file.write(b"a line that came after the seek\n")
            self.file.seek(at)
            return self.file.read(*size)

    monkeypatch.setattr(tempfile, "TemporaryFile", Grows)
    child(out=b"the last line of the child\n".rjust(65536))
    assert shift_mod.crew(tmp_path) == "the last line of the child"


def test_crew_takes_bytes_that_are_no_utf8(tmp_path, child):
    """A text of the child in another encoding must not end the shift with an error."""
    child(out=b"caf\xe9 is no UTF-8\n")
    assert shift_mod.crew(tmp_path) == "caf\ufffd is no UTF-8"


def test_a_crew_line_with_bytes_that_are_no_utf8_is_in_the_shift_log_with_the_replacement_character(run_shift, child):
    """crew() decodes the output of the child as UTF-8 with replace, so its line can hold U+FFFD. The shift log is
    UTF-8, so it takes that character: the `crew:` line is in the log and on the screen, and stderr has no text. A
    log in the encoding of the system's locale could not take the line on a Windows machine with cp1252, which has
    no U+FFFD."""
    child(out=b"caf\xe9 is no UTF-8\n")
    assert run_shift(KEY, [issue(6)]) == (0, "ran GH-6: done\ncrew: caf\ufffd is no UTF-8\n", "")
    assert logged() == ["target: ran GH-6: done", "target: crew: caf\ufffd is no UTF-8"]


def test_a_child_with_no_output_gives_its_exit_code(tmp_path, child):
    """With no line to take, the line of the shift log names the exit code. Line ends and white space are no output."""
    child(code=3)
    assert shift_mod.crew(tmp_path) == "exit code 3, no output"
    child(out=b"\n \r\n\t\n")
    assert shift_mod.crew(tmp_path) == "exit code 0, no output"


def test_a_child_that_runs_to_its_limit_of_120_seconds_is_killed_and_gives_the_line_of_the_limit(tmp_path, child):
    """At CREW_LIMIT_S the shift kills the child and waits for it, so the leases of the child end. The line names the
    limit, and not what the child printed before."""
    fake = child(out=b"a line before the limit\n", hang=True)
    assert shift_mod.crew(tmp_path) == "ended at its limit of 120 s"
    assert fake.events == [("wait", 120), ("kill",), ("wait", None)] and shift_mod.CREW_LIMIT_S == 120


def test_at_the_limit_crew_does_not_read_the_output_of_the_child(tmp_path, monkeypatch, child):
    """At the limit crew() does not read the output file: the line of the limit holds nothing of the output. Here the
    temporary file of crew() records each read. The first child printed a line and ran to the limit: crew() returns
    the line of the limit, and the record is empty. A read whose result the function drops would return the same
    line, so the test reads the record. The second child ends in time, and the record then holds the one read of its
    output, so the stand-in sees a read of crew()."""
    real, reads = tempfile.TemporaryFile, []

    class Watched:
        """The temporary file of crew(), which records the name of each reading method that crew() asks it for."""

        def __init__(self):
            self.file = real()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()

        def __getattr__(self, name):
            if name == "peek" or (name.startswith("read") and name != "readable"):
                reads.append(name)
            return getattr(self.file, name)

    monkeypatch.setattr(tempfile, "TemporaryFile", Watched)
    child(out=b"a line before the limit\n", hang=True)
    assert shift_mod.crew(tmp_path) == "ended at its limit of 120 s" and reads == []
    child(out=b"a line of a child that ended in time\n")
    assert shift_mod.crew(tmp_path) == "a line of a child that ended in time" and reads == ["read"]


def test_a_wait_that_raises_another_error_than_the_limit_gives_a_crew_line_with_its_type_and_not_the_line_of_the_limit(
        run_shift, child):
    """An error of the wait that is no limit is an error of the call that runs the child, as an error of the start
    is: the `crew:` line names its type, in the shift log and on the screen, and the code is the code of the pass.
    The line is not the line of the limit, which would say that the child ran for 120 s. The test holds nothing on
    what crew() does with the child after such an error."""
    child(out=b"a line of the child\n", wait_error=OSError("the wait failed"))
    said = "crew: could not run: OSError"
    assert run_shift(KEY, [issue(6)]) == (0, f"ran GH-6: done\n{said}\n", "")
    assert logged() == ["target: ran GH-6: done", f"target: {said}"]


def test_a_line_of_the_pass_that_cannot_be_written_ends_the_command_before_the_child_starts(capsys, run_shift, guard):
    """An error from the write of the line of the pass ends the command. Here the shift log is a folder before the
    pass, and the error of its open comes out of cli.main. The command starts no child then. It prints nothing
    either, because it writes the line of the pass before it prints it."""
    shift_mod.LOG.mkdir()
    with pytest.raises(PermissionError if os.name == "nt" else IsADirectoryError):
        run_shift(KEY, [issue(6)])
    assert capsys.readouterr() == ("", "") and guard.attempts == []


def test_a_line_of_the_pass_that_cannot_be_printed_ends_the_command_before_the_child_starts(monkeypatch, run_shift,
                                                                                            guard):
    """An error from the print of the line of the pass ends the command too. Here stdout takes no text. The error is
    a ValueError, which cli.main takes as an error of the command: the exit code is 2, and stderr has its text. The
    line of the pass is in the shift log, because the shift writes it before it prints it. No child starts."""
    def closed(text):
        raise ValueError("I/O operation on closed file")

    monkeypatch.setattr(sys.stdout, "write", closed)
    assert run_shift(KEY, [issue(6)]) == (2, "", "ontofactory shift: I/O operation on closed file\n")
    assert logged() == ["target: ran GH-6: done"] and guard.attempts == []


@pytest.mark.parametrize("error", [PermissionError, ValueError])
def test_a_start_that_raises_gives_a_crew_line_with_the_type_of_the_error_and_the_code_of_the_pass(run_shift, child,
                                                                                                   error):
    """An error of the start is one more line in the shift log, and it changes nothing for the pass. The line holds
    the type of the error and not its text. This holds for each Exception. The second case is a ValueError, which is
    no OSError: cli.main would take one that came through as an error of the command, and the exit code would be 2."""
    child(error=error("the text of the error"))
    said = f"crew: could not run: {error.__name__}"
    assert run_shift(KEY, [issue(6)]) == (0, f"ran GH-6: done\n{said}\n", "")
    assert logged() == ["target: ran GH-6: done", f"target: {said}"]


def test_a_read_of_the_output_of_the_child_that_raises_gives_a_crew_line_with_the_type_of_the_error(monkeypatch,
                                                                                                     run_shift, child):
    """An error from the read of the child's output is an error of the call that runs the child, as an error of the
    start is: the `crew:` line names its type, and the code is the code of the pass. Here the temporary file of
    crew() raises an OSError when crew() reads it. The child printed a line, so `exit code 0, no output` would be
    false."""
    real = tempfile.TemporaryFile

    class Unread:
        """The temporary file of crew(), whose read raises an error."""

        def __init__(self):
            self.file = real()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()

        def __getattr__(self, name):
            return getattr(self.file, name)

        def read(self, *size):
            raise OSError("the read failed")

    monkeypatch.setattr(tempfile, "TemporaryFile", Unread)
    fake = child(out=b"1 items: 0 made, 0 changed, 1 as they were\n")
    said = "crew: could not run: OSError"
    assert run_shift(KEY, [issue(6)]) == (0, f"ran GH-6: done\n{said}\n", "")
    assert logged() == ["target: ran GH-6: done", f"target: {said}"]
    assert fake.events == [("wait", 120)]  # the child started and ended, so the error is the one of the read


def test_an_interrupt_while_the_shift_waits_for_the_child_comes_out_of_the_command(capsys, run_shift, child):
    """An interrupt is no Exception, so cmd_shift does not take it for an error of the call that runs the child. It
    comes out of the command, and the shift log and the screen have the line of the pass alone. No `crew:` line says
    that the card program could not run."""
    child(wait_error=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        run_shift(KEY, [issue(6)])
    assert capsys.readouterr() == ("ran GH-6: done\n", "") and logged() == ["target: ran GH-6: done"]


@pytest.mark.parametrize("text, said, code", [(KEY, "ran GH-6: done", 0), (NO_PRICES, NO_PRICES_SAID, 1)],
                         ids=["passed", "failed"])
def test_a_second_line_that_cannot_be_written_gives_a_line_on_stderr_and_the_code_of_the_pass(monkeypatch, run_shift,
                                                                                              text, said, code):
    """The shift log can fail between its two lines: here it is a folder when the child has ended. The shift then
    prints `crew: its line was not written to the shift log or was not printed: <error type>` to stderr, and its
    exit code is still the code of the pass: 0 after a pass that ran an item, and 1 after a pass that failed. The
    text does not say that the card program could not run, because it did run. The shift prints the second line only
    after it wrote it, so stdout has the line of the pass alone."""
    fake = FakeChild(out=b"1 items: 0 made, 0 changed, 1 as they were\n")

    def start(argv, **kwargs):
        proc = fake(argv, **kwargs)
        shift_mod.LOG.unlink()
        shift_mod.LOG.mkdir()
        return proc

    monkeypatch.setattr(subprocess, "Popen", start)
    kind = "PermissionError" if os.name == "nt" else "IsADirectoryError"
    err = f"crew: its line was not written to the shift log or was not printed: {kind}\n"
    assert run_shift(text, [issue(6)]) == (code, f"{said}\n", err)
    assert fake.log == [f"target: {said}"]


@pytest.mark.parametrize("text, said, code", [(KEY, "ran GH-6: done", 0), (NO_PRICES, NO_PRICES_SAID, 1)],
                         ids=["passed", "failed"])
def test_a_second_line_that_cannot_be_printed_gives_a_line_on_stderr_and_the_code_of_the_pass(monkeypatch, run_shift,
                                                                                              text, said, code):
    """The same text for the screen: here stdout takes no more text when the child has ended. The second line is in
    the shift log, since the shift writes it before it prints it. So the text names the write and the print: a text
    on the write alone would be false here. The exit code is the code of the pass here too, after a pass that ran an
    item and after a pass that failed."""
    fake = FakeChild(out=b"1 items: 0 made, 0 changed, 1 as they were\n")

    def closed(text):
        raise ValueError("I/O operation on closed file")

    def start(argv, **kwargs):
        monkeypatch.setattr(sys.stdout, "write", closed)
        return fake(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", start)
    err = "crew: its line was not written to the shift log or was not printed: ValueError\n"
    assert run_shift(text, [issue(6)]) == (code, f"{said}\n", err)
    assert logged() == [f"target: {said}", "target: crew: 1 items: 0 made, 0 changed, 1 as they were"]


def test_the_shift_ends_a_child_at_its_limit_while_a_process_that_the_child_started_lives_on_with_its_output(
        tmp_path, monkeypatch, real_popen):
    """Real processes, with a limit of 3 s. The child does not end, and a process that it started has its output. The
    output is a file and no pipe, so the shift waits for the child alone: at the limit it kills the child, and it
    returns while the other process lives on. The lock that the child held, of the kind of the shift lease, is free
    then, so the leases of a card program end with it. The other process ends when the test lets it. The test hands
    the child to the shift when the child has started its process, and not before. So the limit does not run while
    the Python of the child starts, which can take longer than 3 s on a machine under load."""
    script, folder = tmp_path / "stand_in.py", tmp_path / "target"
    script.write_text(STAND_IN, encoding="utf-8")
    folder.mkdir()
    monkeypatch.setattr(shift_mod, "CREW", ("-I", str(script)))
    monkeypatch.setattr(shift_mod, "CREW_LIMIT_S", 3)
    monkeypatch.setattr(shift_mod, "LEASE", folder / "child.lock")
    start = subprocess.Popen  # the starter of real_popen

    def started(*args, **kwargs):
        proc = start(*args, **kwargs)
        assert wait_for((folder / "child.started").exists), "the child did not start its process"
        return proc

    monkeypatch.setattr(subprocess, "Popen", started)

    def free():
        with lease() as held:
            return held

    try:
        assert shift_mod.crew(folder) == "ended at its limit of 3 s"
        (proc,) = real_popen
        assert proc.returncode is not None  # the shift killed the child and waited for it
        assert wait_for((folder / "holder.started").exists)
        assert wait_for(free)
        assert not (folder / "child.done").exists() and not (folder / "holder.done").exists()
        (folder / "release").write_text("")
        assert wait_for((folder / "holder.done").exists)  # it lived on, and it could still write to the output
        assert not (folder / "child.done").exists()
    finally:
        (folder / "release").write_text("")
        if (folder / "holder.started").exists():
            wait_for((folder / "holder.done").exists)


def test_a_real_child_of_the_shift_ends_with_the_text_on_the_missing_token_and_loads_no_module_from_the_working_folder(
        tmp_path, monkeypatch, run_shift, real_popen):
    """One real `ontofactory crew`, which a shift starts with the argument list of shift.CREW. The config of the
    checkout has [crew] repository and [engine] cell = true. The home folder of the child is the guard's, in the
    test's folder, and it has no token file. So the child sends no call: it ends with exit code 2 and the text on the
    missing token, which names the gitea folder of that home folder, and that text is the `crew:` line of the shift
    log. The working folder of the shift, and so of the child, is the target checkout, where an agent writes files.
    Here it holds a file argparse.py that leaves a mark when Python loads it. The child runs with -P, so it loads the
    argparse of the standard library, and the mark is not there. The child finds the package through PYTHONPATH,
    which names the folder from which this process loaded the package. A real card program must never run with the
    real home folder, so the test refuses the start when the child would get another home folder than the guard's."""
    repo, home = target(tmp_path), tmp_path / "home"
    repo.mkdir()
    (repo / "argparse.py").write_text("from pathlib import Path\n\nPath(__file__).with_name('mark').write_text('')\n",
                                      encoding="utf-8")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PYTHONPATH", str(Path(shift_mod.__file__).resolve().parents[2]))
    start = subprocess.Popen  # the starter of real_popen, which ends the child when the test ends

    def checked(argv, **kwargs):
        env = kwargs["env"]
        if not (env.get("HOME") == env.get("USERPROFILE") == str(home)):
            # pytest.fail raises no Exception, so cmd_shift does not take it for an error of the start
            pytest.fail("the child of this test would run with another home folder than the guard's")
        return start(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", checked)
    folder = home / ".ontofactory" / "gitea"
    said = f"crew: ontofactory crew: no token of crew-board in {folder}: run tools/gitea_setup.py"
    result = run_shift(KEY)
    assert not (repo / "mark").exists(), "the child loaded argparse.py from the working folder"
    assert result == (0, f"no factory:go issue is ready\n{said}\n", "")
    (proc,) = real_popen
    assert proc.returncode == 2  # the child ended by itself, with the code of a run that has no token
    assert logged() == ["target: no factory:go issue is ready", f"target: {said}"]
