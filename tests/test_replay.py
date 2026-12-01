"""ontofactory replay on hand-written logs (gates/MISSION.md, "Commands"): which lines it answers, check lines on an
empty diff, and records it refuses. Route lines replay in the runner's tests, where the runner writes them, and
check lines on real diffs in test_check.py; the typed-fact and Decision-1.1 route lines here are written from
route_at, as the runner writes them."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ontofactory.cli import main
from ontofactory.lifecycle import attempts

AT = "1" * 40  # the ontofactory commit that wrote the lines
BASE, HEAD = "b" * 40, "c" * 40
EMPTY_DIFF_RULES = ("B1", "B2", "B3", "R-COPY", "R-MONEY", "R-ACCESS")  # an empty diff never fires these
EMPTY_GRAPH = {"backend": "pyast", "backend_version": "empty", "paths": [], "nodes": [], "edges": [], "notes": []}
EMPTY_ONTOLOGY = {"version": 1, "report": {"dropped": [], "warnings": []}, "nodes": [], "edges": []}  # the gate's
FRAPPE_APP = Path(__file__).parent / "fixtures" / "frappe_app"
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
    assert out[0].startswith("1 MISMATCH B1: no route, escalation or lane line")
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


def agent(role, result):
    """A counted agent call with the RESULT line of its reply, as the runner writes it."""
    return {"kind": "agent", "stage": "plan", "role": role, "tokens": dict.fromkeys(attempts.TOKENS, 1),
            "cost_usd": 0.01, "model": "m", "claude_cli": "2.1.295", "events": "e.jsonl", "events_sha256": "e" * 64,
            "prompts_sha256": "0" * 64, "brief_sha256": "0" * 64, "result": result}


def test_an_agent_escalation_line_replays_from_the_agent_line_before_it(tmp_path, capsys):
    """A test-lane agent's `RESULT: needs proof lane` moves the item to proof (phase 2). Replay recomputes the switch
    from the lines before it, never from the line itself: the item is in the test lane, and the agent line just before
    it is the call of the agent the line names, whose RESULT line asked for the proof lane. A forged verdict, a reply
    that asked for nothing, another agent's call or an item outside the test lane does not match."""
    esc = {"kind": "decision", "rule": "agent-escalation", "verdict": "proof", "acted": True, "rule_version": 1,
           "role": "plan_test", "from_lane": "test", "result": "RESULT: needs proof lane"}
    asked = agent("plan_test", "RESULT: needs proof lane")
    log = write(tmp_path / "attempts.jsonl", LANE_TEST, asked, esc,
                LANE_TEST, asked, {**esc, "verdict": "test"},
                LANE_TEST, agent("plan_test", "RESULT: planned, test lane"), esc,
                LANE_TEST, agent("implement_test", "RESULT: needs proof lane"), esc,
                {**LANE_TEST, "lane": "proof"}, asked, esc)
    assert replay(tmp_path, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "3 match" and [line.split()[:2] for line in out[1:]] == [[str(n), "MISMATCH"]
                                                                            for n in (6, 9, 12, 15)]
    assert "verdict proof (recorded test)" in out[1]
    assert "no plan_test call that answered" in out[2] and "no plan_test call that answered" in out[3]
    assert "in the proof lane before it" in out[4]
    assert replay(tmp_path, log, "--lean") == 0  # LEAN has the same switch: no layer earns it
    assert capsys.readouterr().out.split() == [x for n in (3, 6, 9, 12, 15) for x in (str(n), "none")]


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def committed(repo, files, message="change"):
    """Write files ({path: text, or None to delete}) in repo, commit them and return the commit."""
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "config", "user.name", "t")
    for path, text in files.items():
        target = repo / path
        if text is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


TESTS = "from app import g\n\n\ndef test_g():\n    assert g() == 2\n\n\ndef test_f():\n    assert True\n"


