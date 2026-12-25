"""Held-out tests (#60) past the acceptance tests in test_heldout_tests.py: the default repository tests ignore
[tests] heldout_paths, so a held-out failure reaches no fix prompt; no prompt names a held-out path; the agent cell's
copy and the prove cell's copy leave the held-out paths out, matched as literal paths, without case on Windows only;
verify puts back a held-out file that code it ran changed, under its own name, also when verify fails, breaks or would
escalate first, and fails for a person; no commit takes a change under a held-out path, with a Bend lease too; the
change check reads a nested repository's files; what the held-out command writes into the checkout is put back, each
.gitignore as it was first, under any case and never through a link, also when the held-out line cannot be posted,
and a clean-up that fails keeps the held-out line; the held-out command writes no bytecode; config loading refuses a
held-out path that git, the path guard and the cell copies could match differently; pytest's colour codes do not hide
the counts; replay judges a held-out line from the exit code and counts it records; verify's runs at the base set
aside only an unstaged edit that verify found when it started, and refuse a staged one; and verify puts back each
held-out file alone, as it found it, and names one that cannot go back, with a copy in git. A link or a file in a
held-out folder's place stays out of the commits. At verify's last check, a held-out path that cannot be read stays as
it is and is named, and the others go back. There and in the clean-up after the held-out command, a new link or
junction goes, and nothing is written or removed through one. A clean-up that stops names the paths that are not back,
also when the held-out line cannot be posted, and Ctrl-C in the held-out command carries a note when the clean-up
fails. The notes fit in the stage evidence. A candidate test that changes a held-out file fails verify, and a person's
edit goes back through no new link and never hides Ctrl-C or why verify failed. .GITIGNORE counts as .gitignore only
where git reads it. The cells' copies take no held-out file through a link, and no file in a held-out folder's place.
What a person changed under a held-out path, and did not commit, does not count as the branch weakening its tests."""

import contextlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_engine_cell import checkout
from test_heldout_tests import HIDDEN, MARKER, PRIVATE, held_out, held_out_lines, run_in
from test_lifecycle_prover import toy_repo
from test_lifecycle_runner import (  # noqa: F401  (fixtures)
    f, factory_checkout, git, posix, prompts, sandbox, statuses,
)
from test_replay import BASE, replay, write

from ontofactory.config import ConfigError, from_dict
from ontofactory.engine import claude
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.runner import PROMPTS_DIR, PddProver, StageError

TAMPER = (  # [tests] command: agent-written code that rewrites an ignored held-out file, then the sandbox's suite
    "import pathlib, runpy, sys\n"
    "pathlib.Path('heldout/private_cases.py').write_text('CASES = []\\n')\n"
    "runpy.run_path(sys.argv[1], run_name='__main__')\n")
REPORTER = (  # [tests] heldout_command: the held-out tests, then a report in the checkout and a tracked file changed
    "import pathlib, runpy, sys\n"
    "sys.argv = sys.argv[1:]\n"
    "try:\n"
    "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
    "finally:\n"
    f"    pathlib.Path('report.xml').write_text('{MARKER}')\n"
    "    pathlib.Path('app/discount.py').write_text('changed by the held-out tests')\n")
PLANT = (  # [tests] command: agent-written code that adds a file under the held-out path, then the sandbox's suite
    "import pathlib, runpy, sys\n"
    "pathlib.Path('heldout').mkdir(exist_ok=True)\n"
    "pathlib.Path('heldout/results.xml').write_text('planted')\n"
    "runpy.run_path(sys.argv[1], run_name='__main__')\n")
LOOSEN = (  # [tests] heldout_command: changes the rules that hide a person's files, then runs the held-out tests
    "import pathlib, runpy, sys\n"
    "pathlib.Path('.gitignore').write_text('')\n"
    "pathlib.Path('logs/.gitignore').write_text('!history.log\\n')\n"
    "pathlib.Path('cache/.gitignore').write_text('')\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n")
RENAME = (  # [tests] command: agent-written code that gives a held-out file another case, then the sandbox's suite
    "import os, runpy, sys\n"
    "os.rename('heldout/Cases.csv', 'heldout/cases.csv')\n"
    "runpy.run_path(sys.argv[1], run_name='__main__')\n")
RECASE = (  # [tests] heldout_command: gives a folder another case, then runs the held-out tests
    "import os, runpy, sys\n"
    "os.rename('Cache', 'cache.tmp')\n"
    "os.rename('cache.tmp', 'cache')\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n")
RELINK = (  # [tests] heldout_command: makes cache/.gitignore a link to a file outside the checkout, then the tests
    "import os, runpy, sys\n"
    "os.remove('cache/.gitignore')\n"
    "os.symlink(sys.argv[1], 'cache/.gitignore')\n"
    "sys.argv = sys.argv[2:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n")


def tamper(f):
    """An ignored held-out data file, and a [tests] command that rewrites it (TAMPER) before the sandbox's suite."""
    (f.repo / ".gitignore").write_text("heldout/private_*.py\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "ignore the private cases")
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "private_cases.py").write_text(PRIVATE)
    (script := f.tmp / "scripts" / "tamper.py").write_text(TAMPER)
    f.config.tests.command = f'"{posix(sys.executable)}" "{posix(script)}" "{posix(f.tmp / "scripts" / "suite.py")}"'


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


def test_no_prompt_names_a_held_out_path(f, monkeypatch):
    """The path guard's note and the test command note leave the held-out paths out, so no agent learns where the
    tests it cannot see live; the guard still refuses them. A protected path under a held-out path is left out too.
    Every prompt is rendered from the real templates too, and the item passes verify, so each stage's prompt is seen."""
    rendered, fill = [], runner_mod.render_template

    def real_template_too(name, values, required=("ontology_brief",), prompts_dir=PROMPTS_DIR):
        rendered.append(fill(name, values, required, PROMPTS_DIR)[0])
        return fill(name, values, required, prompts_dir)

    monkeypatch.setattr(runner_mod, "render_template", real_template_too)
    (f.repo / ".gitignore").write_text("__pycache__/\n")  # the default suite is real pytest, which writes bytecode
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "ignore bytecode")
    held_out(f, "pass")
    f.config.tests.command = ""  # the default suite, run with --ignore=heldout/
    f.config.project.protected_paths = ["heldout/test_secret.py", "heldout"]
    item = f.through_decide()
    assert item.stage("verify").status == "passed", item.stage("verify").evidence
    assert [line["verdict"] for line in held_out_lines(f)] == ["pass"]
    seen = [c.prompt for c in f.engine.calls] + rendered
    assert rendered and [c.name for c in f.engine.calls if c.name == "fix"]
    assert not [p for p in seen if "heldout" in p.lower()]
    assert "heldout/" in f.runner()._code_rules(item)["forbidden"]


def test_verify_fails_for_a_person_when_code_it_ran_changed_a_held_out_file(f):
    """Code that verify runs on the host can reach the held-out files. Here the repository tests rewrite an ignored
    held-out data file: verify puts it back and fails before the held-out tests run, and names the file, so a retry
    starts from the person's file and not from the changed one."""
    runs = held_out(f, "pass")
    tamper(f)
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    evidence = item.stage("verify").evidence
    assert "heldout/private_cases.py" in evidence and "put them back" in evidence, evidence
    assert not runs.exists() and held_out_lines(f) == [] and "verified_sha" not in item.metrics
    assert (f.repo / "heldout" / "private_cases.py").read_text() == PRIVATE


