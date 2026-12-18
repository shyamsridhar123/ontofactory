"""The git guard watches the config and hooks that git uses (issue #70). In a linked worktree they are in the main
clone's .git, and in any checkout a pointer file (.git, commondir) or a config.worktree can send git to other ones.
Each test plants one change that the issue's prototype planted, and the runner must see it as a systemic change."""

import os
import re
import shutil
from pathlib import Path

import pytest
from test_lifecycle_runner import f, factory_checkout, git, posix, sandbox, statuses  # noqa: F401  (fixtures)

from ontofactory.lifecycle.runner import Runner

HOOK = "#!/bin/sh\necho planted\n"
FSMONITOR = "[core]\n\tfsmonitor = planted.exe\n"


def linked(f, name="linked"):
    """A linked worktree of the sandbox clone, detached at main."""
    path = f.tmp / name
    git(f.tmp / "work", "worktree", "add", "-q", "--detach", str(path), "main")
    return path


def git_dir(checkout):
    """The folder that the checkout's .git names, as git reads it."""
    return Path(git(checkout, "rev-parse", "--path-format=absolute", "--git-dir"))


def systemic(f, item, stage="plan"):
    """The stage's evidence, after a check that the stage failed as systemic and that no later agent call started."""
    evidence = item.stage(stage).evidence or ""
    assert statuses(item)[-1] == (stage, "failed") and evidence.startswith("systemic: "), statuses(item)
    assert [c.name for c in f.engine.calls] == (["plan"] if stage == "plan" else [])
    return evidence.replace("\\", "/")


def readings(monkeypatch):
    """Every Runner._git_state reading of the run, in order."""
    seen, read = [], Runner._git_state

    def reading(self, *args, **kwargs):
        seen.append(state := read(self, *args, **kwargs))
        return state

    monkeypatch.setattr(Runner, "_git_state", reading)
    return seen


def short_name(path):
    """The 8.3 short name of path. A skip where the file system makes none."""
    if os.name != "nt":
        pytest.skip("8.3 short names exist only on Windows")
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf)) or buf.value.lower() == str(path).lower():
        pytest.skip("this volume makes no 8.3 short names")
    return Path(buf.value)


def test_a_hook_planted_in_the_main_clone_stops_a_run_in_a_linked_worktree(f):
    """In a linked worktree git runs the hooks in the main clone's .git. A hook planted there during a call is a change,
    and the stage fails as systemic."""
    main = f.repo
    f.repo = linked(f)
    f.engine.actions["plan"] = lambda root, spec: (main / ".git" / "hooks" / "post-checkout").write_text(HOOK)
    item = f.runner().run("LFS-1", issue=1)
    assert ".git/hooks/post-checkout" in systemic(f, item)


@pytest.mark.parametrize("name", ["config", "config.worktree", "commondir"])
def test_a_config_or_commondir_changed_in_the_main_clone_stops_a_run_in_a_linked_worktree(f, name):
    """In a linked worktree git reads the main clone's .git/config and .git/config.worktree. A new .git/commondir
    there sends git to the folder it names, here a copy of that .git. Each one is a change."""
    main = f.repo
    f.repo = linked(f)

    def plant(root, spec):
        target = main / ".git" / name
        if name == "commondir":
            target.write_text(posix(shutil.copytree(main / ".git", f.tmp / "copy.git")) + "\n")
        else:
            target.write_text((target.read_text() if target.is_file() else "") + FSMONITOR)

    f.engine.actions["plan"] = plant
    item = f.runner().run("LFS-1", issue=1)
    assert f".git/{name}" in systemic(f, item)


def test_a_rewritten_git_file_stops_a_run_in_a_linked_worktree(f):
    """A linked worktree's .git is a file that names the folder git reads. Rewritten to name another folder, here a
    copy of its own, it is a change."""
    main = f.repo
    f.repo = linked(f)
    folder = git_dir(f.repo)

    def plant(root, spec):
        other = shutil.copytree(folder, f.tmp / "other-gitdir")
        (other / "commondir").write_text(posix(main / ".git") + "\n")
        with open(root / ".git", "r+", encoding="utf-8") as dot_git:  # git hides it, and "w" cannot open a hidden file
            dot_git.write(f"gitdir: {posix(other)}\n")
            dot_git.truncate()

    f.engine.actions["plan"] = plant
    item = f.runner().run("LFS-1", issue=1)
    assert re.search(r"(?<![\w.-])\.git(?![\w./-])", systemic(f, item))  # the .git file, not a path under .git/