def test_a_fail_to_pass_line_replays_from_the_tests_git_objects_name_and_the_outcomes_it_records(tmp_path, capsys):
    """Verify names a test that fails on the base and passes on the branch (gates/MISSION.md, phase 2). Replay cannot
    run tests, so it recomputes the line from what it can check: the tests base..commit adds or changes, read from git
    objects, which the line must have tried in order, and the outcomes it records. A forged verdict, a test the branch
    never added and a search that stopped before it found one or ran out of tests do not match."""
    repo = tmp_path / "repo"
    base = committed(repo, {"app.py": "def f():\n    return 1\n"})
    head = committed(repo, {"app.py": "def f():\n    return 1\n\n\ndef g():\n    return 2\n", "tests/test_app.py": TESTS})
    g, f = "tests/test_app.py::test_g", "tests/test_app.py::test_f"

    def f2p(tests, verdict="pass", named=g):
        return {"kind": "decision", "rule": "fail-to-pass", "verdict": verdict, "acted": True, "rule_version": 1,
                "base": base, "commit": head, "tests": tests, "named": named}

    found = [{"test": g, "head": "passed", "base": "failed"}]
    same = [{"test": g, "head": "passed", "base": "passed"}, {"test": f, "head": "passed", "base": "passed"}]
    log = write(tmp_path / "attempts.jsonl", f2p(found), f2p(found, verdict="fail"),
                f2p([{"test": "tests/test_app.py::test_h", "head": "passed", "base": "failed"}],
                    named="tests/test_app.py::test_h"),
                f2p(same, verdict="fail", named=None), f2p(same[:1], verdict="fail", named=None))
    assert replay(repo, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in out] == [["1", "match"], ["2", "MISMATCH"], ["3", "MISMATCH"],
                                                  ["4", "match"], ["5", "MISMATCH"]]
    assert "verdict pass (recorded fail)" in out[1] and g in out[2] and "every test" in out[4]
    assert replay(repo, log, "--lean") == 0
    assert capsys.readouterr().out.split() == [x for n in range(1, 6) for x in (str(n), "none")]
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps(EMPTY_GRAPH), encoding="utf-8")
    replay(repo, log, "--graph", str(graph))
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("1 pass graph=") and "ontology=" in first


CHECK = "def test_hook(site):\n    order = site.order(5)\n    assert order.submitted\n    assert order.approver\n"


def test_a_frozen_check_line_replays_from_the_manifest_and_the_reviewer_reply_it_records(tmp_path, capsys):
    """A frozen check that changed after decide needs a separate reviewer at the same assertion strength. The line
    records the reviewer's reply; replay reads the manifest the spec froze, the check at the commit and its frozen
    version from git objects, recomputes the assertion floor, and accepts the change only when the floor holds and
    the reply was RESULT: same strength."""
    from ontofactory.lifecycle.integrity import check_digest

    repo = tmp_path / "repo"
    committed(repo, {"app.py": "x = 1\n"})
    manifest = json.dumps({"checks": {"tests/test_hook.py": check_digest(CHECK.encode())}})
    committed(repo, {"tests/test_hook.py": CHECK, "specs/T-1/checks.json": manifest}, "plan")
    versions = {"setup": CHECK.replace("site.order(5)", "site.order(pct=5)"),
                "weaker": CHECK.replace("    assert order.approver\n", "")}
    commits = {name: committed(repo, {"tests/test_hook.py": text}) for name, text in versions.items()}
    floor = ["test_hook has 1 assertion(s), 2 when frozen"]

    def line(name, verdict, result, **extra):
        return {"kind": "decision", "rule": "frozen-check", "verdict": verdict, "acted": True, "rule_version": 1,
                "commit": commits[name], "path": "tests/test_hook.py", "frozen_sha256": check_digest(CHECK.encode()),
                "sha256": check_digest(versions[name].encode()), "floor": [], "result": result, **extra}

    same, weak = "RESULT: same strength", "RESULT: weaker, the approver is no longer checked"
    log = write(tmp_path / "attempts.jsonl", line("setup", "pass", same), line("setup", "fail", same),
                line("setup", "fail", weak), line("weaker", "fail", None, floor=floor),
                line("weaker", "pass", same, floor=floor), line("setup", "pass", same, sha256="0" * 64))
    assert replay(repo, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in out] == [["1", "match"], ["2", "MISMATCH"], ["3", "match"], ["4", "match"],
                                                  ["5", "MISMATCH"], ["6", "MISMATCH"]]
    assert "verdict pass (recorded fail)" in out[1] and "verdict fail (recorded pass)" in out[4]
    assert "sha256" in out[5]


AUDITOR = "Rename the Auditor column in the list view\n\nThe list shows Auditor where it should say Reviewer."