def test_the_change_check_reads_the_files_of_a_nested_repository(f):
    """A person may keep the held-out tests in a repository of their own, cloned under a held-out path. git lists only
    that folder, so the change check reads the files from the file system, without .git and bytecode. On Windows it
    finds them under any case of the configured path, as the path guard compares paths there."""
    held_out(f, "pass")
    (nested := f.repo / "heldout").mkdir()
    git(nested, "init", "-q")
    (nested / "test_hidden.py").write_text(HIDDEN)
    (nested / "__pycache__").mkdir()
    (nested / "__pycache__" / "test_hidden.cpython-313.pyc").write_bytes(b"\0")
    before = f.runner()._held_out_files()
    assert list(before) == ["heldout/test_hidden.py"]
    (nested / "test_hidden.py").write_text("def test_rounding():\n    pass\n")
    assert f.runner()._held_out_files() != before
    if os.name == "nt":
        f.config.tests.heldout_paths = ["HeldOut/"]
        assert list(f.runner()._held_out_files()) == ["HeldOut/test_hidden.py"]


def test_what_the_held_out_command_writes_into_the_checkout_is_put_back(f):
    """A report that the held-out command leaves in the checkout would reach the next agent cell's copy and the next
    commit, with held-out output in it. A tracked file it changes is put back too."""
    runs = held_out(f, "fail")
    (reporter := f.tmp / "scripts" / "reporter.py").write_text(REPORTER)
    tests = f.tmp / "scripts" / "held_out.py"
    argv = (sys.executable, reporter, tests, runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " fail"
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert [line["counts"] for line in held_out_lines(f)] == [{"passed": 3, "failed": 2}]
    assert not (f.repo / "report.xml").exists()
    assert "changed by the held-out tests" not in (f.repo / "app" / "discount.py").read_text()


def test_no_commit_takes_a_file_that_code_verify_ran_added_under_a_held_out_path(f):
    """Verify commits its receipt before the held-out tests run. A file that the repository tests added under a
    held-out path stays out of that commit, because verify cannot put a committed file back."""
    held_out(f, "pass")
    (plant := f.tmp / "scripts" / "plant.py").write_text(PLANT)
    f.config.tests.command = f'"{posix(sys.executable)}" "{posix(plant)}" "{posix(f.tmp / "scripts" / "suite.py")}"'
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert "heldout/results.xml" in item.stage("verify").evidence, item.stage("verify").evidence
    assert not (f.repo / "heldout" / "results.xml").exists()
    assert git(f.repo, "log", "--all", "--format=%h", "--", "heldout") == ""


def test_a_verify_that_fails_first_puts_back_a_held_out_file_that_code_it_ran_changed(f):
    """Here the fix loop gives up before the held-out tests can run. The changed file goes back all the same, so the
    next verify does not take it for the person's file."""
    held_out(f, "pass")
    tamper(f)
    f.config.pdd.max_fix_attempts = 0
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    evidence = item.stage("verify").evidence
    assert "heldout/private_cases.py" in evidence and "still failing" in evidence, evidence
    assert (f.repo / "heldout" / "private_cases.py").read_text() == PRIVATE


def test_a_held_out_command_that_changes_gitignore_files_leaves_the_files_they_hid(f):
    """The clean-up compares what git sees, and .gitignore files decide that. So each .gitignore first gets its content
    from before the command back, seen by git or not, and each new one goes. Else a person's file that a changed rule
    stopped hiding would look new and be removed: notes.txt behind a loosened rule, a nested .gitignore that the root
    rule hid, history.log behind a new rule that the root rule hides once it is back, and cache/data.bin behind a
    .gitignore that hides itself."""
    rules = "notes.txt\nreports/\nlogs/.gitignore\nlogs/history.log\n"
    (f.repo / ".gitignore").write_text(rules)
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "ignore a person's files")
    person = {"notes.txt": "a person's notes", "reports/.gitignore": "*.csv\n", "reports/history.csv": "a history",
              "logs/history.log": "a person's log", "cache/.gitignore": "*\n", "cache/data.bin": "a person's cache"}
    for rel, text in person.items():
        (f.repo / rel).parent.mkdir(exist_ok=True)
        (f.repo / rel).write_text(text)
    runs = held_out(f, "pass")
    (loosen := f.tmp / "scripts" / "loosen.py").write_text(LOOSEN)
    argv = (sys.executable, loosen, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    item = f.through_decide()
    assert item.stage("verify").status == "passed", item.stage("verify").evidence
    assert {rel: (f.repo / rel).read_text() if (f.repo / rel).exists() else None for rel in person} == person
    assert not (f.repo / "logs" / ".gitignore").exists() and (f.repo / ".gitignore").read_text() == rules


@pytest.mark.skipif(os.name != "nt", reason="only there do both spellings name one file")
def test_a_held_out_command_that_gives_a_folder_another_case_leaves_its_files(f):
    """On Windows Cache/.gitignore and cache/.gitignore name one file. Writing the old spelling back and then removing
    the new one would remove the rule, and then the person's file that it hid."""
    (f.repo / "Cache").mkdir()
    (f.repo / "Cache" / ".gitignore").write_text("*\n")
    (f.repo / "Cache" / "history.log").write_text("a person's history")
    runs = held_out(f, "pass")
    (recase := f.tmp / "scripts" / "recase.py").write_text(RECASE)
    argv = (sys.executable, recase, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    item = f.through_decide()
    assert item.stage("verify").status == "passed", item.stage("verify").evidence
    assert (f.repo / "cache" / "history.log").read_text() == "a person's history"
    assert (f.repo / "cache" / ".gitignore").read_text() == "*\n"


def test_the_clean_up_replaces_a_gitignore_link_and_writes_nothing_through_it(f):
    """Code that the held-out command runs can make a .gitignore a link to a file outside the checkout. The clean-up
    removes the link and writes the rule back as a file, so it changes nothing outside."""
    (outside := f.tmp / "outside.txt").write_text("a file outside the checkout")
    try:
        (f.tmp / "link-probe").symlink_to(outside)
    except OSError:
        pytest.skip("this machine cannot make links")
    (f.repo / "cache").mkdir()
    (f.repo / "cache" / ".gitignore").write_text("*\n")
    (f.repo / "cache" / "data.bin").write_text("a person's cache")
    runs = held_out(f, "pass")
    (relink := f.tmp / "scripts" / "relink.py").write_text(RELINK)
    argv = (sys.executable, relink, outside, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    item = f.through_decide()
    assert item.stage("verify").status == "passed", item.stage("verify").evidence
    assert outside.read_text() == "a file outside the checkout"
    assert not (f.repo / "cache" / ".gitignore").is_symlink()
    assert (f.repo / "cache" / ".gitignore").read_text() == "*\n"
    assert (f.repo / "cache" / "data.bin").read_text() == "a person's cache"


@pytest.mark.parametrize("error", [PermissionError(13, "Access is denied", "report.xml"),
                                   runner_mod.StageError("git checkout HEAD -- report.xml failed: index.lock exists")],
                         ids=["read-only", "git"])
def test_a_clean_up_that_fails_after_the_held_out_tests_keeps_their_line(f, monkeypatch, error):
    """On Windows, a read-only report that the held-out command leaves cannot be removed, and git can fail to check a
    file out. The held-out line is logged all the same, and verify fails for a person with the reason."""
    held_out(f, "pass")

    def stuck(self, before):
        raise error

    monkeypatch.setattr(runner_mod.Runner, "_undo", stuck)
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert [line["verdict"] for line in held_out_lines(f)] == ["pass"]
    assert "report.xml" in item.stage("verify").evidence, item.stage("verify").evidence


def test_a_held_out_line_that_cannot_be_posted_leaves_no_output_behind(f, monkeypatch):
    """GitHub can refuse the status of the held-out line once the line is written. The clean-up has run by then, so
    what the held-out command wrote reaches no later commit or agent copy."""
    runs = held_out(f, "pass")
    (reporter := f.tmp / "scripts" / "reporter.py").write_text(REPORTER)
    argv = (sys.executable, reporter, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    log = runner_mod.Runner._log

    def refused(self, item, kind, **fields):
        log(self, item, kind, **fields)
        if fields.get("rule") == runner_mod.HELD_OUT:
            raise RuntimeError("GitHub refused the status")

    monkeypatch.setattr(runner_mod.Runner, "_log", refused)
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert [line["verdict"] for line in held_out_lines(f)] == ["pass"]
    assert not (f.repo / "report.xml").exists()


def test_a_test_lane_verify_fails_before_it_escalates_when_a_held_out_file_changed(f, monkeypatch):
    """R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane, which removes verify. A held-out
    file that code verify ran changed fails verify before that, for a person, and goes back."""
    runs = held_out(f, "pass")
    tamper(f)
    monkeypatch.setattr(runner_mod.Runner, "_check", lambda self, item: ({"R-MONEY": ["a money change"]}, "checked"))
    item = run_in(f, "test")
    assert statuses(item)[-1] == ("verify", "failed")
    assert "heldout/private_cases.py" in item.stage("verify").evidence, item.stage("verify").evidence
    assert item.route["lane"] == "test" and not runs.exists()
    assert (f.repo / "heldout" / "private_cases.py").read_text() == PRIVATE


def test_a_verify_that_breaks_puts_back_a_held_out_file_that_code_it_ran_changed(f, monkeypatch):
    """An error that is no stage failure can end verify too, such as GitHub refusing a status. The changed held-out
    file goes back all the same, and the evidence names it with the error."""
    held_out(f, "pass")
    tamper(f)

    def broken(self, item):
        raise OSError("the check could not start")

    monkeypatch.setattr(runner_mod.Runner, "_check", broken)
    item = run_in(f, "test")
    assert statuses(item)[-1] == ("verify", "failed")
    evidence = item.stage("verify").evidence
    assert "heldout/private_cases.py" in evidence and "OSError: the check could not start" in evidence, evidence
    assert (f.repo / "heldout" / "private_cases.py").read_text() == PRIVATE


def test_a_held_out_file_given_another_case_goes_back_under_its_name(f):
    """On Windows both names are one file. Writing the old name back and then removing the new name would remove the
    person's file, so a path that was not there goes first."""
    held_out(f, "pass")
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "Cases.csv").write_text("a person's cases")
    (rename := f.tmp / "scripts" / "rename.py").write_text(RENAME)
    f.config.tests.command = f'"{posix(sys.executable)}" "{posix(rename)}" "{posix(f.tmp / "scripts" / "suite.py")}"'
    f.config.pdd.max_fix_attempts = 0
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert os.listdir(f.repo / "heldout") == ["Cases.csv"]
    assert (f.repo / "heldout" / "Cases.csv").read_text() == "a person's cases"


def test_the_held_out_command_writes_no_bytecode(f):
    """A held-out path can be one file. pytest would cache its compiled test beside it, in a __pycache__ folder under
    no held-out path, where the next commit and agent copy could take it."""
    held_out(f)
    (script := f.tmp / "scripts" / "no_bytecode.py").write_text(
        "import sys\nsys.exit(0 if sys.dont_write_bytecode else 1)\n")
    f.config.tests.heldout_command = f'"{posix(sys.executable)}" "{posix(script)}"'
    item = f.through_decide()
    assert item.stage("verify").status == "passed", item.stage("verify").evidence


def test_bend_commits_leave_held_out_changes_out_too(f):
    """With a Bend lease the runner's git reads pathspecs literally, but for those that it supplies to git add and git
    reset itself, so a held-out change stays out of an enrolled item's commits as well."""
    held_out(f)
    runner = f.runner()
    runner._bend_lease = object()  # _git_proc asks only whether a lease is held
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "test_new.py").write_text(HIDDEN)
    (f.repo / "notes.md").write_text("a change")
    assert runner._commit("a commit")
    assert git(f.repo, "show", "--name-only", "--format=", "HEAD").split() == ["notes.md"]


def test_held_out_counts_survive_pytest_colour_codes(f):
    """pytest --color=yes wraps the summary line in colour codes, and the held-out line must still record the counts.
    The runner takes the codes off itself, because tools/bend_eval_python.py pins the bytes of pdd/verify.py."""
    held_out(f)
    tests = f.tmp / "scripts" / "test_two.py"
    tests.write_text("def test_pass():\n    pass\n\n\ndef test_fail():\n    assert False\n")
    argv = [posix(sys.executable), "-m", "pytest", "-q", "-p", "no:cacheprovider", "--color=yes", posix(tests)]
    assert "\x1b[" in subprocess.run(argv, cwd=f.tmp, capture_output=True, text=True).stdout
    f.config.tests.heldout_command = " ".join(f'"{a}"' for a in argv)
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert [line["counts"] for line in held_out_lines(f)] == [{"failed": 1, "passed": 1}]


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


def test_the_prove_cells_copy_leaves_held_out_paths_out(tmp_path, monkeypatch):
    """contracts.py and the code it checks are agent-written and run in the prove cell, and what they print can reach
    the fix prompt, so the prove cell gets no held-out file either."""
    spec = toy_repo(tmp_path, ">")
    (tmp_path / "heldout").mkdir()
    (tmp_path / "heldout" / "test_hidden.py").write_text("def test_hidden():\n    pass\n")
    git(tmp_path, "init", "-q")
    seen = []

    def cell(self, docker, work, spec_rel, options):
        seen.append(sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()))
        return {"receipt": {}, "receipt_md": ""}

    monkeypatch.setattr(claude, "docker_cli", lambda: "docker")
    monkeypatch.setattr(PddProver, "_in_cell", cell)
    PddProver(tmp_path, cell=True, heldout_paths=["heldout/"]).prove(spec)
    assert len(seen) == 1 and "toy/discount.py" in seen[0] and not [p for p in seen[0] if p.startswith("heldout/")]


@pytest.mark.parametrize("path", ["./heldout/", "heldout\\", "/srv/heldout/", "C:/heldout/", "", ".", "heldout//x.py",
                                  "heldout/../secret.py", "tests/test_*.py", "tests/test_[a].py", "heldout./",
                                  "heldout /test_x.py", "priv\u00c9/", "heldout/\0.py"])
def test_config_loading_refuses_a_held_out_path_that_could_match_differently(path):
    """The path guard compares paths from the repository root as written, so ./heldout/ would hide the files from the
    agent cell, which git normalizes, and leave them unguarded; an empty path or . would empty the whole copy. Windows
    drops a trailing . or space, so heldout./ is heldout/ on disk and not for the guard, and git's case folding on
    Windows covers ASCII letters only."""
    with pytest.raises(ConfigError, match="heldout_paths"):
        from_dict({"engine": {"cell": True}, "tests": {"heldout_paths": [path]}})


def test_config_loading_takes_held_out_paths_from_the_repository_root():
    paths = ["heldout/", "tests/private/", "tests/test_private.py", ".hidden/cases.json"]
    assert from_dict({"engine": {"cell": True}, "tests": {"heldout_paths": paths}}).tests.heldout_paths == paths


def test_replay_judges_a_held_out_line_from_its_exit_code_and_counts(tmp_path, capsys):
    """Replay runs no held-out test. A run that exited 0 with no test passed fails, as verify judges the repository
    tests, and so does one that never started. A line whose fields have other types than the runner writes is a
    mismatch, never a crash or a pass."""
    def held_out_line(verdict, exit_code, counts):
        return {"kind": "decision", "rule": "held-out", "verdict": verdict, "acted": True, "rule_version": 1,
                "commit": BASE, "exit_code": exit_code, "counts": counts}

    log = write(tmp_path / "attempts.jsonl", held_out_line("pass", 0, {"passed": 5}),
                held_out_line("fail", 1, {"passed": 3, "failed": 2}), held_out_line("fail", None, None),
                held_out_line("pass", 1, {"passed": 3, "failed": 2}),  # a forged verdict
                held_out_line("pass", 0, {}),  # exited 0, but no test ran
                held_out_line("pass", False, {"passed": 5}), held_out_line("pass", 0, ["passed"]),
                held_out_line("pass", 0, {"passed": "5"}))
    assert replay(tmp_path, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[:5] == ["1 match", "2 match", "3 match", "4 MISMATCH verdict fail (recorded pass)",
                       "5 MISMATCH verdict fail (recorded pass)"]
    assert [line.split()[:3] for line in out[5:]] == [[str(n), "MISMATCH", "held-out:"] for n in (6, 7, 8)]


TRACKED_TAMPER = (  # [tests] command: agent-written code that rewrites tracked held-out data, then the suite
    "import pathlib, runpy, sys\n"
    "pathlib.Path('heldout/cases.json').write_text('[2]\\n')\n"
    "runpy.run_path(sys.argv[1], run_name='__main__')\n")


def test_verify_puts_back_a_tracked_held_out_file_that_code_it_ran_changed_without_a_held_out_command(f):
    """The runs at the base set aside a person's edit that verify found when it started, never a change that code
    verify ran made. That change goes back, and verify fails for a person, with [tests] heldout_command or without it
    (PR #112 review)."""
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "cases.json").write_text("[1]\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "held-out data")
    git(f.repo, "push", "-q", "origin", "main")
    held_out(f)
    (script := f.tmp / "scripts" / "tamper.py").write_text(TRACKED_TAMPER)
    f.config.tests.command = f'"{posix(sys.executable)}" "{posix(script)}" "{posix(f.tmp / "scripts" / "suite.py")}"'
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed"), statuses(item)
    assert "heldout/cases.json" in item.stage("verify").evidence
    assert (f.repo / "heldout" / "cases.json").read_text() == "[1]\n"
    assert "verified_sha" not in item.metrics


WINDOWS = pytest.mark.skipif(os.name != "nt", reason="only Windows has junctions")
KINDS = ["link", pytest.param("junction", marks=WINDOWS)]


def lead(link, target, kind="link"):
    """Make link lead to target, as a symbolic link or as a junction, which needs no special right on Windows."""
    if kind == "junction":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
        return
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("this machine cannot make links")


def committed_held_out_files(f, *names):
    for file in (f.repo / "heldout" / name for name in names):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("committed\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "held-out tests")
    held_out(f)
    return f.repo / "heldout"


def test_the_runs_at_the_base_set_aside_only_what_verify_found_and_refuse_a_staged_change(f):
    """An edit and a deletion that verify found when it started go back to HEAD for the runs and come back after, and
    a change made after verify started stays as it is, for _at_base to refuse. On Windows the config may spell the
    folder in another case than git. A staged change is refused before any run, and the index keeps it (PR #112
    review)."""
    heldout = committed_held_out_files(f, "edited.py", "deleted.py", "later.py", "staged.py")
    (heldout / "edited.py").write_text("edited\n")
    (heldout / "deleted.py").unlink()
    runner = f.runner()
    held = runner._held_out_files()
    (heldout / "later.py").write_text("changed during verify\n")
    names = ("edited.py", "deleted.py", "later.py")
    with runner._held_out_edits_aside(held):
        assert [(heldout / n).read_text() for n in names] == ["committed\n", "committed\n", "changed during verify\n"]
    assert [(heldout / n).read_text() if (heldout / n).exists() else None for n in names] == [
        "edited\n", None, "changed during verify\n"]
    if os.name == "nt":
        f.config.tests.heldout_paths = ["HeldOut/"]
        with runner._held_out_edits_aside(runner._held_out_files()):
            assert (heldout / "edited.py").read_text() == "committed\n"
        f.config.tests.heldout_paths = ["heldout/"]
    (heldout / "staged.py").write_text("staged\n")
    git(f.repo, "add", "heldout/staged.py")
    with pytest.raises(StageError, match="heldout/staged.py"):
        with runner._held_out_edits_aside(runner._held_out_files()):
            pass
    assert git(f.repo, "show", ":heldout/staged.py") == "staged"
    assert (heldout / "edited.py").read_text() == "edited\n"


def test_each_held_out_edit_goes_back_alone_and_one_that_cannot_is_named_with_a_copy(f, monkeypatch):
    """One file that cannot go back keeps no other from going back, and the error names it with the git blob that
    holds a copy. verify's own put-back, which tries again from what verify found when it started, names it too until
    it can write it (PR #112 review)."""
    heldout = committed_held_out_files(f, "a_deleted.py", "b_locked.py", "c_edited.py")
    (heldout / "a_deleted.py").unlink()
    (heldout / "b_locked.py").write_text("edited\n")
    (heldout / "c_edited.py").write_text("edited\n")
    runner = f.runner()
    held = runner._held_out_files()
    real = Path.write_bytes

    def locked(self, data):
        if self.name == "b_locked.py":
            raise PermissionError(13, "locked", str(self))
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", locked)
    with pytest.raises(StageError, match="heldout/b_locked.py") as caught:
        with runner._held_out_edits_aside(held):
            pass
    assert not (heldout / "a_deleted.py").exists() and (heldout / "c_edited.py").read_text() == "edited\n"
    copy = re.search(r"git cat-file -p (\w+)", str(caught.value)).group(1)
    assert git(f.repo, "cat-file", "-p", copy) == "edited"
    assert "could not put back heldout/b_locked.py" in runner._put_back_held_out(held)
    monkeypatch.undo()
    assert "heldout/b_locked.py" in runner._put_back_held_out(held)
    assert (heldout / "b_locked.py").read_text() == "edited\n"


def test_verify_puts_back_a_held_out_file_as_it_found_it_never_from_head(f):
    """A tracked held-out file that a person deleted, and that code verify ran wrote again, goes again: the put-back
    works from what verify found when it started and checks nothing out from HEAD (PR #112 review)."""
    heldout = committed_held_out_files(f, "deleted.py")
    (heldout / "deleted.py").unlink()
    runner = f.runner()
    held = runner._held_out_files()
    (heldout / "deleted.py").write_text("written during verify\n")
    assert "heldout/deleted.py" in runner._put_back_held_out(held)
    assert not (heldout / "deleted.py").exists()


def test_the_held_out_inventory_refuses_a_folder_it_cannot_read(f, monkeypatch):
    """Files in a folder that verify could not read when it started would look new later, and the put-back would
    remove them, so a folder there that cannot be read is an error (PR #112 review)."""
    committed_held_out_files(f, "test_x.py")

    def walk(top, onerror=None, **kwargs):
        if onerror:
            onerror(PermissionError(13, "Access is denied", str(top)))
        return iter(())

    monkeypatch.setattr(runner_mod.os, "walk", walk)
    with pytest.raises(StageError, match="cannot read"):
        f.runner()._held_out_files()


@pytest.mark.parametrize("kind", [*KINDS, "file"])
def test_a_commit_leaves_out_a_link_or_a_file_in_a_held_out_folders_place(f, kind):
    """A person may keep the held-out tests outside the checkout and link their folder in. git sees only the link,
    whose target is a path on the person's machine, so it stays out of the factory's commits too, and so does a file
    of that name (PR #112 review)."""
    (outside := f.tmp / "outside").mkdir()
    (outside / "test_hidden.py").write_text(HIDDEN)
    if kind == "file":
        (f.repo / "heldout").write_text(posix(outside))
    else:
        lead(f.repo / "heldout", outside, kind)
    held_out(f)
    (f.repo / "notes.md").write_text("a change")
    assert f.runner()._commit("a commit")
    assert git(f.repo, "show", "--name-only", "--format=", "HEAD").split() == ["notes.md"]
    assert (f.repo / "heldout").is_file() if kind == "file" else (f.repo / "heldout" / "test_hidden.py").exists()


@pytest.mark.parametrize("call, path", [("walk", "heldout/sub"), ("is_file", "heldout/sub/x.py"),
                                        ("_read_bytes", "heldout/sub/x.py")], ids=["folder", "path", "file"])
def test_a_held_out_path_that_cannot_be_read_at_the_last_check_stays_as_it_is(f, monkeypatch, call, path):
    """When verify ends, a folder there that cannot be read hides which of its files changed, one that cannot be
    entered hides what a held-out path below it is, and another process can lock a file. The put-back writes and
    removes nothing there, since a write that stops halfway would leave an empty file. Another changed file goes back,
    and the note names both (PR #112 review)."""
    heldout = committed_held_out_files(f, "b.py")
    (heldout / "sub").mkdir()
    (heldout / "sub" / "x.py").write_text("a person's test\n")
    if call == "is_file":
        f.config.tests.heldout_paths = [path, "heldout/b.py"]
    owner = {"walk": runner_mod.os, "is_file": Path, "_read_bytes": runner_mod}[call]
    runner, real = f.runner(), getattr(owner, call)
    held = runner._held_out_files()
    for name in ("b.py", "sub/x.py"):
        (heldout / name).write_text("changed by code verify ran\n")

    def walk(top, onerror=None, **kwargs):
        for root, dirs, names in real(top, onerror=onerror, **kwargs):
            if Path(root).name == "sub":
                onerror(PermissionError(13, "Access is denied", root))
            else:
                yield root, dirs, names

    def denied(target, **kwargs):
        if target.name == "x.py":
            raise PermissionError(13, "Access is denied", str(target))
        return real(target, **kwargs)

    monkeypatch.setattr(owner, call, walk if call == "walk" else denied)
    note = runner._put_back_held_out(held)
    monkeypatch.undo()
    assert "heldout/b.py" in note and f"could not put back {path} (" in note, note
    assert (heldout / "b.py").read_text() == "committed\n"
    assert (heldout / "sub" / "x.py").read_text() == "changed by code verify ran\n"


@pytest.mark.parametrize("paths", [["heldout/"], ["heldout/b.py", "heldout/link.py"]], ids=["folder", "path"])
def test_a_new_link_to_nothing_under_a_held_out_path_goes(f, paths):
    """Code that verify runs can leave a link there whose target does not exist. It has no content to compare, but it
    was not there when verify started, so it goes, and verify fails and names it, also in the place of a held-out path
    that matched no file (PR #112 review)."""
    heldout = committed_held_out_files(f, "b.py")
    f.config.tests.heldout_paths = paths
    runner = f.runner()
    held = runner._held_out_files()
    lead(heldout / "link.py", heldout / "absent.py")
    assert "heldout/link.py" in runner._put_back_held_out(held)
    assert not (heldout / "link.py").is_symlink()


@pytest.mark.parametrize("kind, paths, place, stuck", [
    ("link", ["heldout/"], "heldout", False), ("link", ["heldout/"], "heldout/sub.pyc", False),
    ("link", ["heldout/sub.pyc/a.py", "heldout/sub.pyc/b.py"], "heldout", False),
    ("link", ["heldout/"], "heldout", True),
    pytest.param("junction", ["heldout/"], "heldout", False, marks=WINDOWS),
    pytest.param("junction", ["heldout/"], "heldout/sub.pyc", False, marks=WINDOWS),
    pytest.param("junction", ["heldout/sub.pyc/a.py", "heldout/sub.pyc/b.py"], "heldout", False, marks=WINDOWS),
    pytest.param("junction", ["heldout/"], "heldout/sub.pyc", True, marks=WINDOWS)])
def test_the_put_back_goes_through_no_new_link_in_a_folders_place(f, monkeypatch, kind, paths, place, stuck):
    """During verify a folder can give way to a link to another one: the held-out folder, one in it or one above it. The
    folder behind the link can hold a person's files. The link goes and the tests are back, also one with the same
    content behind the link, and nothing there changes. When the link cannot go, the note names it, and what lies below
    it stays as it is. A link is no bytecode, whatever the folder's name was (PR #112 review)."""
    heldout, outside = committed_held_out_files(f, "sub.pyc/a.py", "sub.pyc/b.py"), f.tmp / "outside"
    (behind := outside / "sub.pyc" if place == "heldout" else outside).mkdir(parents=True)
    mine = {"a.py": "committed\n", "b.py": "a person's file\n", "other.txt": "a person's file\n"}
    for name, content in mine.items():
        (behind / name).write_text(content)
    f.config.tests.heldout_paths = paths
    runner, real, link = f.runner(), runner_mod._remove, f.repo / place
    held = runner._held_out_files()
    shutil.rmtree(link)
    lead(link, outside, kind)

    def remove(path):
        if stuck and path == link:
            raise PermissionError(13, "held open", str(path))
        real(path)

    monkeypatch.setattr(runner_mod, "_remove", remove)
    note = runner._put_back_held_out(held)
    assert {p.name: p.read_text() for p in behind.iterdir()} == mine, note
    assert (link.resolve() == outside.resolve()) == stuck, note
    assert (f"could not put back {place} (held open)" in note) == stuck, note
    assert stuck or {p.name: p.read_text() for p in (heldout / "sub.pyc").iterdir()} == dict.fromkeys(
        ["a.py", "b.py"], "committed\n"), note


@pytest.mark.parametrize("kind", ["file", *KINDS])
def test_the_put_back_goes_through_no_link_in_a_files_place(f, kind):
    """A held-out file can give way to a link to a person's file or folder, and a person's own link there, to a file
    that is not made yet, can get its file. Writing the first back would go through the link, and the runner keeps no
    copy of the second. Both stay as they are, and the note names them. The clean-up after the held-out command knows
    which links are new, so there the file comes back (PR #112 review)."""
    heldout, mine = committed_held_out_files(f, "b.py"), f.tmp / "mine"
    if kind != "file":
        mine.mkdir()
    (file := mine if kind == "file" else mine / "b.py").write_text("a person's file\n")
    lead(heldout / "own.py", f.tmp / "later.py")
    runner = f.runner()
    held, state = runner._held_out_files(), runner._checkout_state()
    (heldout / "b.py").unlink()
    lead(heldout / "b.py", mine, kind)
    (f.tmp / "later.py").write_text("made by code verify ran\n")
    note = runner._put_back_held_out(held)
    assert file.read_text() == "a person's file\n" and (heldout / "own.py").is_symlink(), note
    assert "could not put back heldout/b.py (it is a link" in note and "heldout/own.py (it is a link" in note, note
    (f.tmp / "later.py").unlink()
    runner._clean_up(*state)
    assert file.read_text() == "a person's file\n" and (heldout / "own.py").is_symlink()
    assert (heldout / "b.py").read_text() == "committed\n"


@pytest.mark.parametrize("folder", ["heldout/node_modules", "node_modules"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_link_that_a_command_makes_goes_and_the_files_behind_it_stay(f, kind, folder):
    """npm links the packages of a workspace into node_modules, with junctions on Windows. git and os.walk go into a
    junction, so the package's files look new there, and removing them would remove the package (PR #112 review)."""
    committed_held_out_files(f, "a.py")
    package, link = f.repo / "packages" / "shared", f.repo / folder / "shared"
    for path in (package, link.parent):
        path.mkdir(parents=True)
    (package / "index.js").write_text("a person's file\n")
    runner = f.runner()
    held, state = runner._held_out_files(), runner._checkout_state()
    lead(link, package, kind)
    runner._clean_up(*state)
    assert (package / "index.js").read_text() == "a person's file\n" and not os.path.lexists(link)
    if folder != "node_modules":
        lead(link, package, kind)
        assert f"{folder}/shared. " in runner._put_back_held_out(held)
        assert (package / "index.js").read_text() == "a person's file\n" and not os.path.lexists(link)


@pytest.mark.parametrize("behind", ["a person's file\n", "a person's edit\n", "committed with the held-out file\n"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_clean_up_goes_through_no_new_link_in_a_folders_place(f, kind, behind):
    """The held-out command can put a link in the place of a folder. A folder that git sees comes back with a person's
    edit in it, also when the file behind the link has the same content or the committed one, for which git reports no
    change. For an ignored folder nothing tells what was in it, so the clean-up stops and names the link. Nothing behind
    either link changes (PR #112 review)."""
    (code := f.repo / "lib" / "code.py").parent.mkdir()
    code.write_text("committed with the held-out file\n")
    committed_held_out_files(f, "a.py")
    code.write_text("a person's edit\n")
    (cache := f.repo / "cache").mkdir()
    (cache / ".gitignore").write_text("*\n")
    (outside := f.tmp / "outside").mkdir()
    (outside / "code.py").write_text(behind)
    (rules := f.tmp / "rules").mkdir()
    (rules / ".gitignore").write_text("a person's file\n")
    runner = f.runner()
    state = runner._checkout_state()
    for folder, target in ((code.parent, outside), (cache, rules)):
        shutil.rmtree(folder)
        lead(folder, target, kind)
    stopped = ""
    try:
        runner._clean_up(*state)
    except StageError as exc:
        stopped = str(exc)
    assert (rules / ".gitignore").read_text() == "a person's file\n", stopped
    assert "cannot put back cache/.gitignore, because cache is a link now" in stopped
    cache.unlink()  # a person puts it right
    runner._clean_up(*state)
    assert [p.name for p in outside.iterdir()] == ["code.py"] and (outside / "code.py").read_text() == behind
    assert code.read_text() == "a person's edit\n" and (cache / ".gitignore").read_text() == "*\n"


@pytest.mark.parametrize("path", ["heldout/a.py", "lib/code.py"])
def test_the_clean_up_goes_through_no_new_link_in_a_files_place(f, path):
    """The held-out command can put a link in the place of a file with a person's edit. The link goes, the edit comes
    back, and the file that the link leads to stays as it is (PR #112 review)."""
    (f.repo / "lib").mkdir()
    (f.repo / "lib" / "code.py").write_text("committed with the held-out file\n")
    committed_held_out_files(f, "a.py")
    (file := f.repo / path).write_text("a person's edit\n")
    (outside := f.tmp / "outside.py").write_text("a person's file\n")
    runner = f.runner()
    state = runner._checkout_state()
    file.unlink()
    lead(file, outside)
    runner._clean_up(*state)
    assert outside.read_text() == "a person's file\n"
    assert not file.is_symlink() and file.read_text() == "a person's edit\n"


@pytest.mark.parametrize("kind", KINDS)
def test_the_clean_up_keeps_a_link_that_was_there_before(f, kind):
    """A person's own links must not look new, although git shows some of them late: a junction to an empty folder, or
    to one that is not there yet, once the held-out command writes a file behind it. A link behind another one, a link
    in a folder with a repository of its own and an ignored link in the place of a tracked folder stay too (PR #112
    review)."""
    for folder in (f.repo / "vendor" / "dep", f.repo / "hidden"):
        folder.mkdir(parents=True)
        (folder / "code.py").write_text("committed with the held-out file\n")
    committed_held_out_files(f, "a.py")
    shutil.rmtree(f.repo / "vendor" / "dep")
    shutil.rmtree(f.repo / "hidden")
    git(f.repo / "vendor", "init", "-q")
    (f.repo / ".git" / "info" / "exclude").write_text("/hidden\n")
    for name in ("empty", "later", "consumer", "package"):
        (f.tmp / name).mkdir()
    (f.tmp / "package" / "code.py").write_text("a person's file\n")
    own = {"own": "empty", "early": "later", "lib": "consumer", "lib/dep": "package", "vendor/dep": "package",
           "vendor/own": "empty", "vendor/early": "later",
           "hidden": "package/code.py" if kind == "link" else "package"}
    for link, target in own.items():
        lead(f.repo / link, f.tmp / target, kind)
    (f.tmp / "later").rmdir()
    runner = f.runner()
    state = runner._checkout_state()
    (f.tmp / "later").mkdir()
    for name in ("empty", "later"):
        (f.tmp / name / "report.xml").write_text("written by the held-out command\n")
    runner._clean_up(*state)
    assert {link: (f.repo / link).resolve() for link in own} == {link: (f.tmp / own[link]).resolve() for link in own}
    assert (f.tmp / "package" / "code.py").read_text() == "a person's file\n"


def test_a_note_names_what_is_not_back_first_and_fits_in_the_stage_evidence(f, monkeypatch):
    """The stage evidence is cut at 2,000 characters. The note names each path that is not back before the others, and
    it cuts a long list and says how many paths there are (PR #112 review)."""
    names = [f"test_{i:02}_{'x' * 80}.py" for i in range(20)]
    heldout = committed_held_out_files(f, *names, "z.py")
    runner, real, locked = f.runner(), Path.write_bytes, ["z.py"]
    held = runner._held_out_files()

    def write(self, data):
        if self.name in locked:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process",
                                  str(self))
        return real(self, data)

    for test in heldout.iterdir():
        test.write_text("changed by code verify ran\n")
    monkeypatch.setattr(Path, "write_bytes", write)
    note = runner._put_back_held_out(held)
    assert note.index("heldout/z.py (The process") < note.index(names[0]) and "(20 in all)" in note, note
    assert (heldout / names[-1]).read_text() == "committed\n" and len(note) < 1000
    for test in heldout.iterdir():
        test.write_text("changed by code verify ran\n")
    locked += names
    note = runner._put_back_held_out(held)
    assert "(21 in all)" in note and len(note) < 1000, note


@pytest.mark.parametrize("call, path", [("_read_bytes", "heldout/a.py"), ("_read_bytes", "report.xml"),
                                        ("_git", "app/discount.py")])
def test_a_clean_up_that_stops_names_every_path_that_is_not_back(f, monkeypatch, call, path):
    """After the held-out command another process can still hold a file open, so that the runner cannot read it or git
    cannot check it out. The clean-up stops there, and verify fails for a person. The evidence names the other paths
    too, since a retry would commit them, and report.xml holds the held-out tests' output (PR #112 review)."""
    committed_held_out_files(f, "a.py")
    runs = held_out(f, "pass")
    (reporter := f.tmp / "scripts" / "reporter.py").write_text(REPORTER)
    argv = (sys.executable, reporter, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    owner = runner_mod if call == "_read_bytes" else runner_mod.Runner
    real, hits = getattr(owner, call), []

    def locked(*args, **kwargs):
        if runs.exists() and posix(args[-1]).endswith(path):  # from the end of the command on
            hits.append(path)
            raise PermissionError(13, "held open", path) if call == "_read_bytes" else StageError("cannot unlink it")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, call, locked)
    item = f.through_decide()
    evidence = item.stage("verify").evidence
    assert hits and statuses(item)[-1] == ("verify", "failed"), evidence
    left = evidence.split("Still changed, or not readable: ")[-1].split(". ")[0].split(", ")
    report = set() if call == "_git" else {"report.xml"}  # new files go before git puts a tracked one back
    assert left == sorted({path, "app/discount.py"} | report), evidence


def test_a_held_out_line_that_cannot_be_posted_hides_no_path_that_is_not_back(f, monkeypatch):
    """When GitHub refuses the status of the held-out line and a path cannot go back either, the error names the path
    first, since a retry can commit it, and then the refusal (PR #112 review)."""
    held_out(f, "pass")

    def refused(self, *args, **fields):
        raise RuntimeError("GitHub refused the status")

    def stuck(self, *args):
        raise PermissionError(13, "Access is denied", "cache/.gitignore")

    monkeypatch.setattr(runner_mod.Runner, "_log", refused)
    monkeypatch.setattr(runner_mod.Runner, "_put_back_rules", stuck)
    runner = f.runner()
    with pytest.raises(StageError, match="cache/.gitignore.*GitHub refused the status"):
        runner._held_out(None, runner._held_out_files())  # the item is only for the decision line


@pytest.mark.parametrize("error", [StageError, ValueError])
def test_ctrl_c_in_the_held_out_command_carries_a_note_when_its_clean_up_fails(f, monkeypatch, error):
    """The interrupt goes on up as it came, with a note that says why the clean-up failed, so the person knows to
    check the checkout (PR #112 review)."""
    held_out(f, "pass")
    runner, real = f.runner(), subprocess.run
    held = runner._held_out_files()

    def stopped(args, *rest, **kwargs):
        if not isinstance(args, str) and any(str(a).endswith("held_out.py") for a in args):
            raise KeyboardInterrupt
        return real(args, *rest, **kwargs)

    def stuck(self, before):
        raise error("git status failed: index.lock exists")

    monkeypatch.setattr(runner_mod.subprocess, "run", stopped)
    monkeypatch.setattr(runner_mod.Runner, "_undo", stuck)
    with pytest.raises(KeyboardInterrupt) as caught:
        runner._held_out(None, held)  # the item is only for the decision line, which an interrupt never reaches
    assert "index.lock exists" in " ".join(getattr(caught.value, "__notes__", []))


@pytest.mark.parametrize("edited, place", [(True, "head"), (True, "base"), (False, "base")])
def test_verify_fails_when_a_candidate_test_changes_a_held_out_file(f, edited, place):
    """A test that the branch adds runs alone at the head and at the base. Then verify checks the branch out and puts a
    person's edit back, over what the test wrote there, so the last check cannot see it. So verify also checks after
    each run: it fails for a person, names the test and the file, and calls no fix agent for it (PR #112 review)."""
    file = committed_held_out_files(f, "cases.json") / "cases.json"
    git(f.repo, "push", "-q", "origin", "main")
    if edited:
        file.write_text("a person's edit\n")
    rewrites = ("import pathlib\n\n\n"  # writes and fails at the head, or at the base, which has no app/discount.py
                "def test_needs_approval_above_10_percent():\n"
                f"    if pathlib.Path('app/discount.py').exists() == {place == 'head'}:\n"
                "        pathlib.Path('heldout/cases.json').write_text('changed by a candidate test\\n')\n"
                "        raise AssertionError\n")
    f.engine.actions["implement"] = lambda root, spec: (root / "tests" / "test_discount.py").write_text(rewrites)
    item = f.through_decide()
    evidence = item.stage("verify").evidence
    assert statuses(item)[-1] == ("verify", "failed"), evidence
    said = r"test_needs_approval_above_10_percent changed files under .*: heldout/cases\.json\."
    assert re.search(said, evidence), evidence
    assert file.read_text() == ("a person's edit\n" if edited else "committed\n")
    assert len(prompts(f, "fix")) == 1  # for the suite that implement leaves red
    assert git(f.repo, "rev-parse", "--abbrev-ref", "HEAD") == "factory/LFS-1"


@pytest.mark.parametrize("place, kind, moved", [
    ("heldout/a.py", "link", False), ("heldout", "link", False),
    pytest.param("heldout", "junction", False, marks=WINDOWS),
    pytest.param("heldout", "junction", True, marks=WINDOWS)])
def test_a_held_out_edit_goes_back_through_no_new_link(f, place, kind, moved):
    """A candidate test can swap the file that a person edited, or its folder, for a link to another one. The folder can
    also be a junction to where the person moved it. The link goes, the edit comes back, and the other file stays as it
    is (PR #112 review)."""
    file, link = committed_held_out_files(f, "a.py") / "a.py", f.repo / place
    if moved:
        lead(link, link.rename(f.tmp / "moved"), kind)
    file.write_text("edited\n")
    (f.tmp / "outside").mkdir()
    (other := f.tmp / "outside" / "a.py").write_text("a person's other file\n")
    runner = f.runner()
    with runner._held_out_edits_aside(runner._held_out_files()):
        if link == file or moved:
            link.unlink()
        else:
            shutil.rmtree(link)
        lead(link, other if link == file else other.parent, kind)
    assert other.read_text() == "a person's other file\n"
    assert not runner_mod._is_link(link) and file.read_text() == "edited\n"


@WINDOWS
def test_a_folders_link_that_leads_to_a_file_now_does_not_stop_the_last_check(f):
    """Windows cannot say where a link that was made for a folder ends once a file is there (PR #112 review)."""
    link, target = committed_held_out_files(f, "a.py") / "link", f.tmp / "target"
    target.mkdir()
    lead(link, target)
    runner = f.runner()
    held = runner._held_out_files()
    target.rmdir()
    target.write_text("made by a candidate test\n")
    (link.parent / "a.py").write_text("changed by a candidate test\n")
    assert "changed during verify: heldout/a.py. " in runner._put_back_held_out(held)
    assert (link.parent / "a.py").read_text() == "committed\n" and link.is_symlink()


@WINDOWS
def test_a_held_out_edit_stays_out_of_the_folder_that_a_junction_on_the_way_leads_to_now(f):
    """The junction to the held-out folder can lead to another one, which a candidate test leads to another folder. A
    person's edit is not written there, and the error names it with its copy in git (PR #112 review)."""
    file, link, via = committed_held_out_files(f, "a.py") / "a.py", f.repo / "heldout", f.tmp / "via"
    lead(via, link.rename(f.tmp / "kept"), "junction")
    lead(link, via, "junction")
    file.write_text("edited\n")
    (f.tmp / "outside").mkdir()
    (other := f.tmp / "outside" / "a.py").write_text("a person's other file\n")
    runner = f.runner()
    with pytest.raises(StageError, match="heldout/a.py .*git cat-file -p"):
        with runner._held_out_edits_aside(runner._held_out_files()):
            via.unlink()
            lead(via, other.parent, "junction")
    assert other.read_text() == "a person's other file\n"


@WINDOWS
def test_setting_a_deletion_aside_leaves_a_persons_own_junctions_where_they_are(f):
    """git goes into a junction below the held-out folder, and from there into the next one. Verify does not look behind
    the first one, so it must not take the second for a new one (PR #112 review)."""
    outer = committed_held_out_files(f, "own/inner/a.py") / "own"
    kept = outer.rename(f.tmp / "kept")
    other = (kept / "inner").rename(f.tmp / "other")
    lead(kept / "inner", other, "junction")
    lead(outer, kept, "junction")
    (file := other / "a.py").unlink()
    runner = f.runner()
    with runner._held_out_edits_aside(runner._held_out_files()):
        assert file.read_text() == "committed\n"
    assert not file.exists() and runner_mod._is_link(outer) and runner_mod._is_link(kept / "inner")


def test_a_held_out_file_that_no_one_can_read_after_a_candidate_test_fails_verify_by_the_tests_name(f, monkeypatch):
    """A candidate test can leave a held-out file locked, so nothing tells whether it changed (PR #112 review)."""
    committed_held_out_files(f, "locked.py")
    runner, run, read, locked = f.runner(), subprocess.run, runner_mod._read_bytes, []

    def test_alone(args, *rest, **kwargs):
        locked.append("locked.py")
        return run([sys.executable, "-c", ""], *rest, **kwargs)

    def denied(path):
        if path.name in locked:
            raise PermissionError(13, "held open", str(path))
        return read(path)

    monkeypatch.setattr(runner_mod.subprocess, "run", test_alone)
    monkeypatch.setattr(runner_mod, "_read_bytes", denied)
    with pytest.raises(StageError, match="tests/test_x.py::test_y .*heldout/locked.py"):
        runner._one_test("tests/test_x.py::test_y")


@pytest.mark.parametrize("ignores_case", [None, True, False], ids=["this disk", "ignores case", "case counts"])
@pytest.mark.parametrize("link", [False, True], ids=["file", "link to nothing"])
def test_a_gitignore_in_another_case_counts_only_where_git_reads_it(f, monkeypatch, link, ignores_case):
    """git opens .gitignore, so the disk decides whether .GITIGNORE is one: it is on Windows, and on any other disk that
    ignores case. Where case counts it is a file like any other, also next to a folder of git's own spelling. No CI
    machine has the other kind of disk, so the test also answers for it. A link that leads nowhere yet counts too, or
    it would look new once a command makes its file (PR #112 review)."""
    (f.repo / ".GITIGNORE").write_bytes(b"notes.txt\n")
    if ignores_case is None:
        with contextlib.suppress(FileExistsError):  # it is .GITIGNORE where the disk ignores case
            (f.repo / ".gitignore").mkdir()
        reads = subprocess.run(["git", "check-ignore", "-q", "notes.txt"], cwd=f.repo).returncode == 0
    else:
        reads, real = ignores_case, os.path.lexists
        monkeypatch.setattr(os.path, "lexists", lambda p: reads if Path(p).name == ".gitignore" else real(p))
    if link:
        (f.repo / ".GITIGNORE").unlink()
        lead(f.repo / ".GITIGNORE", f.tmp / "later")
    assert f.runner()._rule_files()[0] == ({".GITIGNORE": None if link else b"notes.txt\n"} if reads else {})


@pytest.mark.parametrize("error", [KeyboardInterrupt, StageError])
def test_ctrl_c_goes_on_up_when_a_held_out_edit_cannot_go_back(f, monkeypatch, error):
    """A person presses Ctrl-C in a candidate test's run, and their own held-out edit cannot go back. The interrupt
    goes on up with a note that names the file and its copy in git. After any other failure, which the stage evidence
    records without notes, the error itself names them, and then says what failed first (PR #112 review)."""
    file = committed_held_out_files(f, "locked.py") / "locked.py"
    file.write_text("edited\n")
    runner = f.runner()
    held = runner._held_out_files()

    def locked(self, before, paths):
        raise PermissionError(13, "locked", paths[0])

    monkeypatch.setattr(runner_mod.Runner, "_restore", locked)
    with pytest.raises(error) as caught:
        with runner._held_out_edits_aside(held):
            raise error("a test changed heldout/other.py")
    said = [str(caught.value), *getattr(caught.value, "__notes__", [])]
    assert "changed heldout/other.py" in said[0] and len(said) == (2 if error is KeyboardInterrupt else 1), said
    assert "heldout/locked.py" in said[-1] and "git cat-file -p" in said[-1], said


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("held, link", [
    ("heldout/deep/", "public"), ("heldout/deep/test_hidden.py", "public"), ("hidden/", "hidden")])
def test_the_cells_copy_takes_no_held_out_file_by_another_name(tmp_path, held, link, kind):
    """A link gives a held-out file a second path. git still lists the tracked public/deep/test_hidden.py when public is
    a link to heldout now, and it lists the files in heldout by that name when the held-out path is the link (PR #112
    review)."""
    repo, work = checkout(tmp_path), tmp_path / "work"
    for rel in ("heldout/deep/test_hidden.py", "heldout-notes/test_hidden.py", "public/deep/test_hidden.py"):
        (repo / rel).parent.mkdir(parents=True)
        (repo / rel).write_text(HIDDEN)
    git(repo, "add", "-A")
    shutil.rmtree(repo / "public")
    lead(repo / link, repo / "heldout", kind)
    work.mkdir()
    assert sorted(claude.copy_checkout(repo, work, ["gone/", held])) == ["app.py", "heldout-notes/test_hidden.py"]


@pytest.mark.parametrize("tracked", [True, False])
def test_the_cells_copy_takes_no_file_in_a_held_out_folders_place(tmp_path, tracked):
    """heldout/ names a folder. No commit takes a file named heldout and no agent may change it, so no agent gets it
    either (PR #112 review)."""
    repo, work = checkout(tmp_path), tmp_path / "work"
    (repo / "heldout").write_text(PRIVATE)
    (repo / "heldout.md").write_text("a neighbour\n")
    if tracked:
        git(repo, "add", "-A")
    work.mkdir()
    assert sorted(claude.copy_checkout(repo, work, ["heldout/"])) == ["app.py", "heldout.md"]


@pytest.mark.parametrize("lane", ["proof", "test"])
def test_verify_passes_with_a_persons_uncommitted_changes_to_the_held_out_tests(f, lane):
    """A person drops an assertion and a test there and keeps a conftest.py out of git. No agent may change these files,
    so the branch did not weaken them (PR #112 review)."""
    (folder := f.repo / "heldout").mkdir()
    for name in ("test_hidden.py", "test_old.py"):
        (folder / name).write_text(HIDDEN)
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "held-out tests")
    git(f.repo, "push", "-q", "origin", "main")
    mine = {"conftest.py": "import pytest\n", "test_hidden.py": "def test_rounding():\n    round(2.675, 2)\n"}
    (folder / "test_old.py").unlink()
    for name, text in mine.items():
        (folder / name).write_text(text)
    held_out(f, "pass")
    item = run_in(f, lane)
    assert ("verify", "passed") in statuses(item), item.stage("verify").evidence
    assert {p.name: p.read_text() for p in folder.iterdir() if p.is_file()} == mine
    (f.repo / "conftest.py").write_text("import pytest\n")  # elsewhere a file on disk counts
    with pytest.raises(StageError, match="decide: conftest.py: pytest configuration changed$"):
        f.runner()._check_test_integrity(item)
