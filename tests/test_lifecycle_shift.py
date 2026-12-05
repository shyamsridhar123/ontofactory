"""The shift (lifecycle/shift.py): one scheduled pass that runs at most one item. It starts nothing while STOP is set,
without [intake] allow or [engine] day_cap_usd, while another shift holds the lease, or once the day's agent calls
reached the cap. Otherwise it runs the oldest open factory:go issue an allowed login opened whose item is new, waits
at a stage, or never started its next stage."""

from types import SimpleNamespace

import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle import shift as shift_mod
from ontofactory.lifecycle.model import Item, Stage, save_items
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


class FakeRunner:
    """What the shift asks of a runner: the record, the day's spend, the issues, pending() and run()."""

    def __init__(self, tmp_path, items=(), issues=(), spent=0.0):
        self.record_path = tmp_path / "lifecycle.json"
        save_items(self.record_path, list(items))
        self.github = SimpleNamespace(issue_list=lambda label: [dict(i) for i in issues], label=None)
        self.spent, self.runs = spent, []

    def day_spent(self):
        return self.spent

    def pending(self, it):
        return runner_mod.Runner.pending(self, it)

    def run(self, item_id, issue=None):
        self.runs.append((item_id, issue))
        return Item(id=item_id, stages=[Stage(name, "passed") for name in runner_mod.STAGES])


def never(*args):
    raise AssertionError("the shift built a runner")


def test_stop_starts_nothing(tmp_path):
    runner_mod.STOP_FILE.write_text("stop\n")
    assert "STOP" in shift(tmp_path, CONFIG, make_runner=never)


@pytest.mark.parametrize("table, said", [({"intake": {"allow": []}}, "[intake] allow"),
                                         ({"engine": {"day_cap_usd": 0.0}}, "[engine] day_cap_usd")])
def test_the_shift_refuses_to_start_without_an_allowlist_or_a_day_cap(tmp_path, table, said):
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
