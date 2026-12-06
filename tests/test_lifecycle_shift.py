"""The shift (lifecycle/shift.py): one scheduled pass that runs at most one item. It starts nothing while STOP is set,
without [intake] allow or [engine] day_cap_usd (in cell mode, without [engine] usd_per_mtok too), while another shift
holds the lease, or once the day's agent calls reached the cap. Otherwise it runs the first ready item: a merged item
whose next stage never started, then the oldest open factory:go issue an allowed login opened whose item is new, waits
at a stage, or never started its next stage. An item that still waits for a person does not hold back the next one."""

from types import SimpleNamespace

import pytest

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
