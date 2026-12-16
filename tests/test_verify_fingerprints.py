"""Fingerprints of failed verify attempts (#57): each fix line names the fingerprint of the failed attempt it fixes,
built from the check that failed, the first failing test id and the first exception type. `ontofactory metrics` counts
each fingerprint, and a verify that gives up says how many attempts had the last one. The runner runs on the sandbox
of test_lifecycle_runner.py, with a [tests] command that prints what `python -m pytest -q` (runner.SUITE) prints."""

import json
import sys

import pytest

from ontofactory.cli import main as cli_main
from ontofactory.lifecycle import attempts
from test_lifecycle_runner import COMMIT, f, factory_checkout, log_lines, posix, sandbox, statuses  # noqa: F401

TEST_LANE = {"lane": "test", "work_type": "chore", "load_graph": False, "abstained": False}
SUBMIT, CANCEL = "tests/test_orders.py::test_submit", "tests/test_orders.py::test_cancel"
GREEN = ("4 passed in 0.12s", 0)
PLAYS = ("import json, pathlib, sys\n"  # prints the next (output, exit code) of its plan, the last one again at the end
         "plan = pathlib.Path(sys.argv[1])\n"
         "runs = json.loads(plan.read_text(encoding='utf-8'))\n"
         "plan.write_text(json.dumps(runs[1:] or runs), encoding='utf-8')\n"
         "print(runs[0][0])\n"
         "sys.exit(runs[0][1])\n")


def red(*failures, passed=2, seconds="0.12"):
    """(output, exit code) of a pytest -q run in which each (test id, exception type, message, line) fails, in order."""
    out = ["F" * len(failures) + "." * passed + "  [100%]", "=" * 30 + " FAILURES " + "=" * 30]
    for test, exc, message, line in failures:
        path, _, name = test.partition("::")
        out += [f"{'_' * 30} {name} {'_' * 30}", "", f"    def {name}():", ">       approve(order)", "",
                f"E       {exc}: {message}", "", f"{path}:{line}: {exc}"]
    out += ["=" * 25 + " short test summary info " + "=" * 25,
            *(f"FAILED {test} - {exc}: {message}" for test, exc, message, _ in failures),
            f"{len(failures)} failed, {passed} passed in {seconds}s"]
    return "\n".join(out), 1


def suite(f, *runs):
    """The repository tests print runs[0] on their first run, runs[1] on the next, and the last run after that."""
    plan, script = f.tmp / "suite-runs.json", f.tmp / "scripts" / "plays.py"
    plan.write_text(json.dumps(runs), encoding="utf-8")
    script.write_text(PLAYS, encoding="utf-8")
    f.config.tests.command = f'"{posix(sys.executable)}" "{posix(script)}" "{posix(plan)}"'


def fingerprints(f, item="LFS-1"):
    """The fingerprint on each fix line of the item, oldest first."""
    lines = [r for r, _ in log_lines(f) if r["kind"] == "agent" and r["role"] == "fix" and r["item"] == item]
    assert lines, f"{item} has no fix line"
    found = [r.get("fingerprint") for r in lines]
    assert all(isinstance(x, str) and x for x in found), f"each fix line needs a fingerprint, got {found}"
    return found


def fingerprint_counts(node, names):
    """Each (attempts, items) pair the metrics output gives a fingerprint in names: an object under the fingerprint as
    its key, or an object that holds the fingerprint as a value."""
    found, stack = {name: [] for name in names}, [node]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key in found and isinstance(value, dict):
                    found[key].append((value.get("attempts"), value.get("items")))
                if isinstance(value, str) and value in found:
                    found[value].append((node.get("attempts"), node.get("items")))
                stack.append(value)
    return found


def test_attempts_that_fail_on_one_test_with_one_exception_type_share_a_fingerprint(f):
    """Attempts 1 and 2 fail first on one test with one exception type, but the message, the line and the rest of the
    output differ: one fingerprint. Attempt 3 fails first on another test, with the same exception type: another."""
    f.route = TEST_LANE
    f.config.pdd.max_fix_attempts = 3
    suite(f, red((SUBMIT, "KeyError", "'SO-7'", 6)),
          red((SUBMIT, "KeyError", "'SO-9 has no price list'", 11), passed=5, seconds="0.31"),
          red((CANCEL, "KeyError", "'SO-7'", 6), (SUBMIT, "KeyError", "'SO-7'", 6)), GREEN)
    item = f.runner().run("LFS-1", issue=1, stop_after="verify")
    assert statuses(item)[-1] == ("verify", "passed"), item.stage("verify").evidence
    first, second, third = fingerprints(f)
    assert first == second
    assert third != first


