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
held-out file alone, as it found it, and names one that cannot go back, with a copy in git."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_engine_cell import checkout
from test_heldout_tests import HIDDEN, MARKER, PRIVATE, held_out, held_out_lines, run_in
from test_lifecycle_prover import toy_repo
from test_lifecycle_runner import f, factory_checkout, git, posix, sandbox, statuses  # noqa: F401  (fixtures)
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


def committed_held_out_files(f, *names):
    (f.repo / "heldout").mkdir()
    for name in names:
        (f.repo / "heldout" / name).write_text("committed\n")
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
