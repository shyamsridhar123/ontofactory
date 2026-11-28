"""ontofactory replay on hand-written logs (gates/MISSION.md, "Commands"): which lines it answers, check lines on an
empty diff, and records it refuses. Route lines replay in the runner's tests, where the runner writes them, and
check lines on real diffs in test_check.py."""

import json

import pytest

from ontofactory.cli import main
from ontofactory.lifecycle import attempts

AT = "1" * 40  # the ontofactory commit that wrote the lines
BASE, HEAD = "b" * 40, "c" * 40
EMPTY_DIFF_RULES = ("B1", "B2", "B3", "R-COPY", "R-MONEY", "R-ACCESS")  # an empty diff never fires these
EMPTY_GRAPH = {"backend": "pyast", "backend_version": "empty", "paths": [], "nodes": [], "edges": [], "notes": []}
LANE_TEST = {"kind": "human", "action": "lane", "approver_kind": "person", "active_minutes": 1, "lane": "test"}


def write(log, *lines):
    for fields in lines:
        attempts.append(log, {"ts": "2026-11-28T09:00:00+00:00", "item": "T-1", "sha": BASE, "ontofactory_commit": AT,
                              **fields})
    return log


def check(rule, verdict="pass", head=BASE, rule_version=1, **extra):
    return {"kind": "decision", "rule": rule, "verdict": verdict, "acted": False, "rule_version": rule_version,
            "base": BASE, "head": head, **extra}


def replay(tmp_path, log, *extra):
    return main(["replay", "--repo", str(tmp_path), "--record", str(log), "--item", "T-1", "--at", AT, *extra])