def test_typed_fact_a_route_line_replays_and_an_empty_ontology_takes_its_lane_away(tmp_path, capsys):
    """The typed-fact rule joined the lane policy by replay-1's preregistered test (gates/MISSION.md, phase 2): the
    Auditor role among the concept hits of the ontology built at the base raises the text-only lane, test, to proof.
    Replay builds that ontology again from git objects, so the line, written from route_at as the runner writes it,
    matches, and a forged typed-fact hit does not. --ontology with the mission gate's empty ontology leaves no hit,
    so the verdict falls to test, which is how check 4 credits the ontology layer; --lean ignores the rule."""
    from ontofactory.lifecycle.model import route_record
    from ontofactory.lifecycle.replay import Inputs, route_at

    repo = tmp_path / "repo"
    shutil.copytree(FRAPPE_APP, repo / "frappe_app")
    base = committed(repo, {".ontofactory/config.toml": '[ontology]\ndoctype_sources = ["frappe_app"]\n'})
    decision, _ = route_at(Inputs(repo, tmp_path), base, "T-1", AUDITOR, [])
    route = {"kind": "decision", "rule": "route", "verdict": decision.lane, "acted": True, "issue": 1, "base": base,
             "backend": "local", "lane_source": decision.lane_source, "issue_text": AUDITOR,
             "issue_sha256": attempts.sha256(AUDITOR), "probabilities": route_record(decision)["probabilities"],
             **decision.provenance}
    assert (route["verdict"], route["lane_source"], route["keyword_lane"], route["router_lane"]) == (
        "proof", "typed-fact", "test", "test")
    assert (route["typed_fact_lane"], route["typed_fact_hits"]) == ("proof", ["Role:Auditor"])
    log = write(tmp_path / "attempts.jsonl", route, {**route, "typed_fact_hits": ["Role:Guest"]})
    assert replay(repo, log) == 1
    assert capsys.readouterr().out.splitlines() == [
        "1 match", "2 MISMATCH typed_fact_hits ['Role:Auditor'] (recorded ['Role:Guest'])"]

    empty = tmp_path / "ontology.json"
    empty.write_text(json.dumps(EMPTY_ONTOLOGY), encoding="utf-8")
    assert replay(repo, log, "--ontology", str(empty)) == 0
    assert [line.split()[:2] for line in capsys.readouterr().out.splitlines()] == [["1", "test"], ["2", "test"]]
    assert replay(repo, log, "--lean") == 0
    assert capsys.readouterr().out.split() == ["1", "test", "2", "test"]


FIELD = "Show the order date on field orders\n\nThe Field Sales Manager wants the date in the list view."
REPLY = {"answers": {"work_type": {"feature": 0.9, "bug": 0.025, "incident": 0.025, "question": 0.025, "chore": 0.025},
                     "lane": {"proof": 0.9, "test": 0.05, "human": 0.05},
                     "touches_money_or_access": {"yes": 0.85, "no": 0.15}},
         "confidence": {"lane": 0.8}, "model": "microsoft-decision-1.1", "error": None}


class Decision:
    """Stands in for Md1Client: replies with reply (REPLY) and keeps every state it was handed."""

    def __init__(self, reply=REPLY):
        self.states, self.reply = [], reply

    def ask(self, state, questions):
        self.states.append(state)
        return json.loads(json.dumps(self.reply))


def md_line(tmp_path, text, reply):
    """(repo, a route line of backend md, the stand-in) written from route_at as the runner writes it: Decision-1.1
    (a stand-in that replies with reply) answers from the routing state of the ontology built at the base."""
    from ontofactory.lifecycle.model import route_record
    from ontofactory.lifecycle.replay import Inputs, route_at

    repo = tmp_path / "repo"
    shutil.copytree(FRAPPE_APP, repo / "frappe_app")
    base = committed(repo, {".ontofactory/config.toml": '[ontology]\ndoctype_sources = ["frappe_app"]\n'})
    asked = Decision(reply)
    decision, _ = route_at(Inputs(repo, tmp_path), base, "T-1", text, [], "md1", client=asked)
    line = {"kind": "decision", "rule": "route", "verdict": decision.lane, "acted": True, "issue": 1, "base": base,
            "backend": "md", "lane_source": decision.lane_source, "issue_text": text,
            "issue_sha256": attempts.sha256(text), "probabilities": route_record(decision)["probabilities"],
            **decision.provenance}
    return repo, line, asked


def md_route_line(tmp_path):
    """A route line of backend md whose Decision-1.1 proof raises the keyword rule's test."""
    repo, line, asked = md_line(tmp_path, FIELD, REPLY)
    assert [fact["doctype"] for fact in asked.states[0]["facts"]] == ["Field Order"]
    assert (line["verdict"], line["lane_source"], line["keyword_lane"], line["answered_by"]["lane"]) == (
        "proof", "router", "test", "md1")
    return repo, line