@pytest.mark.parametrize("worktree", ["linked", "second"], ids=["this worktree", "a second worktree"])
@pytest.mark.parametrize("name", ["commondir", "config.worktree"])
def test_a_commondir_or_config_worktree_changed_under_git_worktrees_stops_the_run(f, worktree, name):
    """Each folder under the main clone's .git/worktrees/ has a commondir and may have a config.worktree, which git
    reads for that worktree. A change to either, for the run's worktree or another one, is a change."""
    main = f.repo
    f.repo = linked(f)
    linked(f, "second")
    folder = git_dir(f.tmp / worktree)

    def plant(root, spec):
        if name == "commondir":
            (folder / name).write_text(posix(shutil.copytree(main / ".git", f.tmp / "copy.git")) + "\n")
        else:
            (folder / name).write_text(FSMONITOR)

    f.engine.actions["plan"] = plant
    item = f.runner().run("LFS-1", issue=1)
    assert f".git/worktrees/{folder.name}/{name}" in systemic(f, item)


@pytest.mark.parametrize("name", ["commondir", "config.worktree"])
def test_a_commondir_or_config_worktree_planted_in_a_plain_clone_stops_the_run(f, name):
    """In a plain clone, a new .git/commondir sends git to the folder it names, here a copy of .git, and git reads
    .git/config.worktree when extensions.worktreeConfig is on. Each one is a change."""
    def plant(root, spec):
        target = root / ".git" / name
        if name == "commondir":
            target.write_text(posix(shutil.copytree(root / ".git", f.tmp / "copy.git")) + "\n")
        else:
            target.write_text(FSMONITOR)

    f.engine.actions["plan"] = plant
    item = f.runner().run("LFS-1", issue=1)
    assert f".git/{name}" in systemic(f, item)


@pytest.mark.parametrize("form", ["long", "8.3 short"])
def test_a_plain_clone_snapshot_keeps_todays_paths_and_adds_config_worktree_and_commondir(f, monkeypatch, form):
    """In a plain clone without linked worktrees the folder is .git. Every snapshot of the run holds today's paths,
    .git/config and every file under .git/hooks/, plus .git/config.worktree and .git/commondir. On Windows git prints
    long path names, so a runner given the clone's 8.3 short name keeps the same paths."""
    hooks = f.repo / ".git" / "hooks"
    today = {".git/config", *(p.relative_to(f.repo).as_posix() for p in hooks.rglob("*") if p.is_file())}
    if form == "8.3 short":
        f.repo = short_name(f.repo)
    seen = readings(monkeypatch)
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item)[-1] == ("decide", "waiting")
    expected = today | {".git/config.worktree", ".git/commondir"}
    assert seen
    assert [set(r) ^ expected for r in seen] == [set()] * len(seen)  # each reading's extra or missing paths


@pytest.mark.parametrize("when", ["during a call", "outside any call"])
def test_the_systemic_message_names_the_changed_files_in_place_of_config_or_hooks(f, when):
    """The message names the watched files that changed. It no longer says .git/config or .git/hooks/ changed,
    since a change can now be a pointer file or a config.worktree."""
    hook = f.repo / ".git" / "hooks" / "post-checkout"
    if when == "during a call":
        f.engine.actions["plan"] = lambda root, spec: hook.write_text(HOOK)
    else:  # the route stage calls no agent, so its end sees the hook
        route = f.router

        def planting(work_item, ontology):
            hook.write_text(HOOK)
            return route(work_item, ontology)

        f.router = planting
    item = f.runner().run("LFS-1", issue=1)
    evidence = systemic(f, item, "plan" if when == "during a call" else "route")
    assert ".git/hooks/post-checkout" in evidence and ".git/config or .git/hooks/" not in evidence


def test_a_run_in_a_linked_worktree_that_changes_no_watched_file_still_plans(f):
    """Guard, passes today: the scheduled shift runs in a linked worktree, so the runner's own git there, and a second
    worktree that exists before the run, are no change."""
    f.repo = linked(f)
    linked(f, "second")
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item) == [("intake", "passed"), ("route", "passed"), ("plan", "passed"), ("decide", "waiting")]
