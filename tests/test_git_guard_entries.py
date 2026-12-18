"""A check on the git guard from a second review of pull request #79. It failed on 549fd31.

Git takes only a folder under worktrees/ for a worktree. It skips a file there, and a prune deletes that file at once,
as the automatic maintenance that a commit by a person or an agent starts does on git 2.56. So the guard watches the
folders there, and a file there that comes or goes stops nothing.
"""

from test_lifecycle_runner import f, factory_checkout, git, sandbox, statuses  # noqa: F401  (fixtures)


def test_a_file_under_worktrees_that_comes_or_goes_in_a_call_stops_nothing(f):
    """The run is in a linked worktree, as a shift's run is. In the plan call, a stray file under the main clone's
    .git/worktrees/ goes, as a prune deletes it, and a .DS_Store comes."""
    main = f.repo
    f.repo = f.tmp / "linked"
    git(main, "worktree", "add", "-q", "--detach", str(f.repo), "main")
    worktrees = main / ".git" / "worktrees"
    (worktrees / "stray").write_bytes(b"stray bytes")

    def plan(checkout, spec):
        (worktrees / "stray").unlink()
        (worktrees / ".DS_Store").write_bytes(b"\0")

    f.engine.actions["plan"] = plan
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item) == [("intake", "passed"), ("route", "passed"), ("plan", "passed"), ("decide", "waiting")], (
        item.stage("plan").evidence)
