"""The runner puts a file back after an agent stage (Runner._restore, through _undo and _guard_paths) by its name as
written. Until 2026-12-22 git read the name as a pattern, so putting back z[1].txt also reset z1.txt, over a person's
uncommitted edit there."""

import pytest

from ontofactory.config import Config
from ontofactory.lifecycle.runner import Runner, StageError
from test_lifecycle_runner import git

AGENTS = ("z[1].txt", "app/[id]/page.tsx")  # the agent changes these
PERSONS = ("z1.txt", "app/i/page.tsx")  # which the names above also match as patterns


@pytest.fixture
def runner(tmp_path):
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    for key, value in (("user.name", "Factory Test"), ("user.email", "factory@example.test"),
                       ("commit.gpgsign", "false"), ("core.autocrlf", "false"), ("core.hooksPath", "no-hooks")):
        git(repo, "config", key, value)
    for path in AGENTS + PERSONS:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("committed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    run = object.__new__(Runner)
    run.repo, run.record_path = repo, repo / "factory-runs" / "lifecycle.json"
    run.config, run._bend_lease = Config(), None
    return run


@pytest.mark.parametrize("lease", [None, object()], ids=["git", "bend"])
@pytest.mark.parametrize("put_back", ["_undo", "_guard_paths"])
def test_putting_back_a_bracketed_path_leaves_the_files_it_also_matches(runner, put_back, lease):
    repo, runner._bend_lease = runner.repo, lease  # with a Bend lease the runner passes git other arguments
    for path in PERSONS:
        (repo / path).write_text("a person's edit\n")
    before = runner._snapshot()
    for path in AGENTS:
        (repo / path).write_text("an agent's change\n")
    if put_back == "_undo":
        runner._undo(before)
    else:
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["specs/"])
    assert {path: (repo / path).read_text() for path in PERSONS} == dict.fromkeys(PERSONS, "a person's edit\n")
    assert {path: (repo / path).read_text() for path in AGENTS} == dict.fromkeys(AGENTS, "committed\n")


@pytest.mark.parametrize("stage", [("add", "-A"), ("add", "-N", "docs/README.md")], ids=["staged", "intent-to-add"])
def test_a_moved_file_does_not_hide_the_files_git_lists_after_it(runner, stage):
    """git marks a staged rename in the first status column, and one after `git add -N` in the second. Until 2026-12-23
    the runner read only the first, so it misread the entries after such a move: a person's edit was reset to HEAD, and
    an agent's change to another file stayed."""
    repo = runner.repo
    for path in ("README.md", "lib/x.py", "src/app.py"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("committed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")
    (repo / "docs").mkdir()
    (repo / "README.md").rename(repo / "docs" / "README.md")
    git(repo, *stage)
    (repo / "src/app.py").write_text("a person's edit\n")
    before = runner._snapshot()
    (repo / "lib/x.py").write_text("an agent's change\n")
    with pytest.raises(StageError) as refused:
        runner._guard_paths("agent", before, allowed=["specs/"])
    assert {path: (repo / path).read_text() for path in ("src/app.py", "lib/x.py")} == {
        "src/app.py": "a person's edit\n", "lib/x.py": "committed\n"}
    assert str(refused.value) == "the agent changed paths this stage may not change: lib/x.py; they were restored"


def test_the_put_back_works_with_the_operators_pathspec_variables_set(runner, monkeypatch):
    for name in ("GIT_GLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):  # with either set, git refuses --literal-pathspecs
        monkeypatch.setenv(name, "1")
    before = runner._snapshot()
    (runner.repo / "z1.txt").write_text("an agent's change\n")
    runner._undo(before)
    assert (runner.repo / "z1.txt").read_text() == "committed\n"


def test_the_runners_other_git_calls_keep_the_operators_pathspec_variables(runner, monkeypatch):
    monkeypatch.setenv("GIT_NOGLOB_PATHSPECS", "1")  # an operator's choice, which keeps names like test_*.py literal
    assert runner._git("ls-files", "--", "z?.txt") == ""
