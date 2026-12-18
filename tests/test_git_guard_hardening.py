"""Two more checks on the git guard, from a review of the fixes that tests/test_git_guard_gaps.py covers.

A watched entry that the guard cannot stat reads as its error, as a file it cannot read does. So the call stops as
systemic and its line is written, where the run used to end in a traceback. And the runner's git turns automatic
maintenance off on every git version, not only where a commit's maintenance prunes worktrees.
"""

import os
import pathlib
import subprocess

from test_lifecycle_runner import f, factory_checkout, git, log_lines, sandbox, statuses  # noqa: F401  (fixtures)


def test_a_worktree_entry_the_guard_cannot_stat_stops_the_call_as_systemic(f, monkeypatch):
    """From the plan call on, stat fails for everything under the main clone's .git/worktrees/. On POSIX that folder
    lost its search bit, say, and on Windows stat cannot follow a reparse point there. On Python 3.12 and 3.13,
    Path.is_dir raises such an error, and here it does on any Python. The run is in a linked worktree, as a shift's
    run is."""
    main = f.repo
    f.repo = f.tmp / "linked"
    git(main, "worktree", "add", "-q", "--detach", str(f.repo), "main")
    root, armed, is_dir = os.path.normcase(str(main / ".git" / "worktrees")), [], pathlib.Path.is_dir

    def denied(self, *args, **kwargs):
        if armed and os.path.normcase(os.path.abspath(self)).startswith(root + os.sep):
            raise PermissionError(13, "Permission denied", str(self))
        return is_dir(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "is_dir", denied)
    f.engine.actions["plan"] = lambda checkout, spec: armed.append(True)
    item = f.runner().run("LFS-1", issue=1)
    evidence = (item.stage("plan").evidence or "").replace("\\", "/")
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: "), statuses(item)
    assert ".git/worktrees/linked" in evidence
    assert [r["kind"] for r, _ in log_lines(f)].count("agent") == 1  # the plan call's line


def test_every_git_call_of_the_runner_turns_automatic_maintenance_off(f, monkeypatch):
    """The expired-entry test in tests/test_git_guard_gaps.py tells the fix apart only where a commit's automatic
    maintenance prunes worktrees, as git 2.56 does. This holds on any git: Runner._git_proc passes
    -c maintenance.auto=false -c gc.auto=0."""
    calls, run = [], subprocess.run

    def spy(argv, *args, **kwargs):
        calls.append(list(argv))
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    f.runner()._git_proc("status")
    assert {"maintenance.auto=false", "gc.auto=0"} <= set(calls[-1])
