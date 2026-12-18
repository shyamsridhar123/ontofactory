"""Gaps in the git guard that the review of pull request #79 found. Each test failed on the pull request's head.

A run starts only in a checkout where the guard can watch every file that tells a person's git which config and hooks
to use, and a refusal at run start reads like the runner's other refusals. The runner's own git starts no automatic
maintenance, since its worktree prune changes watched files. A check cell folder that git removes only in part still
fails ci as systemic. A run with GIT_DIR in the factory's environment is refused, since the runner's git follows it
and a person's git does not.
"""

import os
import shutil
import subprocess
import time

import pytest
from test_lifecycle_runner import check_cell, f, factory_checkout, git, sandbox, statuses  # noqa: F401  (fixtures)

from ontofactory import cli
from ontofactory.lifecycle.runner import Runner
from ontofactory.pdd.bend_app_snapshot import _git_command


def test_a_checkout_whose_git_folder_names_another_common_folder_is_refused(f):
    """A commondir in a plain clone's .git sends git to another folder for config and hooks. The guard watches that
    folder, and a rewrite of .git/commondir would send git somewhere else unseen, so the run does not start."""
    other = f.tmp / "other.git"
    shutil.copytree(f.repo / ".git", other)
    (f.repo / ".git" / "commondir").write_text(f"{other.as_posix()}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="neither the common folder"):
        f.runner().run("LFS-1", issue=1)
    assert f.engine.calls == []


@pytest.mark.parametrize("reply", ["no folder", "a failure"])
def test_a_run_whose_git_guard_cannot_start_exits_2_like_other_refusals(f, monkeypatch, capsys, reply):
    """The guard asks git for its common folder before any stage. When the reply names no folder, or git fails,
    ontofactory run refuses the run as it refuses an item that is not in the record: exit code 2 and the reason."""
    ask = Runner._git_proc
    answer = (subprocess.CompletedProcess((), 0, "--git-common-dir\n", "") if reply == "no folder"
              else subprocess.CompletedProcess((), 128, "", "fatal: planted\n"))
    monkeypatch.setattr(Runner, "_git_proc", lambda self, *args, **kwargs: (
        answer if args == ("rev-parse", "--git-common-dir") else ask(self, *args, **kwargs)))
    monkeypatch.setattr(cli, "_runner", lambda repo, config: f.runner())
    assert cli.main(["run", "LFS-1", "--issue", "1", "--repo", str(f.repo)]) == 2
    assert ("named no folder" if reply == "no folder" else "fatal: planted") in capsys.readouterr().err
    assert f.engine.calls == []


def test_the_runners_own_git_leaves_an_expired_worktree_entry_alone(f):
    """A commit can start automatic maintenance, which on git 2.56 prunes worktree entries that expired. The guard
    watches those entries. The runner's own git starts no automatic maintenance, so an entry that expired before the
    run stays, and the run plans."""
    old = f.tmp / "old"
    git(f.repo, "worktree", "add", "-q", "--detach", str(old), "main")
    shutil.rmtree(old)
    then = time.time() - 365 * 86400
    os.utime(f.repo / ".git" / "worktrees" / "old" / "index", (then, then))
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item) == [("intake", "passed"), ("route", "passed"), ("plan", "passed"), ("decide", "waiting")]
    assert (f.repo / ".git" / "worktrees" / "old" / "commondir").is_file()


def test_native_git_starts_no_automatic_maintenance(tmp_path):
    """The native git of a Bend run, and the host's own git reads, turn automatic maintenance and auto gc off too."""
    argv, _ = _git_command(tmp_path, "status")
    assert {"maintenance.auto=false", "gc.auto=0"} <= set(argv)


def test_a_check_cell_folder_that_git_removes_in_part_fails_ci_as_systemic(f, monkeypatch):
    """git deletes a worktree's admin files one by one and stops at one it cannot delete, a file the check command
    left open, say. On Windows it deletes in name order, so the folder stays under .git/worktrees/ without its
    commondir. The guard watches the folder too, so ci fails as systemic and names it."""
    check_cell(f, 0)
    run_git = Runner._git_proc

    def remove_in_part(self, *args, **kwargs):
        if args[:2] != ("worktree", "remove"):
            return run_git(self, *args, **kwargs)
        (admin,) = (f.repo / ".git" / "worktrees").iterdir()
        (admin / "commondir").unlink()
        return subprocess.CompletedProcess(args, 255, "", "error: failed to delete: Invalid argument\n")

    monkeypatch.setattr(Runner, "_git_proc", remove_in_part)
    item = f.runner().run("LFS-1", issue=1)
    (left,) = (f.repo / ".git" / "worktrees").iterdir()
    evidence = (item.stage("ci").evidence or "").replace("\\", "/")
    assert statuses(item)[-1] == ("ci", "failed")
    assert evidence.startswith(f"systemic: .git/worktrees/{left.name} changed during ci"), evidence


def test_a_git_dir_in_the_factorys_environment_refuses_the_run(f, monkeypatch):
    """GIT_DIR names a copy of the clone's .git. The runner's git follows it, so the guard would watch the copy, while
    a person's git in the checkout uses the clone's own .git. A hook planted there would go unseen, so the run does not
    start."""
    other = f.tmp / "other.git"
    shutil.copytree(f.repo / ".git", other)
    monkeypatch.setenv("GIT_DIR", str(other))
    with pytest.raises(ValueError, match="GIT_DIR is set"):
        f.runner().run("LFS-1", issue=1)
    assert f.engine.calls == []