def test_replay_recomputes_a_decision_route_line_from_its_recorded_reply(tmp_path, capsys, monkeypatch):
    """Replay never calls Decision-1.1. For a route line of backend md it rebuilds the state at the line's base,
    requires its digest to be the one the line records, and feeds the recorded reply through the same policy, so the
    lane, its lane_source and the probabilities match. A line whose state digest is not the rebuilt state's is a
    MISMATCH that names the state; --lean gives the keyword rule's lane."""
    from ontofactory.router.md1 import Md1Client

    repo, line = md_route_line(tmp_path)
    monkeypatch.setattr(Md1Client, "from_env", classmethod(lambda *a, **k: pytest.fail("replay builds no client")))
    monkeypatch.setattr(Md1Client, "ask", lambda *a, **k: pytest.fail("replay calls no decision service"))
    log = write(tmp_path / "attempts.jsonl", line, {**line, "state_sha256": "0" * 64})
    assert replay(repo, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "1 match" and out[1].startswith("2 MISMATCH backend md: the state") and "0" * 64 in out[1]
    assert replay(repo, log, "--lean") == 0
    assert capsys.readouterr().out.split() == ["1", "test", "2", "test"]


def test_replay_flags_a_decision_route_line_whose_reply_was_changed(tmp_path, capsys):
    """The recorded reply is the evidence the lane rests on: a line whose reply was changed recomputes to another lane
    and other probabilities, so it is a MISMATCH."""
    repo, line = md_route_line(tmp_path)
    md = json.loads(json.dumps(line["md"]))
    md["answers"]["lane"] = {"proof": 0.05, "test": 0.05, "human": 0.9}
    log = write(tmp_path / "attempts.jsonl", {**line, "md": md})
    assert replay(repo, log) == 1
    out = capsys.readouterr().out
    assert out.startswith("1 MISMATCH ") and "verdict human (recorded proof)" in out, out
    assert "lane.human 0.9 (recorded 0.05)" in out


DISCOUNT = ("Approve big discounts on field orders\n\n"
            "The Field Sales Manager approves any discount above 10 percent.")  # the keyword rule says proof
TEST_REPLY = {**REPLY, "answers": {**REPLY["answers"], "lane": {"proof": 0.05, "test": 0.9, "human": 0.05},
                                   "touches_money_or_access": {"yes": 0.1, "no": 0.9}}}


def test_replay_checks_the_decision_route_line_a_downgrade_line_rests_on(tmp_path, capsys):
    """A router-downgrade line is recomputed from the route line before it, and a route line of backend md is checked
    there as it is checked alone. With the state rebuilt the same, both lines match. With --ontology naming an empty
    ontology the state differs, and both are an ERROR, never a verdict from a reply that answered another state. A
    recorded reply whose error is set, or that has no usable answer, makes both a MISMATCH, never a traceback."""
    from ontofactory.router.policy import DOWNGRADE, RULE_VERSION

    repo, route, _ = md_line(tmp_path, DISCOUNT, TEST_REPLY)
    assert (route["verdict"], route["lane_source"], route["router_lane"], route["keyword_lane"]) == (
        "proof", "keyword", "test", "proof")
    down = {"kind": "decision", "rule": DOWNGRADE, "verdict": "test", "acted": False, "base": route["base"],
            "lane": "proof", "rule_version": RULE_VERSION}
    log = write(tmp_path / "attempts.jsonl", route, down)
    assert replay(repo, log) == 0
    assert capsys.readouterr().out.splitlines() == ["1 match", "2 match"]

    empty = tmp_path / "ontology.json"
    empty.write_text(json.dumps(EMPTY_ONTOLOGY), encoding="utf-8")
    assert replay(repo, log, "--ontology", str(empty)) == 1
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in out] == [["1", "ERROR"], ["2", "ERROR"]], out

    failed = {**route, "md": {**route["md"], "error": "HTTPError 403 PermissionDenied"}}
    unusable = {**route, "md": {**route["md"], "answers": dict.fromkeys(route["md"]["answers"])}}
    log = write(tmp_path / "failed.jsonl", failed, down, unusable, down)
    assert replay(repo, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in out] == [[str(n), "MISMATCH"] for n in (1, 2, 3, 4)], out
    assert "no Decision-1.1 reply without an error" in out[1] and "no usable answer" in out[3], out


def test_replay_names_a_changed_snapshot_before_the_state_of_a_decision_route_line(tmp_path, capsys):
    """The snapshot digest is compared first, so a refreshed .ontofactory/upstream/, which changes the ontology and so
    the state, is named as the cause of a decision route line's mismatch, as it is for a local one."""
    repo, line = md_route_line(tmp_path)
    log = write(tmp_path / "attempts.jsonl", {**line, "upstream_sha256": "0" * 64, "state_sha256": "1" * 64})
    assert replay(repo, log) == 1
    out = capsys.readouterr().out
    assert out.startswith("1 MISMATCH backend md: the .ontofactory/upstream/ snapshot") and "0" * 64 in out, out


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
