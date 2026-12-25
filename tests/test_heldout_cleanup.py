"""Held-out clean-up and commits (PR #112 review). On Windows the clean-up after the held-out command finds a
.gitignore under any case. A commit refuses a staged change under a held-out path, and the index keeps it. Ctrl-C
during verify, in the repository tests or in the held-out command, puts back what they changed and goes on up as it
came. A held-out file that cannot be read at the last check stops no other from going back, and verify fails for a
person with no verified commit. A commit leaves out a nested repository with no commit, and with a Bend lease it still
sees which paths .gitignore covers."""

import os
import subprocess
import sys

import pytest
from test_heldout_paths import REPORTER, committed_held_out_files
from test_heldout_tests import HIDDEN, held_out
from test_lifecycle_runner import f, factory_checkout, git, posix, sandbox, statuses  # noqa: F401  (fixtures)

from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.runner import StageError

EMPTY_RULES = (  # [tests] heldout_command: gives .GITIGNORE the name argv[1] and empties it, then the held-out tests
    "import os, pathlib, runpy, sys\n"
    "if sys.argv[1] != '.GITIGNORE':\n"
    "    os.rename('.GITIGNORE', sys.argv[1])\n"
    "pathlib.Path(sys.argv[1]).write_text('')\n"
    "sys.argv = sys.argv[2:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n")