def test_check_lines_on_an_empty_diff_pass_and_forged_lines_are_mismatch(tmp_path, capsys):
    """On an empty diff (head equal to base) no rule over changed code fires, so replay recomputes pass without
    reading the repository. The lane comes from the item's lines before the check line, here a person's lane line;
    a check line with none before it is not recomputed."""
    log = write(tmp_path / "attempts.jsonl", check("B1"),  # no lane yet
                LANE_TEST, *(check(rule) for rule in EMPTY_DIFF_RULES),
                check("R-GUARD"),  # a proof-lane rule: it does not apply in the test lane
                check("B1", verdict="fail"),  # a forged verdict
                check("B2", rule_version=2),  # a rule version this commit does not have
                check("router-downgrade", verdict="test"))  # no route line before it
    assert replay(tmp_path, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("1 MISMATCH B1: no route, agent-escalation or lane line")
    assert out[1:8] == [f"{n} match" for n in range(3, 10)]
    assert [line.split()[:2] for line in out[8:]] == [[str(n), "MISMATCH"] for n in (10, 11, 12)]
    assert "verdict pass (recorded fail)" in out[8] and "rule_version 1 (recorded 2)" in out[9]

    assert replay(tmp_path, log, "--lean") == 0  # LEAN runs no checks: pass, and none for any other rule
    assert capsys.readouterr().out.split() == [*(x for n in (1, *range(3, 12)) for x in (str(n), "pass")), "12", "none"]


def test_replay_answers_only_the_items_decision_lines_that_commit_wrote(tmp_path, capsys):
    log = write(tmp_path / "attempts.jsonl", LANE_TEST, {"kind": "stage", "stage": "route", "status": "passed"},
                check("B1"), {**check("B2"), "item": "T-2"}, {**check("B3"), "ontofactory_commit": "2" * 40},
                check("R-MONEY"))
    assert replay(tmp_path, log) == 0
    assert capsys.readouterr().out.splitlines() == ["3 match", "6 match"]


def test_an_agent_escalation_line_replays_from_the_reply_it_records(tmp_path, capsys):
    """A test-lane agent's `RESULT: needs proof lane` moves the item to proof (phase 2). The line records the reply
    the factory acted on, so replay recomputes the switch from it; a forged verdict or reply does not match."""
    esc = {"kind": "decision", "rule": "agent-escalation", "verdict": "proof", "acted": True, "rule_version": 1,
           "role": "plan_test", "from_lane": "test", "result": "RESULT: needs proof lane"}
    log = write(tmp_path / "attempts.jsonl", esc, {**esc, "verdict": "test"},
                {**esc, "result": "RESULT: planned, test lane"}, {**esc, "from_lane": "proof"})
    assert replay(tmp_path, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "1 match" and [line.split()[:2] for line in out[1:]] == [[str(n), "MISMATCH"] for n in (2, 3, 4)]
    assert "verdict proof (recorded test)" in out[1]
    assert replay(tmp_path, log, "--lean") == 0  # LEAN has the same switch: no layer earns it
    assert capsys.readouterr().out.split() == ["1", "none", "2", "none", "3", "none", "4", "none"]


def test_a_missing_or_changed_record_and_mixed_modes_are_refused(tmp_path, capsys):
    log = write(tmp_path / "attempts.jsonl", check("B1"), check("B2"))
    assert replay(tmp_path, tmp_path / "nothing.jsonl") == 2
    assert replay(tmp_path, log, "--lean", "--graph", str(log)) == 2
    lines = log.read_bytes().split(b"\n")
    lines[0] = json.dumps({**json.loads(lines[0]), "verdict": "fail"}, separators=(",", ":")).encode()
    log.write_bytes(b"\n".join(lines))  # line 2's prev no longer matches
    assert replay(tmp_path, log) == 2
    assert capsys.readouterr().out == ""


def test_a_line_naming_a_commit_that_is_not_a_sha_is_refused(tmp_path):
    """The commit goes to git as an argument: an option in its place must never reach a command line. The runner
    never writes such a line (attempts.append refuses it), so the forged log is written by hand."""
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps(EMPTY_GRAPH), encoding="utf-8")
    line = {"seq": 1, "prev": attempts.GENESIS, "ts": "2026-11-28T09:00:00+00:00", "item": "T-1", "sha": BASE,
            "ontofactory_commit": AT, **check("B1", head="--output=x", base="--output=x")}
    log = tmp_path / "attempts.jsonl"
    log.write_bytes(json.dumps(line, separators=(",", ":")).encode() + b"\n")
    assert replay(tmp_path, log, "--graph", str(graph)) == 2
    assert not (tmp_path / "x").exists()


def test_a_line_replay_cannot_recompute_is_an_error_under_graph_or_ontology(tmp_path, capsys):
    """An ablated replay that decides nothing must not read as a changed verdict, which would earn a layer credit."""
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps(EMPTY_GRAPH), encoding="utf-8")
    log = write(tmp_path / "attempts.jsonl", check("R-COPY", head=HEAD))  # a real diff, and no lane line before it
    for mode in ("--graph", "--ontology"):
        assert replay(tmp_path, log, mode, str(graph)) == 1
        assert capsys.readouterr().out.startswith("1 ERROR R-COPY: ")


@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # extractall with no filter, as those versions do
def test_checkout_without_tar_filters_refuses_members_outside_the_tree(tmp_path, monkeypatch):
    """CPython 3.11.0 to 3.11.3 have no tar extraction filters: replay then checks each member itself."""
    import io
    import tarfile

    from ontofactory.lifecycle import replay as replay_mod

    def archive(*names):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as tar:
            for name in names:
                info = tarfile.TarInfo(name)
                info.size = 2
                tar.addfile(info, io.BytesIO(b"ok"))
        data.seek(0)
        return tarfile.open(fileobj=data)

    monkeypatch.delattr(tarfile, "data_filter", raising=False)
    replay_mod.extract(archive("a/b.txt", "c.txt"), tmp_path / "tree")
    assert (tmp_path / "tree" / "a" / "b.txt").read_bytes() == b"ok"
    for bad in ("../escape.txt", "/abs.txt", "a/../../escape.txt"):
        with pytest.raises(tarfile.TarError):
            replay_mod.extract(archive(bad), tmp_path / "other")
    assert not (tmp_path / "escape.txt").exists()
