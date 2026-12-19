"""Held-out tests (#60) past the acceptance tests in test_heldout_tests.py: the default repository tests ignore
[tests] heldout_paths, so a held-out failure reaches no fix prompt; the agent cell's copy matches held-out paths as
literal paths, without case on Windows only; and replay judges a held-out line from the exit code and counts it
records."""

import os

from test_engine_cell import checkout
from test_lifecycle_runner import f, factory_checkout, sandbox  # noqa: F401  (fixtures)
from test_replay import BASE, replay, write

from ontofactory.engine import claude


def test_the_default_suite_ignores_held_out_paths(f):
    """With [tests] command empty, verify runs this interpreter's pytest from the repository root, which would collect
    a held-out folder, and a failure there would reach the fix agent as a failing test."""
    f.config.engine.cell, f.config.tests.command, f.config.tests.heldout_paths = True, "", ["heldout/"]
    for rel, text in {"tests/test_ok.py": "def test_ok():\n    pass\n",
                      "heldout/test_hidden.py": "def test_hidden():\n    assert False, 'HELD-OUT-7f3a9c'\n"}.items():
        (f.repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (f.repo / rel).write_text(text)
    passed, summary, shown, detail, _ = f.runner()._repo_tests()
    assert passed and "1 passed" in summary and "HELD-OUT" not in summary + detail, summary
    assert shown.endswith(" --ignore=heldout/")


def test_the_cells_copy_matches_held_out_paths_as_literal_paths(tmp_path):
    """A bracket in a held-out path is no pattern: tests/test_[a].py leaves out that file and not tests/test_a.py. On
    Windows a held-out path matches without case, as the path guard compares paths there."""
    repo, work = checkout(tmp_path), tmp_path / "work"
    for rel in ("tests/test_[a].py", "tests/test_a.py", "heldout/test_hidden.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("def test():\n    pass\n")
    work.mkdir()
    copied = claude.copy_checkout(repo, work, ["tests/test_[a].py", "HeldOut/"])
    assert sorted(copied) == ["app.py", *([] if os.name == "nt" else ["heldout/test_hidden.py"]), "tests/test_a.py"]


def test_replay_judges_a_held_out_line_from_its_exit_code_and_counts(tmp_path, capsys):
    """Replay runs no held-out test. A run that exited 0 with no test passed fails, as verify judges the repository
    tests, and so does one that never started."""
    def held_out(verdict, exit_code, counts):
        return {"kind": "decision", "rule": "held-out", "verdict": verdict, "acted": True, "rule_version": 1,
                "commit": BASE, "exit_code": exit_code, "counts": counts}

    log = write(tmp_path / "attempts.jsonl", held_out("pass", 0, {"passed": 5}),
                held_out("fail", 1, {"passed": 3, "failed": 2}), held_out("fail", None, None),
                held_out("pass", 1, {"passed": 3, "failed": 2}),  # a forged verdict
                held_out("pass", 0, {}))  # exited 0, but no test ran
    assert replay(tmp_path, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out == ["1 match", "2 match", "3 match", "4 MISMATCH verdict fail (recorded pass)",
                   "5 MISMATCH verdict fail (recorded pass)"]