def test_a_fingerprint_holds_no_exception_message_or_output_text(f):
    """The fingerprint keeps no word of the exception message, no line number and no other text of the output."""
    f.route = TEST_LANE
    suite(f, red((SUBMIT, "KeyError", "'SO-7 needs a Sales Manager'", 47)), GREEN)
    item = f.runner().run("LFS-1", issue=1, stop_after="verify")
    assert statuses(item)[-1] == ("verify", "passed"), item.stage("verify").evidence
    (fp,) = fingerprints(f)
    for text in ("SO-7", "Sales Manager", "approve", ":47", "FAILURES", "summary", "passed"):
        assert text.lower() not in fp.lower(), f"{text!r} is in the fingerprint {fp!r}"


def test_metrics_lists_each_fingerprint_with_its_number_of_attempts_and_items(f, capsys):
    """LFS-1 fails twice on test_submit; LFS-2 fails once on test_submit, then once on test_cancel. Both then pass, so
    each failed attempt has a fix line."""
    f.route = TEST_LANE
    suite(f, red((SUBMIT, "KeyError", "'SO-7'", 6)), red((SUBMIT, "KeyError", "'SO-8'", 6)), GREEN)
    f.runner().run("LFS-1", issue=1, stop_after="verify")
    suite(f, red((SUBMIT, "KeyError", "'SO-9'", 6)), red((CANCEL, "KeyError", "'SO-9'", 9)), GREEN)
    f.runner().run("LFS-2", issue=2, stop_after="verify")
    (submit, again), (shared, cancel) = fingerprints(f, "LFS-1"), fingerprints(f, "LFS-2")
    assert submit == again == shared != cancel
    capsys.readouterr()
    assert cli_main(["metrics", "--repo", str(f.repo)]) == 0
    found = fingerprint_counts(json.loads(capsys.readouterr().out), (submit, cancel))
    assert (3, 2) in found[submit], found
    assert (1, 1) in found[cancel], found


@pytest.mark.parametrize("lane, tests, count", [("test", (SUBMIT, SUBMIT, SUBMIT), 3),
                                                ("proof", (SUBMIT, SUBMIT, SUBMIT), 3),
                                                ("test", (CANCEL, SUBMIT, SUBMIT), 2)])
def test_a_verify_that_gives_up_says_how_many_attempts_had_the_last_fingerprint(f, lane, tests, count):
    """max_fix_attempts is 2, so verify gives up after its third failed attempt, which has no fix line. The evidence
    says `<count> attempt(s) had fingerprint <the last fingerprint>`: 3 when every attempt failed on one test."""
    suite(f, *(red((test, "KeyError", f"'SO-{n}'", 6 + n)) for n, test in enumerate(tests)))
    if lane == "test":
        f.route = TEST_LANE
        item = f.runner().run("LFS-1", issue=1, stop_after="verify")
    else:
        item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    evidence = item.stage("verify").evidence
    last = fingerprints(f)[-1]  # attempt 3 has no fix line, and its first failing test is the one of attempt 2
    assert f"{count} attempt(s) had fingerprint {last}" in evidence, evidence


def test_replay_and_the_log_checks_pass_on_a_log_whose_fix_lines_have_fingerprints(f, tmp_path, capsys):
    """A proof-lane item fails its repository tests once, then passes verify. Every line passes the log checks
    (attempts.problems, the hash chain), and every decision line replays to match. The sandbox routes with a fake
    router, so its route line, which comes before any fix line, is left out of replay."""
    suite(f, red((SUBMIT, "KeyError", "'SO-7'", 6)), GREEN)
    f.runner().run("LFS-1", issue=1)
    f.answer_cards()
    item = f.runner().run("LFS-1", stop_after="verify")
    assert statuses(item)[-1] == ("verify", "passed"), item.stage("verify").evidence
    assert len(fingerprints(f)) == 1
    lines = [rec for rec, _ in log_lines(f)]
    assert {rec["seq"]: attempts.problems(rec) for rec in lines} == {rec["seq"]: [] for rec in lines}
    record = tmp_path / "record" / "attempts.jsonl"
    record.parent.mkdir()
    record.write_bytes((f.repo / "factory-runs" / "attempts.jsonl").read_bytes())
    capsys.readouterr()
    cli_main(["replay", "--repo", str(f.repo), "--record", str(record), "--item", "LFS-1", "--at", COMMIT])
    out = capsys.readouterr().out.splitlines()
    decided = [r["seq"] for r in lines if r["kind"] == "decision" and r["rule"] != "route"]
    assert decided and [line for line in out if int(line.split()[0]) in decided] == [f"{n} match" for n in decided]