@pytest.mark.skipif(os.name != "nt", reason="only there does git read .GITIGNORE as .gitignore")
@pytest.mark.parametrize("name", [".GITIGNORE", ".gitignore"])
def test_the_clean_up_finds_a_gitignore_under_any_case(f, name):
    """On Windows git reads .GITIGNORE as the root .gitignore. A held-out command that empties it, under its own name
    or another case, stops it from hiding secret.txt, and the clean-up would remove secret.txt as new unless it put
    the rule back first, under the name it had."""
    (f.repo / ".GITIGNORE").write_text("secret.txt\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "ignore a person's file")
    (f.repo / "secret.txt").write_text("a person's file")
    runs = held_out(f, "pass")
    (script := f.tmp / "scripts" / "empty_rules.py").write_text(EMPTY_RULES)
    argv = (sys.executable, script, name, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    item = f.through_decide()
    assert item.stage("verify").status == "passed", item.stage("verify").evidence
    assert (f.repo / "secret.txt").read_text() == "a person's file"
    assert ".GITIGNORE" in os.listdir(f.repo) and (f.repo / ".GITIGNORE").read_text() == "secret.txt\n"


def test_a_commit_refuses_a_staged_held_out_change_and_the_index_keeps_it(f):
    """Staging the rest would replace a person's staged change under a held-out path with the file on disk, and
    unstaging the held-out paths after would drop it from the index, where only a dangling blob would hold it. So a
    stage that commits refuses it first."""
    heldout = committed_held_out_files(f, "t.py")
    (heldout / "t.py").write_text("staged\n")
    git(f.repo, "add", "heldout/t.py")
    (heldout / "t.py").write_text("edited again\n")
    (f.repo / "notes.md").write_text("a change")
    with pytest.raises(StageError, match="heldout/t.py"):
        f.runner()._commit("a commit")
    assert git(f.repo, "show", ":heldout/t.py") == "staged"
    assert (heldout / "t.py").read_text() == "edited again\n"


def test_ctrl_c_in_the_repository_tests_puts_back_a_held_out_file(f, monkeypatch):
    """Ctrl-C is no Exception. Verify puts back the held-out file that code it ran changed all the same, so a retry
    starts from the person's file, and the interrupt goes on up as it came."""
    heldout = committed_held_out_files(f, "cases.json")
    git(f.repo, "push", "-q", "origin", "main")

    def interrupted(self, *args, **kwargs):
        (heldout / "cases.json").write_text("changed by code verify ran\n")
        raise KeyboardInterrupt

    f.runner().run("LFS-1", issue=1)
    f.answer_cards()
    monkeypatch.setattr(runner_mod.Runner, "_repo_tests", interrupted)
    with pytest.raises(KeyboardInterrupt):
        f.runner().run("LFS-1")
    assert (heldout / "cases.json").read_text() == "committed\n"


def test_ctrl_c_in_the_held_out_command_puts_back_what_it_wrote(f, monkeypatch):
    """On Ctrl-C subprocess.run stops the held-out command and raises the interrupt again. What the command wrote in
    the checkout before that goes, as after a run that ended, and the interrupt goes on up as it came."""
    runs = held_out(f, "pass")
    (reporter := f.tmp / "scripts" / "reporter.py").write_text(REPORTER)
    argv = (sys.executable, reporter, f.tmp / "scripts" / "held_out.py", runs)
    f.config.tests.heldout_command = " ".join(f'"{posix(p)}"' for p in argv) + " pass"
    real = subprocess.run

    def interrupted(args, *rest, **kwargs):
        proc = real(args, *rest, **kwargs)
        if not isinstance(args, str) and any(str(a).endswith("reporter.py") for a in args):
            raise KeyboardInterrupt  # once the command has written, as a person's Ctrl-C can come
        return proc

    monkeypatch.setattr(runner_mod.subprocess, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):
        f.through_decide()
    assert runs.exists() and not (f.repo / "report.xml").exists()
    assert "changed by the held-out tests" not in (f.repo / "app" / "discount.py").read_text()


def test_a_held_out_file_that_cannot_be_read_at_the_last_check_stops_no_other_from_going_back(f, monkeypatch):
    """At the last check a.py cannot be read and b.py has changed. b.py goes back all the same, the evidence names
    both, and verify fails for a person with no verified commit, which a merge would trust."""
    heldout = committed_held_out_files(f, "a.py", "b.py")
    locked, real = [], runner_mod._read_bytes

    def passed(self, item, held):  # what a lane that passed leaves, after code it ran changed b.py
        (heldout / "b.py").write_text("changed by code verify ran\n")
        item.metrics["verified_sha"] = self._git("rev-parse", "HEAD")
        locked.append(True)
        return "passed", "the repository tests and the held-out tests passed"

    def read(path):
        if locked and path.name == "a.py":
            locked.clear()  # once: the last check finds it locked, and nothing after it
            raise PermissionError(13, "locked", str(path))
        return real(path)

    monkeypatch.setattr(runner_mod.Runner, "_verify_proof", passed)
    monkeypatch.setattr(runner_mod, "_read_bytes", read)
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed"), statuses(item)
    evidence = item.stage("verify").evidence
    assert "heldout/a.py" in evidence and "heldout/b.py" in evidence, evidence
    assert (heldout / "b.py").read_text() == "committed\n"
    assert "verified_sha" not in item.metrics


@pytest.mark.parametrize("ignored", [False, True])
def test_a_commit_leaves_out_a_nested_repository_with_no_commit(f, ignored):
    """git add -A fails on a nested repository with no commit, and a person may clone or start the held-out tests'
    repository under a held-out path at any time. An exclude keeps it out of the add, but git refuses an exclude that
    names an ignored path, so .gitignore can cover the held-out path too."""
    if ignored:
        (f.repo / ".gitignore").write_text("heldout/\n")
        git(f.repo, "add", "-A")
        git(f.repo, "commit", "-q", "-m", "ignore the held-out tests")
    held_out(f)
    (nested := f.repo / "heldout").mkdir()
    git(nested, "init", "-q")
    (nested / "test_hidden.py").write_text(HIDDEN)
    (f.repo / "notes.md").write_text("a change")
    assert f.runner()._commit("a commit")
    assert git(f.repo, "show", "--name-only", "--format=", "HEAD").split() == ["notes.md"]


def test_bend_commits_see_what_gitignore_covers(f):
    """With a Bend lease the runner's git reads pathspecs literally, and git check-ignore refuses that. A commit must
    still see that .gitignore covers .pytest_cache and the held-out path, since git refuses an exclude that names an
    ignored path."""
    (f.repo / ".gitignore").write_text(".pytest_cache/\nheldout/\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "ignore a cache and the held-out tests")
    for rel in (".pytest_cache/README.md", "heldout/test_new.py"):
        (f.repo / rel).parent.mkdir(exist_ok=True)
        (f.repo / rel).write_text(HIDDEN)
    held_out(f)
    runner = f.runner()
    runner._bend_lease = object()  # _git_proc asks only whether a lease is held
    (f.repo / "notes.md").write_text("a change")
    assert runner._commit("a commit")
    assert git(f.repo, "show", "--name-only", "--format=", "HEAD").split() == ["notes.md"]
