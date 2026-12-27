"""The runner puts a file back after an agent stage (Runner._restore, through _undo and _guard_paths) by its name as
written. Until 2026-12-22 git read the name as a pattern, so putting back z[1].txt also reset z1.txt, over a person's
uncommitted edit there. A symbolic link under [tests] heldout_paths comes back as the same link, and nothing is written
or removed through a link that took its place."""

import contextlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ontofactory.config import Config
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.runner import Runner, StageError, _is_link, _remove
from test_lifecycle_runner import git

AGENTS = ("z[1].txt", "app/[id]/page.tsx")  # the agent changes these
PERSONS = ("z1.txt", "app/i/page.tsx")  # which the names above also match as patterns
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="only Windows ignores case, and has junctions")
CHANGES = [(to, how) for to in ("shared", "shared/data.txt", "later.txt")  # what a link leads to, what a stage does
           for how in ("delete", "file", "folder", "lead elsewhere")]
CHANGES += [("later.txt", "fill"), ("shared/data.txt", "lose its folder")]
CHANGES += [("shared", "junction")] if os.name == "nt" else []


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


def test_what_git_puts_back_follows_a_persons_git_attributes_and_whole_folders_come_back(runner):
    """git writes a tracked file by the rules in .gitattributes, so a person's edit of that file is back before git puts
    another one back. A folder comes back when a link that leads to itself took its place, although git cannot list the
    files that are gone, but not a file that the person had deleted there (PR #112 review)."""
    repo = runner.repo
    for path in ("lines.txt", "app/gone.txt"):
        (repo / path).write_bytes(b"committed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "lines")
    (repo / "app/gone.txt").unlink()
    (repo / ".gitattributes").write_text("*.txt eol=lf\n")
    before = runner._snapshot()
    (repo / ".gitattributes").write_text("*.txt eol=crlf\n")
    (repo / "lines.txt").write_text("changed by the stage\n")
    shutil.rmtree(repo / "app")
    lead(repo / "app", "app/i")
    runner._undo(before)
    assert (repo / "lines.txt").read_bytes() == b"committed\n"
    assert (repo / AGENTS[1]).read_text() == (repo / PERSONS[1]).read_text() == "committed\n"
    assert not (repo / "app/gone.txt").exists()


def lead(link, to):
    """Make link lead to `to`, a path from link's folder or a whole one."""
    try:
        link.symlink_to(Path(to), target_is_directory=(link.parent / to).is_dir())  # Path: git has \ on Windows
    except OSError:
        pytest.skip("this machine cannot make links")


def junction(link, to):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)], check=True, capture_output=True)


@WINDOWS
def test_a_junction_in_the_place_of_a_persons_file_goes_first(runner, tmp_path):
    """git lists the files behind a junction as new ones, so the junction goes before they do (PR #112 review)."""
    (other := tmp_path / "other").mkdir()
    (other / "data.txt").write_text("a person's file\n")
    (mine := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    before = runner._snapshot()
    mine.unlink()
    junction(mine, other)
    runner._undo(before)
    assert mine.read_text() == "a person's edit\n" and (other / "data.txt").read_text() == "a person's file\n"


@WINDOWS
def test_a_file_that_a_junction_gives_a_second_name_comes_back(runner):
    """A junction under heldout_paths can lead to a folder of the same checkout, so its files have two names. What is
    new goes under both names before anything comes back, else the second removal takes the file (PR #112 review)."""
    for key in ("core.ignorecase", "core.fscache"):  # so git lists Notes.txt as new, and notes.txt as still there
        git(runner.repo, "config", key, "false")
    (folder := runner.repo / "heldout" / "work").mkdir(parents=True)
    (folder / "notes.txt").write_text("a person's file\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "held-out tests")
    notes = folder.rename(runner.repo / "work") / "notes.txt"
    junction(folder, notes.parent)
    runner.config.tests.heldout_paths = ["heldout/"]
    state = runner._checkout_state()
    notes.rename(notes.with_name("Notes.txt"))
    runner._clean_up(*state)
    assert [p.name for p in notes.parent.iterdir()] == ["notes.txt"] and notes.read_text() == "a person's file\n"


def listing(*tops):
    """Each path under tops, with where a link or junction leads, what a file holds, or None for a folder."""
    found = {}
    for root, dirs, files in (step for top in tops for step in os.walk(top)):
        for path in (Path(root, name) for name in (*dirs, *files) if name != ".git"):
            found[path] = os.readlink(path) if _is_link(path) else path.read_text() if path.is_file() else None
        dirs[:] = [d for d in dirs if found.get(Path(root, d), ".git") is None]  # go into no link
    return found


def files(*tops):
    """listing() without the folders, since an empty one can stay."""
    return {path: held for path, held in listing(*tops).items() if held is not None}


@pytest.mark.parametrize("folder, put_back", [
    ("heldout/", "_clean_up"), ("heldout/", "_guard_paths"), ("heldout/own/", "_clean_up"), ("lib/", "_undo"),
    *(pytest.param(folder, put_back, marks=WINDOWS) for folder, put_back in (
        ("HeldOut/", "_clean_up"), ("HeldOut/", "_guard_paths"), ("HeldOut/own/", "_clean_up")))])
def test_a_link_comes_back_as_it_was(runner, tmp_path, folder, put_back):
    """The held-out command or an agent can delete a link, put a file, a folder or another link in its place, or make
    or remove the file that it leads to. Each held-out link comes back, tracked or a person's own, and so does each
    tracked link elsewhere. The files behind it and behind the other link stay. On Windows the config may spell a
    held-out folder in another case than git (PR #112 review)."""
    repo, other = runner.repo, tmp_path / "other"
    runner.config.tests.heldout_paths = [folder] if folder != "lib/" else []
    git(repo, "config", "core.symlinks", "true")
    other.mkdir()
    (other / "data.txt").write_text("a person's file\n")
    links = []
    for to, how in CHANGES:
        place = repo / folder.lower() / f"{to.replace('/', ' ')}, {how}"
        (place / "shared").mkdir(parents=True)
        (place / "shared" / "data.txt").write_text("a person's file\n")
        lead(place / "link", to)
        lead(place / "chain", "link/data.txt" if to == "shared" else "link")
        links.append((place / "link", to, how))
    if "own" not in folder:
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "links")
    before, status = listing(repo, other), git(repo, "status", "--porcelain")
    state = runner._checkout_state() if put_back == "_clean_up" else [runner._snapshot()]
    for link, to, how in links:
        (link.parent / "chain").unlink()
        if how == "fill":
            (link.parent / to).write_text("made by the stage\n")
            continue
        if how == "lose its folder":
            shutil.rmtree(link.parent / "shared")
            continue
        link.unlink()
        if how == "file":
            link.write_text("made by the stage\n")
        elif how == "folder":
            (link / "sub").mkdir(parents=True)
            for new in (link / "data.txt", link / "sub" / "new.txt"):
                new.write_text("made by the stage\n")
        elif how == "lead elsewhere":
            lead(link, other if to == "shared" else other / "data.txt")
        elif how == "junction":
            junction(link, other)
    if put_back == "_guard_paths":
        with pytest.raises(StageError, match="(?i)heldout/.*restored"):
            runner._guard_paths("agent", *state, forbidden=[folder])
    else:
        getattr(runner, put_back)(*state)
    assert listing(repo, other) == before
    assert git(repo, "status", "--porcelain") == status


def test_a_link_to_the_same_content_does_not_pass_for_a_held_out_file(runner, tmp_path):
    """Code that verify runs can put a link to a copy in a held-out file's place. Verify's last check names it, and the
    clean-up after the held-out command brings the file back (PR #112 review)."""
    file, copy = runner.repo / "heldout" / "case.txt", tmp_path / "copy.txt"
    file.parent.mkdir()
    for path in (file, copy):
        path.write_text("the same\n")
    runner.config.tests.heldout_paths = ["heldout/"]
    held, state = runner._held_out_files(), runner._checkout_state()
    file.unlink()
    lead(file, copy)
    assert "heldout/case.txt" in runner._put_back_held_out(held)
    runner._clean_up(*state)
    assert not file.is_symlink() and file.read_text() == copy.read_text() == "the same\n"


@pytest.fixture
def folders(tmp_path):
    """The folder with the held-out files and another one, both a person's own, outside the checkout."""
    for folder in (made := (tmp_path / "kept", tmp_path / "other")):
        (folder / "sub").mkdir(parents=True)
        for name in ("data.txt", f"{folder.name}.txt"):
            (folder / name).write_text(f"in {folder.name}\n")
        lead(folder / "link", f"{folder.name}.txt")
        if os.name == "nt":
            junction(folder / "junction", folder / "sub")
    return made


@pytest.mark.parametrize("how", ["delete", "lead elsewhere", "folder"])
@pytest.mark.parametrize("make", [lead, pytest.param(junction, marks=WINDOWS)])
def test_a_held_out_folder_that_is_a_link_comes_back(runner, folders, make, how):
    """A person can keep the held-out folder elsewhere, with links of its own, and have a link to it in the checkout.
    When the held-out command deletes that link, leads it to another folder, or puts a folder with a link to that one
    in its place, the link comes back, and both folders stay as they are. A junction does not come back, and the
    clean-up names it. Verify's last check, which also runs without a held-out command, only names the link (PR #112
    review)."""
    (kept, other), link = folders, runner.repo / "heldout"
    make(link, kept)
    runner.config.tests.heldout_paths = ["heldout/sub/" if how == "folder" else "heldout/"]
    checkout, before, state = listing(runner.repo), listing(*folders), runner._checkout_state()
    held = runner._held_out_files()
    link.unlink()
    if how == "lead elsewhere":
        make(link, other)
    elif how == "folder":
        link.mkdir()
        (link / "new.txt").write_text("made by the command\n")
        make(link / "part", other)
    assert "could not put back heldout (it is a link, or was one)" in runner._put_back_held_out(held)
    assert listing(*folders) == before
    if make is junction:
        with pytest.raises(StageError, match="cannot make the junction heldout again"):
            runner._clean_up(*state)
    else:
        runner._clean_up(*state)
        assert listing(runner.repo) == checkout
    assert listing(*folders) == before


@pytest.mark.parametrize("deleted", [False, True], ids=["the link stays", "the link goes too"])
@pytest.mark.parametrize("make", [lead, pytest.param(junction, marks=WINDOWS)])
def test_a_link_on_the_way_that_leads_elsewhere_costs_a_person_no_file(runner, folders, tmp_path, make, deleted):
    """The link to the held-out folder can lead to another link, which a command then leads to another folder. The first
    link is or comes back as it was, but what is behind it is a person's own now. The clean-up and verify's last check
    leave it as it is and name the link (PR #112 review)."""
    (kept, other), link, via = folders, runner.repo / "heldout", tmp_path / "via"
    make(via, kept)
    make(link, via)
    runner.config.tests.heldout_paths = ["heldout/"]
    held, before, state = runner._held_out_files(), listing(*folders), runner._checkout_state()
    via.unlink()
    make(via, other)
    if deleted:
        link.unlink()
    with pytest.raises(StageError, match="heldout again" if deleted and make is junction else "somewhere else now"):
        runner._clean_up(*state)
    assert "could not put back heldout" in runner._put_back_held_out(held)
    assert listing(*folders) == before


@pytest.mark.parametrize("place, held", [("heldout", ["heldout/"]), ("heldout", ["heldout"]),
                                         ("heldout", ["heldout/deep/"]), ("tests/heldout", ["tests/"]),
                                         ("tests/heldout", ["tests/", "tests/heldout/"]),
                                         ("tests/heldout", ["tests/", "tests/heldout/deep/"])])
@pytest.mark.parametrize("swap, make", [
    ("data.txt", lead), ("sub", lead), ("deep", lead), *(pytest.param(folder, junction, marks=WINDOWS) for folder in (
        "sub", "deep"))])
def test_nothing_goes_through_a_new_link_behind_one_that_comes_back(runner, folders, tmp_path, swap, make, place,
                                                                    held):
    """The held-out command can delete the link to a person's folder, or put a folder in its place, and put a link in
    that folder. Only when the first link is back does the second one show. The clean-up names it, and changes nothing
    behind it, also not where the person had deleted a tracked file (PR #112 review)."""
    (kept, other), link = folders, runner.repo / place
    for folder in (link, *folders):
        for name in ("data.txt", "sub/data.txt", "sub/gone.txt", "deep/data.txt", "deep/gone.txt"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(f"in {folder.name}\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "held-out tests")
    shutil.rmtree(link)
    lead(link, kept)
    for folder in ("sub", "deep"):
        (kept / folder / "gone.txt").unlink()
    runner.config.tests.heldout_paths = held
    state = runner._checkout_state()
    link.unlink()
    (kept / swap).rename(tmp_path / "aside")
    make(kept / swap, other / swap)
    if swap != "data.txt":
        (link / swap).mkdir(parents=True)
        (link / swap / "gone.txt").write_text("made by the command\n")
    before = listing(*folders)
    with pytest.raises(StageError, match=f"the link {place}/{swap} is new"):
        runner._clean_up(*state)
    assert listing(*folders) == before


def test_a_held_out_path_behind_another_ones_link_is_checked_too(runner, folders, tmp_path):
    """heldout_paths can name a folder that a link inside another held-out folder leads to, by a second link. The
    held-out command can take the first link away and lead the second to another folder. The clean-up brings the first
    one back and names the second, and what is behind it stays (PR #112 review)."""
    (kept, other), outer, via = folders, runner.repo / "tests" / "outer", tmp_path / "via"
    (folder := tmp_path / "folder").mkdir()
    lead(via, kept)
    lead(folder / "part", via)
    outer.parent.mkdir()
    lead(outer, folder)
    runner.config.tests.heldout_paths = ["tests/", "tests/outer/part/"]
    before, state = listing(*folders), runner._checkout_state()
    outer.unlink()
    via.unlink()
    lead(via, other)
    with pytest.raises(StageError, match="the link tests/outer/part ends somewhere else now"):
        runner._clean_up(*state)
    assert _is_link(outer) and listing(*folders) == before


def test_a_link_comes_back_with_a_persons_own_link_behind_it(runner, folders):
    """A person's linked folder can hold a link of its own, and lack a file that git tracks behind both. The held-out
    command puts a folder with that file in the place of the first link, and all is back after the clean-up."""
    kept, link = folders[0], runner.repo / "tests" / "heldout"
    (link / "own").mkdir(parents=True)
    (link / "own" / "gone.txt").write_text("deleted by the person\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "held-out tests")
    shutil.rmtree(link)
    lead(link, kept)
    lead(kept / "own", kept / "sub")
    runner.config.tests.heldout_paths = ["tests/"]
    checkout, before, state = listing(runner.repo), listing(*folders), runner._checkout_state()
    link.unlink()
    (link / "own").mkdir(parents=True)
    (link / "own" / "gone.txt").write_text("made by the command\n")
    runner._clean_up(*state)
    assert listing(runner.repo) == checkout and listing(*folders) == before


def test_a_file_that_is_gone_under_its_other_name_stops_nothing(runner, tmp_path):
    """Links can give one file two names in the checkout. The held-out command can make that file where a person had
    deleted both, and it goes under the first name. Then the second has nothing to remove, so it does not stop the
    clean-up, although a link above it leads elsewhere now (PR #112 review)."""
    repo, via, kept, other = runner.repo, tmp_path / "via", tmp_path / "kept", tmp_path / "other"
    for name in ("early/gone.txt", "heldout/gone.txt"):
        (repo / name).parent.mkdir()
        (repo / name).write_text("deleted by the person\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "two files")
    shutil.rmtree(repo / "early")
    shutil.rmtree(repo / "heldout")
    kept.mkdir()
    other.mkdir()
    lead(via, kept)
    lead(repo / "heldout", via)
    lead(repo / "early", other)
    runner.config.tests.heldout_paths = ["heldout/"]
    state = runner._checkout_state()
    via.unlink()
    lead(via, other)
    (other / "gone.txt").write_text("made by the command\n")
    (repo / PERSONS[0]).write_text("changed by the command\n")
    runner._clean_up(*state)
    assert not (other / "gone.txt").exists() and (repo / PERSONS[0]).read_text() == "committed\n"


@pytest.mark.parametrize("made", ["part", "part/x.txt"])
@pytest.mark.parametrize("own", [False, True], ids=["nothing", "a link to nothing"])
def test_a_link_that_came_back_stays_when_git_has_a_folder_behind_it(runner, folders, own, made):
    """git can have a folder that a person's linked folder lacks, or where it has a link of the person's own. When the
    held-out command puts a folder in the place of the outer link, with a file where git has that folder or the file in
    it, git does not put its own folder in the place of that link, and the person's own link stays (PR #112 review)."""
    link = runner.repo / "tests" / "heldout"
    (link / "part").mkdir(parents=True)
    (link / "part" / "x.txt").write_text("in git\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "held-out tests")
    shutil.rmtree(link)
    if own:
        (folders[0] / "part").mkdir()
        lead(folders[0] / "part" / "x.txt", "nowhere.txt")
    lead(link, folders[0])
    runner.config.tests.heldout_paths = ["tests/"]
    checkout, before, state = listing(runner.repo), listing(*folders), runner._checkout_state()
    link.unlink()
    (link / made).parent.mkdir(parents=True)
    (link / made).write_text("made by the command\n")
    runner._clean_up(*state)
    assert listing(runner.repo) == checkout and listing(*folders) == before


@pytest.mark.parametrize("why", ["a file in its place", "it ends elsewhere"])
def test_an_edit_elsewhere_comes_back_when_a_held_out_link_cannot(runner, folders, tmp_path, why):
    """The held-out command can delete a file that a person edited, and change the link to the held-out folder in a way
    that the runner cannot put right. The edit comes back before the clean-up stops there (PR #112 review)."""
    (kept, other), link, via = folders, runner.repo / "heldout", tmp_path / "via"
    lead(via, kept)
    lead(link, via)
    (edit := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    runner.config.tests.heldout_paths = ["heldout/"]
    state = runner._checkout_state()
    edit.unlink()
    if why == "it ends elsewhere":
        (other / "new.txt").write_text("a person's file\n")
        via.unlink()
        lead(via, other)
    else:
        link.unlink()
        link.mkdir()
        (link / "data.txt").write_text("made by the command\n")
    before = listing(*folders)
    with pytest.raises(StageError, match="heldout"):
        runner._clean_up(*state)
    assert edit.read_text() == "a person's edit\n" and listing(*folders) == before


def held_open(call, name, error=StageError):
    """call, which fails for the path that ends in name, as when another process holds that file open."""
    def locked(*args, **kwargs):
        if str(args[-1]).endswith(name):
            raise error(f"another process holds {name} open")
        return call(*args, **kwargs)
    return locked


@pytest.mark.parametrize("change", ["write over it", "rename it", pytest.param("change its case", marks=WINDOWS)])
@pytest.mark.parametrize("error", ["git cannot write a file", "a new file cannot go", "a new link cannot go",
                                   "a link cannot come back"])
def test_a_persons_own_file_comes_back_after_an_error_elsewhere(runner, folders, monkeypatch, change, error):
    """Once the held-out command has changed or renamed a person's own file, and the new name is gone, only the runner
    has the content. Another path that cannot go back does not cost the person that file, nor one that a held-out link
    leads to (PR #112 review)."""
    (mine := runner.repo / "notes" / "plan.txt").parent.mkdir()
    mine.write_text("a person's file\n")
    lead(through := mine.with_name("link.txt"), folders[1] / "other.txt")
    lead(link := runner.repo / "heldout", folders[0])
    runner.config.tests.heldout_paths = ["heldout/", "notes/"]
    others, state = listing(*folders), runner._checkout_state()
    if change == "write over it":
        mine.write_text("made by the command\n")
        through.write_text("made by the command\n")
    else:
        mine.rename(mine.with_name("zzz.txt" if change == "rename it" else "Plan.txt"))
    if error == "git cannot write a file":
        (runner.repo / PERSONS[1]).write_text("made by the command\n")
        monkeypatch.setattr(runner, "_git", held_open(runner._git, PERSONS[1]))
    elif error == "a link cannot come back":
        link.unlink()
        (link / "__pycache__").mkdir(parents=True)
        (link / "__pycache__" / "made.pyc").write_text("bytecode, which the runner leaves alone\n")
    else:
        if error == "a new file cannot go":
            (runner.repo / "aaa.log").write_text("made by the command\n")
        else:
            lead(runner.repo / "aaa.log", folders[1] / "data.txt")
        monkeypatch.setattr(runner_mod, "_remove", held_open(runner_mod._remove, "aaa.log"))
    with pytest.raises(StageError):
        runner._clean_up(*state)
    assert mine.read_text() == "a person's file\n" and listing(*folders) == others


@pytest.mark.parametrize("blocked", [False, True], ids=["its folder is there", "its folder is a link now"])
@pytest.mark.parametrize("make", [lead, pytest.param(junction, marks=WINDOWS)])
def test_the_content_behind_a_link_that_cannot_come_back_is_not_lost(runner, folders, make, blocked):
    """The held-out command can change a person's file through the link to its folder, and then put a folder in the
    link's place. The file gets its content back, also when the link cannot come back. When the command also put a link
    in the place of the person's folder, the content goes to the path in the checkout (PR #112 review)."""
    (kept, other), link = folders, runner.repo / "heldout"
    link.mkdir()
    (link / "data.txt").write_text("in git, so git shows it behind the link too\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "held-out tests")
    shutil.rmtree(link)
    make(link, kept)
    runner.config.tests.heldout_paths = ["heldout/"]
    before, state = listing(*folders), runner._checkout_state()
    (link / "data.txt").write_text("made by the command\n")
    link.unlink()
    (link / "__pycache__").mkdir(parents=True)
    (link / "__pycache__" / "made.pyc").write_text("bytecode, which the runner leaves alone\n")
    if blocked:
        kept.rename(kept.with_name("moved"))
        lead(kept, other)
        before = listing(other)
    with pytest.raises(StageError):
        runner._clean_up(*state)
    assert listing(*([other] if blocked else folders)) == before
    copy = link / "data.txt"
    assert (copy.read_text() if copy.exists() else None) == ("in kept\n" if blocked else None)


def test_after_an_error_a_file_that_still_reads_as_before_stays(runner, folders, monkeypatch):
    """The held-out command can rename the file that a held-out link leads to, lead the link to the new name, and give
    the old name to another file of the person's. Then nothing is lost, and an error elsewhere in the clean-up does not
    make the runner write the content to the old name (PR #112 review)."""
    (mine := folders[0] / "data.txt").write_text("the held-out file\n")
    lead(via := folders[0] / "via.txt", mine)
    (link := runner.repo / "heldout" / "link.txt").parent.mkdir()
    lead(link, via)
    runner.config.tests.heldout_paths = ["heldout/"]
    state = runner._checkout_state()
    mine.rename(moved := mine.with_name("moved.txt"))
    (folders[0] / "kept.txt").rename(mine)
    via.unlink()
    lead(via, moved)
    (runner.repo / "aaa.log").write_text("made by the command\n")
    monkeypatch.setattr(runner_mod, "_remove", held_open(runner_mod._remove, "aaa.log"))
    with pytest.raises(StageError, match="holds aaa.log open"):
        runner._clean_up(*state)
    assert mine.read_text() == "in kept\n" and link.read_text() == "the held-out file\n"


@pytest.mark.parametrize("put_back", ["_undo", "_guard_paths"])
def test_an_error_after_an_agent_stage_costs_a_person_no_file(runner, folders, monkeypatch, put_back):
    """An agent can rename a person's own file, and put a link to another folder in the place of a folder with another
    one. When the runner stops at a new file, the first file comes back, and nothing goes through the link."""
    (mine := runner.repo / "notes" / "data.txt").parent.mkdir()
    mine.write_text("a person's file\n")
    (edit := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    before, others = runner._snapshot(), listing(*folders)
    edit.rename(edit.with_name("zzz.txt"))
    shutil.rmtree(mine.parent)
    lead(mine.parent, folders[1])
    (runner.repo / "aaa.log").write_text("made by the agent\n")
    monkeypatch.setattr(runner_mod, "_remove", held_open(runner_mod._remove, "aaa.log"))
    with pytest.raises(StageError, match="holds aaa.log open"):
        runner._undo(before) if put_back == "_undo" else runner._guard_paths("agent", before, allowed=["specs/"])
    assert edit.read_text() == "a person's edit\n" and listing(*folders) == others


@pytest.mark.parametrize("other, text", [
    (None, "a person's own file\n"), (None, "a person's edit\n"), ("zzz/own.txt", "a person's own file\n"),
    pytest.param("Zzz", "a person's own file\n", marks=WINDOWS)],
    ids=["a new name", "a copy is elsewhere", "the name of a folder", "the name of a file in another case"])
def test_a_persons_file_stays_under_its_new_name_when_its_place_is_taken(runner, other, text):
    """An agent can move a person's own file and put a folder in its place, with a file in it that git does not show.
    The runner cannot put the file back then, and stops. The content stays under the new name, unless that was the name
    of another file of the person's or of a folder with one, which comes back first (PR #112 review)."""
    (mine := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    (hide := runner.repo / ".git" / "info" / "exclude").parent.mkdir(exist_ok=True)
    hide.write_text("*.log\n")
    moved, own = runner.repo / "zzz", runner.repo / (other or "own.txt")
    own.parent.mkdir(exist_ok=True)
    own.write_text(text)
    before = runner._snapshot()
    own.unlink()
    if moved.is_dir():
        moved.rmdir()
    mine.rename(moved)
    mine.mkdir()
    (mine / "made.log").write_text("made by the agent\n")
    with pytest.raises(OSError):
        runner._undo(before)
    assert own.read_text() == text
    assert other or moved.read_text() == "a person's edit\n"


@pytest.mark.parametrize("locked", [False, True], ids=["the folder stops it", "git cannot write a file"])
def test_a_persons_file_comes_back_in_the_place_of_a_folder(runner, locked):
    """An agent can move a person's own file and put a folder in its place. The runner stops there, or at a path before
    it. The new files are gone by then, so the folder makes room for the person's file (PR #112 review)."""
    (mine := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    before = runner._snapshot()
    mine.rename(moved := runner.repo / "zzz.txt")
    (made := mine / "deep" / "made.txt").parent.mkdir(parents=True)
    made.write_text("made by the agent\n")
    (new := runner.repo / "new.txt").write_text("made by the agent too\n")
    (runner.repo / AGENTS[1]).write_text("made by the agent\n")  # by name before the person's file
    if locked:
        (runner.repo / ".git" / "index.lock").touch()
    with pytest.raises(StageError if locked else OSError):
        runner._undo(before)
    assert mine.read_text() == "a person's edit\n" and not moved.exists() and not new.exists()


def test_a_repository_in_the_place_of_a_persons_file_stays_whole(runner):
    """An agent can move a repository of the person's own to the place of a file of theirs. The file cannot go back
    then. No folder in the repository goes, since git needs the empty ones too (PR #112 review)."""
    (mine := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    git(runner.repo, "init", "-q", "--template=", "tool")
    before = runner._snapshot()
    mine.rename(moved := runner.repo / "zzz.txt")
    (runner.repo / "tool").rename(mine)
    with pytest.raises(OSError):
        runner._undo(before)
    assert git(mine, "rev-parse", "--git-dir") == ".git" and moved.read_text() == "a person's edit\n"


@pytest.mark.parametrize("make", [lead, pytest.param(junction, marks=WINDOWS)])
def test_no_folder_goes_when_a_link_is_in_one(tmp_path, make):
    for folder in ("top/empty", "top/folder/empty", "other/empty"):
        (tmp_path / folder).mkdir(parents=True)
    make(tmp_path / "top" / "folder" / "link", tmp_path / "other")
    were = listing(tmp_path)
    with pytest.raises(OSError):
        runner_mod._remove_folders(tmp_path / "top")
    assert listing(tmp_path) == were


@pytest.mark.parametrize("base", [False, True], ids=["the last check", "the run at the base"])
def test_a_file_that_is_back_after_an_error_is_not_named_as_lost(runner, base):
    """Code that verify runs can put a folder in the place of a held-out file. The write stops there, and the file comes
    back all the same. So neither the last check nor the put-back after a run at the base says that it is lost (PR #112
    review)."""
    (case := runner.repo / "heldout" / "case.txt").parent.mkdir()
    case.write_text("committed\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "a held-out test")
    case.write_text("a person's edit\n")
    runner.config.tests.heldout_paths = ["heldout/"]
    held = runner._held_out_files()
    with runner._held_out_edits_aside(held) if base else contextlib.nullcontext():
        case.unlink()
        (case / "deep").mkdir(parents=True)
    if not base:
        note = runner._put_back_held_out(held)
        assert "The runner put them back" in note and "heldout/case.txt" in note, note
    assert case.read_text() == "a person's edit\n"


def test_a_held_out_edit_behind_a_link_that_cannot_go_is_named(runner, tmp_path, monkeypatch):
    """A candidate test can move the held-out folder and leave a link to it that the runner cannot remove. What a person
    edited or deleted there reads as before through the link. It is not back all the same, so the error names it (PR
    #112 review)."""
    (held_out := runner.repo / "heldout").mkdir()
    for name in ("case.txt", "old.txt"):
        (held_out / name).write_text("committed\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "held-out tests")
    (held_out / "case.txt").write_text("a person's edit\n")
    (held_out / "old.txt").unlink()
    runner.config.tests.heldout_paths = ["heldout/"]
    monkeypatch.setattr(runner_mod, "_remove", held_open(runner_mod._remove, "heldout"))
    with pytest.raises(StageError, match=r"heldout/case\.txt \(.*heldout/old\.txt \("):
        with runner._held_out_edits_aside(runner._held_out_files()):
            held_out.rename(moved := tmp_path / "moved")
            (moved / "case.txt").write_text("a person's edit\n")
            (moved / "old.txt").unlink()
            lead(held_out, moved)


@WINDOWS
def test_a_name_that_a_person_deleted_costs_no_file_of_gits(runner):
    """A person can stage a file and delete it again, in a folder that has the name of one of git's files in another
    case. Git goes on listing the name. When an agent moves the folder above, git's file comes back with that folder
    and stays (PR #112 review)."""
    (page := runner.repo / PERSONS[1]).unlink()
    (own := page.with_name("Page.tsx") / "own.txt").parent.mkdir()
    own.write_text("a person's own file\n")
    git(runner.repo, "add", own.relative_to(runner.repo).as_posix())
    shutil.rmtree(own.parent)
    page.write_text("committed\n")
    before, app = runner._snapshot(), runner.repo / "app"
    app.rename(runner.repo / "moved")
    lead(app, "moved")
    with pytest.raises(StageError, match="restored"):
        runner._guard_paths("agent", before, allowed=["app/i/"])
    assert page.read_text() == "committed\n"


@pytest.mark.parametrize("put_back", ["_undo", "_guard_paths"])
@pytest.mark.parametrize("swap", ["a link to it", "a file", "a repository", "a repository with a link to a file",
                                  "a repository with a link to a folder"])
def test_a_persons_edit_comes_back_with_the_folder_that_an_agent_moved(runner, folders, swap, put_back):
    """An agent can move a folder and put a link to it, a file or a repository of its own in its place. An edit in the
    folder then reads the same through the link, or is where the stage may change files, so the runner puts back the
    folder and not the edit by name. The edit comes back all the same. git lists such a repository as one folder, with
    a / after its name, and no link in it. That link can lead to another file of the person's, which stays as it is
    (PR #112 review)."""
    git(runner.repo, "update-index", "--chmod=+x", PERSONS[1])
    git(runner.repo, "commit", "-q", "-m", "a script")
    (edit := runner.repo / PERSONS[1]).write_text("a person's edit\n")
    (other := folders[0] / edit.name).write_text("another file of the person's\n")
    app, before, were = runner.repo / "app", runner._snapshot(), files(runner.repo, *folders)
    app.rename(runner.repo / "moved")
    if swap == "a file":
        app.write_text("made by the agent\n")
    elif swap == "a link to it":
        lead(app, "moved")
    else:
        git(runner.repo, "rm", "-rq", "--cached", "app")
        git(runner.repo, "init", "-q", str(app))
    if swap.endswith("to a file"):
        edit.parent.mkdir()
        lead(edit, other)
    elif swap.endswith("to a folder"):
        lead(edit.parent, other.parent)
    if put_back == "_undo":
        runner._undo(before)
    else:
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["app/i/"])
    assert files(runner.repo, *folders) == were and os.access(edit, os.X_OK)


@pytest.mark.parametrize("put_back", ["_undo", "_guard_paths"])
def test_what_no_commit_has_comes_back_with_the_folder_that_an_agent_moved(runner, folders, put_back):
    """What is under heldout_paths, and a new file that a person staged, reads as before through a link to the folder
    that moved. All of it comes back when that link goes, a held-out link too, also in a folder that git has no file in,
    and so does a folder that the person has in the place of a tracked file. A tracked file that the person had deleted
    stays deleted (PR #112 review)."""
    (held := runner.repo / "app" / "held").mkdir()
    lead(held / "tracked", "../../../kept")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "a held-out link")
    lead(held / "own", "../../../kept/data.txt")
    (runner.repo / "new" / "held").mkdir(parents=True)
    for name in (AGENTS[1], PERSONS[1]):
        (runner.repo / name).unlink()
    (runner.repo / PERSONS[1]).mkdir()
    for name in ("app/held/test_own.py", "app/staged.txt", "new/held/test_own.py", "new/staged.txt",
                 f"{PERSONS[1]}/own.txt"):
        (runner.repo / name).write_text(f"a person's {name}\n")
    git(runner.repo, "add", "app/staged.txt", "new/staged.txt")
    runner.config.tests.heldout_paths = ["app/held/", "new/held/"]
    before, were = runner._snapshot(), files(runner.repo, *folders)
    for name in ("app", "new"):
        (runner.repo / name).rename(runner.repo / f"moved_{name}")
        lead(runner.repo / name, f"moved_{name}")
    if put_back == "_undo":
        runner._undo(before)
    else:
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["app/", "new/"])
    assert files(runner.repo, *folders) == were


def test_a_link_that_a_stage_may_make_is_not_written_through(runner, folders):
    """A stage can put a repository of its own in the place of a folder, and there, where it may change files, a link to
    another file of the person's in the place of a new file of theirs. git has no version of that file to put in the
    link's place, so the link stays, and so does what the other file holds (PR #112 review)."""
    (own := runner.repo / "app" / "i" / "own.txt").write_text("a person's new file\n")
    (other := folders[0] / "own.txt").write_text("another file of the person's\n")
    before = runner._snapshot()
    git(runner.repo, "rm", "-rq", "--cached", "app")
    shutil.rmtree(runner.repo / "app")
    git(runner.repo, "init", "-q", "app")
    own.parent.mkdir()
    lead(own, other)
    with pytest.raises(StageError, match="restored"):
        runner._guard_paths("agent", before, allowed=["app/i/"])
    assert other.read_text() == "another file of the person's\n"


def git_link(runner, to):
    """A link in app that git has, and that it brings back as one."""
    git(runner.repo, "config", "core.symlinks", "true")  # git for Windows writes a file with the link's text otherwise
    lead(link := runner.repo / "app" / "link", to)
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "a link")
    return link


@pytest.mark.parametrize("put_back, error", [
    ("_undo", None), ("_guard_paths", None), ("_undo", "git cannot check it out"), ("_undo", "another path stops it"),
    ("a repository", None)])
@pytest.mark.parametrize("gits, own", [("link", "link"), ("link", "link/data.txt"), ("i", "i"),
                                       ("i/page.tsx", "i/page.tsx/own.txt"),
                                       pytest.param("i", "I", marks=WINDOWS),
                                       pytest.param("link", "Link/data.txt", marks=WINDOWS)],
                         ids=["a file for a link", "a folder for a link", "a file for a folder", "a folder for a file",
                              "a file for a folder in another case", "a folder for a link in another case"])
def test_what_a_person_had_in_the_place_of_gits_comes_back(runner, folders, monkeypatch, gits, own, put_back, error):
    """A person can have a file or a folder in the place of a link, a file or a folder that git has. When an agent moves
    the folder above, or makes it a repository of its own, git brings its own back with that folder. Then the person's
    takes its place again, also when the runner has to stop before it gets there. Nothing is written to what the link
    leads to (PR #112 review)."""
    (between := runner.repo / "app.txt").write_text("committed\n")  # by name after app and before app/link
    git_link(runner, folders[0] if own.lower() == "link/data.txt" else folders[0] / "data.txt")
    between.unlink()
    app = runner.repo / "app"
    shutil.rmtree(app / gits) if gits == "i" else (app / gits).unlink()
    (app / own).parent.mkdir(exist_ok=True)
    (app / own).write_text("a person's own file\n")
    before, others = runner._snapshot(), listing(*folders)
    if put_back == "a repository":
        git(runner.repo, "rm", "-rq", "--cached", "app")
        git(runner.repo, "init", "-q", str(app))
    else:
        app.rename(runner.repo / "moved")
        lead(app, "moved")
    if error == "git cannot check it out":
        (runner.repo / ".git" / "index.lock").touch()
    elif error:
        between.write_text("made by the agent\n")
        monkeypatch.setattr(runner_mod, "_remove", held_open(runner_mod._remove, "app.txt"))
    if error:
        with pytest.raises(StageError, match="index.lock|holds app.txt open"):
            runner._undo(before)
    elif put_back == "_guard_paths":
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["app/i/"])
    else:
        runner._undo(before)
    assert (app / own).read_text() == "a person's own file\n" and listing(*folders) == others


def test_a_persons_folder_that_an_agent_may_change_comes_back_in_the_place_of_gits_link(runner, folders):
    """When the agent makes the folder above a repository of its own, git brings its link back with that folder. The
    link leads to another file with the name of the person's, and that one stays."""
    (link := git_link(runner, folders[0])).unlink()
    link.mkdir()
    (own := link / "data.txt").write_text("a person's own file\n")
    before, others = runner._snapshot(), listing(*folders)
    git(runner.repo, "rm", "-rq", "--cached", "app")
    git(runner.repo, "init", "-q", "app")
    with pytest.raises(StageError, match="restored"):
        runner._guard_paths("agent", before, allowed=["app/link/"])
    assert own.read_text() == "a person's own file\n" and listing(*folders) == others


def test_a_persons_copy_in_the_place_of_gits_link_costs_no_edit(runner):
    """A person can have a copy of a file in the place of git's link to that file, and an edit in the file. An agent can
    undo the edit and move the folder with the copy. Then git's link reads like the copy when it comes back with the
    folder, and not once the edit is back. The copy does not go through the link (PR #112 review)."""
    (edit := runner.repo / "app.txt").write_text("committed\n")  # by name after app and before app/link
    (copy := git_link(runner, edit)).unlink()
    copy.write_text("committed\n")
    edit.write_text("a person's edit\n")
    before, were = runner._snapshot(), files(runner.repo)
    edit.write_text("committed\n")
    (runner.repo / "app").rename(runner.repo / "moved")
    lead(runner.repo / "app", "moved")
    runner._undo(before)
    assert files(runner.repo) == were


@pytest.mark.parametrize("put_back", ["_undo", "_guard_paths"])
def test_a_persons_link_in_the_place_of_gits_costs_no_file_behind_that(runner, folders, put_back):
    """A person can have a folder with a link in it in the place of a link that git has. When an agent moves the folder
    above, git's link comes back with that folder, and leads to a file with the name of the person's link. That file
    stays (PR #112 review)."""
    (link := git_link(runner, folders[0])).unlink()
    link.mkdir()
    lead(link / "data.txt", "nothing")
    before, app, others = runner._snapshot(), runner.repo / "app", listing(*folders)
    app.rename(runner.repo / "moved")
    lead(app, "moved")
    if put_back == "_undo":
        runner._undo(before)
    else:
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["app/i/"])
    assert listing(*folders) == others


def test_gits_link_goes_where_an_agent_changed_a_link_of_the_persons(runner, folders):
    """A person can lead a link that git has to another folder. An agent can put a file in its place and move the folder
    above. git then brings its own link back, which leads to the wrong folder, and a link of the person's leads through
    it. So git's link goes, and the put-back stops there, as it does without the move (PR #112 review)."""
    (link := git_link(runner, folders[0])).unlink()
    lead(link, folders[1])
    lead(runner.repo / "own.txt", link / "data.txt")
    before, others = runner._snapshot(), listing(*folders)
    link.unlink()
    link.write_text("made by the agent\n")
    (runner.repo / "app").rename(runner.repo / "moved")
    lead(runner.repo / "app", "moved")
    with pytest.raises((OSError, StageError)):
        runner._undo(before)
    assert listing(*folders) == others


@pytest.mark.parametrize("to", ["data.txt", "sub"], ids=["to a file", "to a folder"])
def test_a_link_that_is_only_out_of_gits_index_comes_back_with_its_folder(runner, folders, to):
    """A person can keep a link that git has and take it only out of git's index. When an agent moves the folder above,
    git brings the link back with that folder, and it stays a link. A link to a file that the agent makes where the
    person had deleted one goes (PR #112 review)."""
    link, gone = git_link(runner, folders[0] / to), runner.repo / PERSONS[0]
    git(runner.repo, "rm", "-q", "--cached", "app/link")
    gone.unlink()
    before = runner._snapshot()
    (runner.repo / "app").rename(runner.repo / "moved")
    lead(runner.repo / "app", "moved")
    lead(gone, folders[0] / "data.txt")
    runner._undo(before)
    assert _is_link(link) and link.samefile(folders[0] / to) and not os.path.lexists(gone)


@pytest.mark.parametrize("name", ["app", pytest.param("App", marks=WINDOWS)])
def test_a_link_in_the_place_of_a_persons_file_costs_no_file_behind_it(runner, folders, name):
    """git has a folder where a person has a file of their own. An agent can make that file a link to another folder,
    and then a path that git has can lead to a file there, which the person did not delete in the checkout."""
    shutil.rmtree(runner.repo / "app")
    (mine := runner.repo / name).write_text("a person's file\n")
    (theirs := folders[0] / "i" / "page.tsx").parent.mkdir()
    theirs.write_text("in kept\n")
    before = runner._snapshot()
    mine.unlink()
    lead(mine, folders[0])
    with pytest.raises(OSError):
        runner._undo(before)
    assert theirs.read_text() == "in kept\n"


@pytest.mark.parametrize("folder", ["heldout/", pytest.param("HeldOut/", marks=WINDOWS)])
@pytest.mark.parametrize("swap", [False, True], ids=["changes it", "puts a link in its place"])
def test_what_is_behind_a_held_out_link_comes_back_only_where_it_was(runner, tmp_path, swap, folder):
    """A held-out link can lead to a file that git ignores. When the held-out command changes the file, its content
    comes back. When it puts a link to another file in its place, that file stays as it is, and the clean-up names the
    held-out link, also when the config spells its folder in another case than git (PR #112 review)."""
    data, link, other = runner.repo / "build" / "data.txt", runner.repo / "heldout" / "link", tmp_path / "other.txt"
    for path, content in ((data, "built\n"), (runner.repo / ".gitignore", "build/\n"), (other, "a person's file\n")):
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
    link.parent.mkdir()
    lead(link, "../build/data.txt")
    runner.config.tests.heldout_paths = [folder]
    state = runner._checkout_state()
    if swap:
        data.unlink()
        lead(data, other)
        link.unlink()
        with pytest.raises(StageError, match="(?i)the link heldout/link ends somewhere else now"):
            runner._clean_up(*state)
    else:
        data.write_text("changed\n")
        runner._clean_up(*state)
        assert data.read_text() == "built\n"
    assert other.read_text() == "a person's file\n"
    assert os.readlink(link) == str(Path("../build/data.txt"))


@pytest.mark.parametrize("put_back", ["_undo", "_guard_paths"])
@pytest.mark.parametrize("change", ["leave a link", pytest.param("change its case", marks=WINDOWS)])
def test_a_persons_edit_comes_back_from_a_new_name(runner, change, put_back):
    """An agent can rename a file that has a person's edit and leave a link to the new name in its place. On Windows it
    can also change only the case of the name. The old name then reads as before, so no list of changed paths has it,
    and until 2026-12-26 the edit went with the new name. A person's own link to the file stays a link."""
    (mine := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    if change == "leave a link":
        lead(runner.repo / "own.txt", mine.name)
    before, were, names = runner._snapshot(), files(runner.repo), sorted(os.listdir(runner.repo))
    if change == "leave a link":
        mine.rename(mine.with_name("zzz.txt"))
        lead(mine, "zzz.txt")
    else:
        git(runner.repo, "mv", mine.name, mine.name.upper())
    if put_back == "_undo":
        runner._undo(before)
    else:
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["specs/"])
    assert files(runner.repo) == were and sorted(os.listdir(runner.repo)) == names


@pytest.mark.parametrize("error", [False, True], ids=["no error", "an error after that"])
def test_an_edit_that_an_agent_renamed_over_another_one_comes_back(runner, error):
    """The new name can be that of another file with a person's edit. That edit comes back, and so does the one that was
    renamed, also when the runner stops at a path after that. A person's own link to that path stays a link."""
    mine, other = (runner.repo / path for path in PERSONS)
    mine.write_text("a person's edit\n")
    other.write_text("another edit of theirs\n")
    lead(runner.repo / "zz.txt", AGENTS[0])  # by name after that path
    before, were = runner._snapshot(), files(runner.repo)
    mine.replace(other)
    lead(mine, PERSONS[1])
    (runner.repo / AGENTS[0]).write_text("made by the agent\n")  # by name after both
    if error:
        (runner.repo / ".git" / "index.lock").touch()
        were[runner.repo / AGENTS[0]] = "made by the agent\n"
    with pytest.raises(StageError, match="index.lock") if error else contextlib.nullcontext():
        runner._undo(before)
    assert files(runner.repo) == were


@pytest.mark.parametrize("edited, text", [(True, "another text\n"), (False, "another text\n"), (True, "")],
                         ids=["an edit", "git's text", "an empty file"])
def test_an_edit_renamed_over_a_file_that_an_agent_may_change_comes_back(runner, edited, text):
    """The agent also makes the folder above that file a repository of its own. The runner puts that folder back with
    what the file had, a person's edit or git's text. The old name of the first edit, a link now, then reads that."""
    mine, other = (runner.repo / path for path in PERSONS)
    other.write_text(text)
    if not edited:
        git(runner.repo, "commit", "-q", "-a", "-m", "another text")
    mine.write_text("a person's edit\n")
    before = runner._snapshot()
    mine.replace(other)
    lead(mine, PERSONS[1])
    git(runner.repo, "rm", "-rq", "--cached", "app")
    git(runner.repo, "init", "-q", "app")
    with pytest.raises(StageError, match="restored"):
        runner._guard_paths("agent", before, allowed=["app/i/"])
    assert mine.read_text() == "a person's edit\n" and other.read_text() == text


@pytest.mark.parametrize("error, allowed", [(OSError("no git"), ["zzz.txt"]), (StageError("no git"), ["zzz.txt"]),
                                            (subprocess.TimeoutExpired("no git", 1), [])],
                         ids=["no start", "an error", "a timeout, and the new name may not stay"])
def test_an_edit_that_an_agent_moved_and_changed_comes_back_after_an_error(runner, monkeypatch, error, allowed):
    """The agent leaves a link to the new name. When git stops working at a path before that link, the runner does not
    write through the link. The edit comes back in its place, and the agent's file stays where it may be."""
    def fails(*args):
        raise error
    (mine := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    before = runner._snapshot()
    (runner.repo / AGENTS[1]).write_text("made by the agent\n")  # by name before the edit
    mine.unlink()
    (new := runner.repo / "zzz.txt").write_text("changed by the agent\n")
    lead(mine, new.name)
    monkeypatch.setattr(runner, "_git", fails)
    with pytest.raises(type(error), match="no git"):
        runner._guard_paths("agent", before, allowed=allowed)
    assert mine.read_text() == "a person's edit\n"
    assert new.read_text() == "changed by the agent\n" if allowed else not new.exists()


@pytest.mark.parametrize("theirs", [False, True])
def test_an_edit_comes_back_when_git_lists_a_name_that_the_locale_lacks(runner, monkeypatch, theirs):
    """os.lstat() raises for such a name, whether a person or an agent changed that file. No encoding has the name here,
    but Windows takes it."""
    git_proc, (edit, other) = runner._git_proc, (runner.repo / PERSONS[0], runner.repo / AGENTS[0])

    def listed(*args, **more):
        proc = git_proc(*args, **more)
        proc.stdout = proc.stdout.replace(AGENTS[0], "\ud800")
        return proc
    monkeypatch.setattr(runner, "_git_proc", listed)
    edit.write_text("a person's edit\n")
    if theirs:
        other.write_text("another edit\n")
    before = runner._snapshot()
    edit.write_text("changed by the agent\n")
    other.write_text("changed by the agent\n")
    with contextlib.nullcontext() if theirs or os.name == "nt" else pytest.raises(UnicodeEncodeError):
        runner._undo(before)
    assert edit.read_text() == "a person's edit\n"


@pytest.mark.parametrize("link", [False, True], ids=["an agent took it back", "git brings its folder back"])
def test_an_edit_comes_back_when_its_file_has_gits_text_and_is_in_use_at_first(runner, monkeypatch, link):
    """No snapshot has that text. On Windows a scanner can hold a new file for a moment."""
    (edit := runner.repo / PERSONS[1]).write_text("a person's edit\n")
    before, restore = runner._snapshot(), runner._restore
    if link:
        edit.parent.rename(runner.repo / "new")
        lead(edit.parent, runner.repo / "new")
    else:
        git(runner.repo, "checkout", "HEAD", "--", PERSONS[1])

    def in_use(file, content):
        raise PermissionError(f"another process holds {file} open")

    def slow(*args):
        with monkeypatch.context() as held:
            held.setattr(Path, "write_bytes", in_use)
            restore(*args)
    monkeypatch.setattr(runner, "_restore", slow)
    with pytest.raises(PermissionError, match="page.tsx"):
        runner._undo(before)
    assert edit.read_text() == "a person's edit\n"


def test_an_edit_that_an_agent_moved_over_the_file_behind_a_held_out_link_comes_back(runner, tmp_path):
    """The held-out text comes back there, and the edit's old name, a link now, then reads that text."""
    mine, link, kept = runner.repo / PERSONS[0], runner.repo / "heldout" / "test.txt", tmp_path / "kept.txt"
    runner.config.tests.heldout_paths = ["heldout/"]
    kept.write_text("held out\n")
    link.parent.mkdir()
    lead(link, kept)
    mine.write_text("a person's edit\n")
    before = runner._snapshot()
    mine.replace(kept)
    lead(mine, kept)
    runner._undo(before)
    assert mine.read_text() == "a person's edit\n" and link.read_text() == kept.read_text() == "held out\n"


def test_an_edit_is_named_when_a_persons_own_link_leads_to_another_edit_that_came_back(runner, tmp_path):
    """An agent can lead that link to the folder of the other edit, and leave a link there to a path that git ignores.
    The first edit is then written through both links, and over the other one. Once that one is back as a file, the
    name of the first edit reads it, so the error names the first one. Its text is still where it was."""
    mine, other, store = runner.repo / PERSONS[1], runner.repo / AGENTS[1], tmp_path / "store"
    (ignored := runner.repo / ".git" / "info" / "exclude").parent.mkdir(exist_ok=True)
    ignored.write_text("new.txt\n")
    mine.parent.rename(store)
    lead(mine.parent, store)
    mine.write_text("a person's edit\n")
    other.write_text("another edit of theirs\n")
    before = runner._snapshot()
    other.rename(runner.repo / "new.txt")
    lead(other, "../../new.txt")
    mine.parent.unlink()
    lead(mine.parent, other.parent)
    with pytest.raises(StageError, match="could not put back what a person had in app/i/page.tsx$"):
        runner._undo(before)
    assert (store / mine.name).read_text() == "a person's edit\n" and other.read_text() == "another edit of theirs\n"


@pytest.mark.parametrize("change", [False, True])
@pytest.mark.parametrize("keep", [None, lead, pytest.param(junction, marks=WINDOWS)])
def test_two_edits_that_an_agent_makes_one_file_both_come_back(runner, folders, keep, change):
    """An agent can put a link to a file with a person's edit in the place of another such file, and change the first
    one too. The other file's edit is written back through that link, so the first one comes back after it. A link or
    junction of the person's own that leads to one of the two stays, also one that git ignores."""
    mine, other = (runner.repo / path for path in PERSONS)
    if keep:
        shutil.rmtree(other.parent)
        keep(other.parent, folders[1])
        (ignored := runner.repo / ".git" / "info" / "exclude").parent.mkdir(exist_ok=True)
        ignored.write_text("app/i\n")
    mine.write_text("a person's edit\n")
    other.write_text("another edit of theirs\n")
    lead(runner.repo / "own.txt", mine.name)  # by name before the file
    before, were = runner._snapshot(), files(runner.repo, folders[1])
    mine.unlink()
    lead(mine, PERSONS[1])
    if change:
        other.write_text("made by the agent\n")
    runner._undo(before)
    assert files(runner.repo, folders[1]) == were


@WINDOWS
def test_an_edit_that_an_agent_leads_a_junction_to_stays(runner):
    """git goes through a junction in the place of its folder, and writes its file over the edit of that name there."""
    edit, gits = runner.repo / PERSONS[1], runner.repo / AGENTS[1]
    edit.write_text("a person's edit\n")
    before = runner._snapshot()
    shutil.rmtree(gits.parent)
    junction(gits.parent, edit.parent)
    runner._undo(before)
    assert edit.read_text() == "a person's edit\n"


@pytest.mark.parametrize("own", [False, True])
def test_an_edit_comes_back_when_its_name_leads_to_what_git_puts_back(runner, tmp_path, own):
    """An agent can move an edit to a path that git ignores, and lead its old name there through a link in the place of
    a file of git's. Once git has put that file back, the old name reads it. The edit is then back where it was. When it
    was behind a person's own link, the error names it, since that link still leads elsewhere."""
    edit, gits = runner.repo / PERSONS[1], runner.repo / AGENTS[1]
    (ignored := runner.repo / ".git" / "info" / "exclude").parent.mkdir(exist_ok=True)
    ignored.write_text("new.txt\n")
    if own:
        edit.parent.rename(tmp_path / "store")
        lead(edit.parent, tmp_path / "store")
    edit.write_text("a person's edit\n")
    before = runner._snapshot()
    edit.rename(runner.repo / "new.txt")
    gits.unlink()
    lead(gits, "../../new.txt")
    if own:
        edit.parent.unlink()
    lead(*(edit.parent, gits.parent) if own else (edit, gits))
    with pytest.raises(StageError, match="had in app/i/page.tsx$") if own else contextlib.nullcontext():
        runner._undo(before)
    assert (tmp_path / "store" / edit.name if own else edit).read_text() == "a person's edit\n"
    assert gits.read_text() == "committed\n" and not _is_link(gits)


def test_what_a_persons_own_link_read_comes_back_when_an_agent_led_it_to_another_edit(runner):
    """It comes back as a file, and the other edit comes back too."""
    mine, other, link = runner.repo / PERSONS[0], runner.repo / PERSONS[1], runner.repo / "own.txt"
    mine.write_text("a person's edit\n")
    other.write_text("another edit of theirs\n")
    lead(link, mine.name)
    before = runner._snapshot()
    link.unlink()
    lead(link, PERSONS[1])
    runner._undo(before)
    assert link.read_text() == mine.read_text() == "a person's edit\n" and not _is_link(link)
    assert other.read_text() == "another edit of theirs\n"


def test_each_file_comes_back_when_a_link_to_their_new_folder_goes(runner):
    """An agent can move a folder and leave a link to it where it may change files. When one of the new names has to go,
    so does the link, and the other files that a person had there come back as well. So does what their own link reads,
    as a file."""
    (own := runner.repo / "app" / "i" / "own.txt").write_text("a person's new file\n")
    (edit := runner.repo / PERSONS[1]).write_text("a person's edit\n")
    lead(own.with_name("link.txt"), "../../z1.txt")
    before = runner._snapshot()
    edit.parent.rename(runner.repo / "app" / "moved")
    lead(edit.parent, "moved")
    with pytest.raises(StageError, match="change: app/moved/page.tsx; they were restored"):
        runner._guard_paths("agent", before, allowed=["app/i", "app/moved/own.txt", "app/moved/link.txt"])
    assert own.read_text() == "a person's new file\n" and edit.read_text() == "a person's edit\n"
    assert own.with_name("link.txt").read_text() == "committed\n"
    assert not (runner.repo / "app" / "moved" / "page.tsx").exists()


@pytest.mark.parametrize("how", ["copy", "take", "leave a link", "change", "write later", "allow the copies"])
@pytest.mark.parametrize("make", [lead, pytest.param(junction, marks=WINDOWS)])
def test_edits_behind_a_persons_own_link_come_back(runner, tmp_path, make, how):
    """A person's own link to a folder can lead to their edits, and a link of theirs in that folder to more. An agent
    can lead the first link elsewhere and copy or take the edits there. The edits are then back where they were, as
    files. The error names each path that reads otherwise, since the first link still leads elsewhere. When the agent
    changed one of the edits first, or a person wrote there later, that text stays, and the edits come back in the place
    of the first link, also when the agent may keep the copies. The second link stays, and what is intact where it was
    is not written again."""
    here, place, other = runner.repo / "app" / "i", tmp_path / "store", runner.repo / AGENTS[1]
    edits = {"a.tsx": "an edit\n", "in/b.tsx": "an edit behind both links\n", "page.tsx": "a person's edit\n"}
    (here / "in").mkdir()
    for name in edits:
        (here / name).write_text("committed\n")
    git(runner.repo, "add", ".")
    git(runner.repo, "commit", "-q", "-m", "more")
    for folder, to in ((here / "in", tmp_path / "far"), (here, place)):
        folder.rename(to)
        make(folder, to)
    for name, edit in edits.items():
        (here / name).write_text(edit)
    other.write_text("another text\n")  # an edit of the person's too, which reads as what comes later below
    before, written = runner._snapshot(), (place / "a.tsx").stat().st_mtime_ns
    if how == "change":
        (here / "page.tsx").write_text("another text\n")
    elif how == "take":
        (here / "page.tsx").replace(other)
    elif how == "leave a link":
        (here / "page.tsx").rename(tmp_path / "taken.tsx")
        lead(here / "page.tsx", tmp_path / "taken.tsx")
    else:
        shutil.copytree(here, other.parent, dirs_exist_ok=True)
    _remove(here)
    make(here, other.parent)
    if how in ("write later", "allow the copies"):
        (place / "page.tsx").write_text("another text\n")
    if how in ("change", "write later", "allow the copies"):
        back = here
        if how == "allow the copies":
            with pytest.raises(StageError, match="restored"):
                runner._guard_paths("agent", before, allowed=["app/[id]/a.tsx", "app/[id]/in"])
        else:
            runner._undo(before)
        assert (place / "page.tsx").read_text() == "another text\n"
    else:
        back = place
        named = "app/i/a.tsx, app/i/in/b.tsx, app/i/page.tsx" if how == "copy" else "app/i/page.tsx"
        with pytest.raises(StageError, match=f"could not put back what a person had in {named}$"):
            runner._undo(before)
    assert {name: (back / name).read_text() for name in edits} == edits
    assert other.read_text() == "another text\n" and _is_link(place / "in") and not _is_link(place / "page.tsx")
    assert (place / "a.tsx").stat().st_mtime_ns == written


def test_an_edit_behind_a_persons_own_link_that_a_new_rule_hides_comes_back(runner, tmp_path):
    """git does not list the link any more, so it goes like a path that is not as before. The edit comes back in its
    place, as a file."""
    (edit := runner.repo / PERSONS[1]).parent.rename(tmp_path / "store")
    lead(edit.parent, tmp_path / "store")
    edit.write_text("a person's edit\n")
    before = runner._snapshot()
    (runner.repo / ".gitignore").write_text("/app/i\n")
    runner._undo(before)
    assert edit.read_text() == "a person's edit\n"


@pytest.mark.parametrize("new", ["there", "above it", "to a third folder"])
def test_a_link_in_the_place_of_the_folder_behind_a_persons_own_link_goes(runner, tmp_path, new):
    """An agent can put it there and lead the person's own link to a folder that has another edit of theirs. Both edits
    come back. The error names the first one, since the person's link still leads elsewhere. A new link above the folder
    stays. Nothing is written through a new link, also when it leads to a third folder of theirs."""
    edit, other, above = runner.repo / PERSONS[1], runner.repo / AGENTS[1], new == "above it"
    (third := tmp_path / "third").mkdir()
    (store := tmp_path / "apps" / other.parent.name).parent.mkdir()
    edit.parent.rename(store)
    lead(edit.parent, store)
    edit.write_text("a person's edit\n")
    other.write_text("another edit of theirs\n")
    before = runner._snapshot()
    shutil.rmtree(link := store.parent if above else store)
    lead(link, other.parent.parent if above else third if new == "to a third folder" else other.parent)
    edit.parent.unlink()
    lead(edit.parent, other.parent)
    with pytest.raises(StageError, match="could not put back what a person had in app/i/page.tsx$"):
        runner._undo(before)
    assert other.read_text() == "another edit of theirs\n" and _is_link(link) == above and not files(third)
    assert above or files(store) == {store / "page.tsx": "a person's edit\n"}


@pytest.mark.parametrize("copy", [False, True])
def test_a_link_in_the_place_of_the_checkout_stays(runner, tmp_path, copy):
    """An agent can move the checkout, or make a copy, and leave a link. An edit comes back through that link, since
    without it no file would be left in the checkout."""
    (edit := runner.repo / PERSONS[0]).write_text("a person's edit\n")
    before = runner._snapshot()
    edit.rename(edit.with_name("zzz.txt"))
    lead(edit, "zzz.txt")
    if copy:
        shutil.copytree(runner.repo, tmp_path / "copy", symlinks=True)
    runner.repo.rename(tmp_path / "moved")
    lead(runner.repo, tmp_path / ("copy" if copy else "moved"))
    runner._undo(before)
    assert _is_link(runner.repo) and not _is_link(edit) and edit.read_text() == "a person's edit\n"


def test_a_persons_own_link_that_reads_as_before_stays(runner, tmp_path):
    """It is in a folder behind another link of theirs, which an agent led to a folder that has an edit of that name."""
    mine, other, place = runner.repo / PERSONS[1], runner.repo / AGENTS[1], tmp_path / "store"
    mine.with_name("own.txt").write_text("a person's edit\n")
    mine.unlink()
    lead(mine, "own.txt")
    mine.parent.rename(place)
    lead(mine.parent, place)
    other.write_text("another edit of theirs\n")
    before = runner._snapshot()
    mine.parent.unlink()
    lead(mine.parent, other.parent)
    with pytest.raises(StageError, match="could not put back what a person had in app/i/page.tsx$"):
        runner._undo(before)
    assert other.read_text() == "another edit of theirs\n" and _is_link(place / mine.name)


@pytest.mark.parametrize("above", [False, True])
def test_an_edit_comes_back_in_a_folder_that_took_the_place_of_its_link(runner, tmp_path, above):
    """An agent can put the folder behind a person's own link in the place of that link, and leave a link in its old
    place, or nothing. Another link of theirs above the first one stays."""
    edit, place = runner.repo / PERSONS[1], tmp_path / "store"
    for folder, to in ((edit.parent, place), (runner.repo / "app", tmp_path / "apps"))[:1 + above]:
        folder.rename(to)
        lead(folder, to)
    edit.write_text("a person's edit\n")
    before = runner._snapshot()
    edit.parent.unlink()
    place.rename(edit.parent)
    if not above:
        lead(place, edit.parent)
    edit.rename(runner.repo / "new.txt")
    lead(edit, runner.repo / "new.txt")
    runner._undo(before)
    assert files(edit.parent) == {edit: "a person's edit\n"} and _is_link(runner.repo / "app") == above


@pytest.mark.parametrize("how", ["delete the folder", "delete it and leave a link", "move the folder in",
                                 "move the folder away", "rename the edit"])
@pytest.mark.parametrize("make", [lead, pytest.param(junction, marks=WINDOWS)])
def test_an_edit_comes_back_in_the_folder_behind_a_persons_own_link(runner, tmp_path, make, how):
    """And the link stays. An agent can delete the folder, which Windows would also find in lower case, as the runner
    compares names there. It can leave a link in its place, which goes when it leads to nothing or into the checkout.
    When the folder is elsewhere now, that link stays, since the folder can have files that git does not list. An agent
    can also rename the edit and leave a relative link, which Windows follows from the checkout when the person's own
    link is a junction."""
    edit, store = runner.repo / PERSONS[1], tmp_path / "My Store"
    edit.parent.rename(store)
    make(edit.parent, store)
    edit.write_text("a person's edit\n")
    (note := edit.with_name("note.txt")).write_text("git does not list this\n")
    before, new, away = runner._snapshot(), runner.repo / "app" / "new.txt", how == "move the folder away"
    if how.startswith("delete"):
        shutil.rmtree(store)
        if how == "delete it and leave a link":
            lead(store, tmp_path / "nowhere")
    elif how == "rename the edit":
        edit.rename(new)
        lead(edit, "../new.txt" if make is junction else new)
    else:
        if away:
            edit.rename(new)
            lead(edit, new)
        moved = store.rename((tmp_path if away else runner.repo) / "moved")
        lead(store, moved)
    # the person's link is in the way of the first try when it leads nowhere
    with pytest.raises(OSError) if how.startswith("delete") else contextlib.nullcontext():
        runner._undo(before)
    assert edit.read_text() == "a person's edit\n" and "My Store" in os.listdir(tmp_path)
    assert _is_link(edit.parent) and not _is_link(edit) and _is_link(store) == away
    assert not away or note.read_text() == "git does not list this\n"


def test_an_edit_that_cannot_come_back_is_named(runner, monkeypatch):
    edits = [runner.repo / path for path in PERSONS]
    for edit in edits:
        edit.write_text(f"a person's edit in {edit.name}\n")
    before = runner._snapshot()
    for edit in edits:
        edit.rename(edit.with_name("zzz.txt"))
        lead(edit, "zzz.txt")
    monkeypatch.setattr(runner_mod, "_remove", held_open(runner_mod._remove, "page.tsx", PermissionError))
    with pytest.raises(StageError, match="could not put back what a person had in app/i/page.tsx$"):
        runner._undo(before)
    assert edits[0].read_text() == "a person's edit in z1.txt\n"


@pytest.mark.parametrize("half", [b"", b"a person's"], ids=["an empty file", "half a file"])
def test_an_edit_that_is_cut_off_is_named_and_costs_no_other_edit(runner, monkeypatch, half):
    """An agent puts a link to one edit in the place of another. The disk is full when the first one comes back."""
    other, edit = (runner.repo / path for path in PERSONS)
    other.write_text("a person's other edit\n")
    edit.write_text("a person's edit\n")
    before, write = runner._snapshot(), Path.write_bytes
    other.unlink()
    lead(other, PERSONS[1])

    def full(self, data):
        write(self, data if data != before[PERSONS[1]] else half)
        if data == before[PERSONS[1]]:
            raise OSError(28, "No space left on device")
    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(StageError, match="could not put back what a person had in app/i/page.tsx$"):
        runner._undo(before)
    assert other.read_text() == "a person's other edit\n" and edit.read_bytes() == half


def save_meanwhile(runner, monkeypatch, *saved, text="saved meanwhile\n", error=None):
    """A person saves these files right after Runner._restore(), or right before its error."""
    restore = runner._restore

    def slow(*args):
        restore(*args)
        for file in saved:
            file.write_text(text)
        if error:
            raise error
    monkeypatch.setattr(runner, "_restore", slow)


@pytest.mark.parametrize("link", [None, lead, pytest.param(junction, marks=WINDOWS)])
def test_what_a_person_saves_during_the_put_back_stays(runner, tmp_path, monkeypatch, link):
    """In an edit that they also saved while the agent ran, with the same text, once the edit from before is back, in an
    edit that a link of an agent's and one of git's lead to, also behind a person's own link, and in a file that git
    does not list any more."""
    changed, edit, new = saved = [runner.repo / path for path in (*PERSONS, "new.txt")]
    git_link(runner, "i/page.tsx")
    if link:
        edit.parent.rename(tmp_path / "store")
        link(edit.parent, tmp_path / "store")
    for file in saved:
        file.write_text("a person's text\n")
    before = runner._snapshot()
    changed.write_text("saved meanwhile\n")
    lead(runner.repo / "link.txt", PERSONS[1])
    git(runner.repo, "rm", "-q", "--cached", "app/link")
    (ignored := runner.repo / ".git" / "info" / "exclude").parent.mkdir(exist_ok=True)
    ignored.write_text("new.txt\n")
    save_meanwhile(runner, monkeypatch, *saved)
    runner._undo(before)
    assert [file.read_text() for file in saved] == ["saved meanwhile\n"] * 3


@pytest.mark.parametrize("own, error", [(False, None), (True, None), (True, StageError("no git"))],
                         ids=["an agent's", "a person's own", "a person's own, and an error"])
def test_what_a_person_saves_through_a_link_during_the_put_back_stays(runner, monkeypatch, own, error):
    """An agent can move the folder of an edit and leave a link, where it may do that. It can also move the folder that
    a person's own link leads to, and then that link leads there again when the folder is back. One of the two files
    here is new, and only git's index has it."""
    edit, agents, new = runner.repo / PERSONS[1], runner.repo / AGENTS[0], runner.repo / "new"
    (added := edit.with_name("added.txt")).write_text("a person's new file\n")
    git(runner.repo, "add", "-N", "app/i/added.txt")
    if own:
        edit.parent.rename(runner.repo / "store")
        lead(edit.parent, runner.repo / "store")
    edit.write_text("a person's edit\n")
    before, folder = runner._snapshot(), runner.repo / "store" if own else edit.parent
    folder.rename(new)
    lead(folder, new)
    agents.write_text("made by the agent\n")
    save_meanwhile(runner, monkeypatch, edit, added, error=error)
    if own:
        with pytest.raises(StageError, match="no git") if error else contextlib.nullcontext():
            runner._undo(before)
    else:
        with pytest.raises(StageError, match="restored"):
            runner._guard_paths("agent", before, allowed=["app/", "new/"])
    assert edit.read_text() == added.read_text() == "saved meanwhile\n" and agents.read_text() == "committed\n"


@pytest.mark.parametrize("change", ["put a folder there", pytest.param("change its case", marks=WINDOWS),
                                    pytest.param("lead a junction to it", marks=WINDOWS)])
def test_what_a_person_saves_in_a_file_with_a_new_name_during_the_put_back_stays(runner, monkeypatch, change):
    """That name is in the list of changed paths and reads the save too. So the runner cannot take its text for git's
    without asking git, not even for a name that git has."""
    edit, gits, store = runner.repo / PERSONS[1], runner.repo / AGENTS[1], runner.repo / "store"
    if change == "put a folder there":  # in the place of a link of the person's behind another one
        (runner.repo / "app").rename(store)
        (store / "i").rename(store / "deep")
        lead(store / "i", "deep")
        lead(runner.repo / "app", "store")
    edit.write_text("a person's edit\n")
    before = runner._snapshot()
    if change == "put a folder there":
        edit.parent.unlink()
        edit.parent.mkdir()
        edit.write_text("made by the agent\n")
    elif change == "change its case":
        git(runner.repo, "mv", PERSONS[1], "app/i/Page.tsx")
    else:
        shutil.rmtree(gits.parent)
        junction(gits.parent, edit.parent)
    save_meanwhile(runner, monkeypatch, edit)
    runner._undo(before)
    assert edit.read_text() == "saved meanwhile\n"


def test_what_a_person_saves_while_the_files_come_back_stays(runner, monkeypatch):
    """They come back one by one. A person saves the first one once it is back, and the second one before its turn."""
    edits, write = [runner.repo / name for name in ("a.txt", "b.txt")], Path.write_bytes
    for edit in edits:
        edit.write_text("a person's file\n")
    before = runner._snapshot()
    for edit in edits:
        edit.rename(edit.with_name(f"new-{edit.name}"))
        lead(edit, f"new-{edit.name}")

    def slow(file, content):
        write(file, content)
        monkeypatch.setattr(Path, "write_bytes", write)
        for edit in edits:
            edit.write_text("saved meanwhile\n")
    monkeypatch.setattr(Path, "write_bytes", slow)
    runner._undo(before)
    assert [edit.read_text() for edit in edits] == ["saved meanwhile\n"] * 2


def test_what_a_person_saves_stays_when_it_is_what_git_has(runner, monkeypatch):
    """They can take back their own edit."""
    (edit := runner.repo / "own.txt").write_text("git's text\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "a file of the person's")
    edit.write_text("a person's edit\n")
    before = runner._snapshot()
    (runner.repo / AGENTS[0]).write_text("made by the agent\n")
    save_meanwhile(runner, monkeypatch, edit, text="git's text\n")
    runner._undo(before)
    assert edit.read_text() == "git's text\n"


def test_edits_moved_over_files_whose_names_start_with_a_space_are_not_lost(runner, monkeypatch):
    """The agent leaves links. One edit comes back, and what a person saves through the other link stays. git lists
    " 0.txt" first when it lists what HEAD has, and " 1.txt" when it lists what changed."""
    edits, names = [runner.repo / path for path in PERSONS], (" 0.txt", " 1.txt")
    for name in names:
        (runner.repo / name).write_text("git's text\n")
    git(runner.repo, "add", "-A")
    git(runner.repo, "commit", "-q", "-m", "names that start with a space")
    for edit in edits:
        edit.write_text("a person's edit\n")
    before = runner._snapshot()
    for edit, name in zip(edits, names):
        edit.replace(runner.repo / name)
        lead(edit, runner.repo / name)
    save_meanwhile(runner, monkeypatch, edits[1])
    runner._undo(before)
    assert [edit.read_text() for edit in edits] == ["a person's edit\n", "saved meanwhile\n"]


def test_what_a_person_saves_when_something_in_its_folder_changes_stays(runner, monkeypatch):
    """An agent's link leads to that folder. The folder's time, which is that of the save here, says nothing about when
    the agent wrote."""
    (edit := runner.repo / PERSONS[1]).write_text("a person's edit\n")
    before, snapshot = runner._snapshot(), runner._snapshot
    lead(runner.repo / "link", "app/i")

    def slow():
        found = snapshot()
        edit.write_text("saved meanwhile\n")
        os.utime(edit.parent, ns=(edit.stat().st_mtime_ns,) * 2)
        return found
    monkeypatch.setattr(runner, "_snapshot", slow)
    runner._undo(before)
    assert edit.read_text() == "saved meanwhile\n"


def test_a_file_that_an_editor_empties_before_it_writes_stays_empty(runner, monkeypatch):
    """The runner knows that text, since another file of the person's is empty. When it wrote its own text there, the
    editor would write over the start of that."""
    edit, empty = (runner.repo / path for path in PERSONS)
    edit.write_text("a person's edit\n")
    empty.write_text("")
    before = runner._snapshot()
    (runner.repo / AGENTS[0]).write_text("made by the agent\n")
    save_meanwhile(runner, monkeypatch, edit, text="")
    runner._undo(before)
    assert edit.read_text() == ""
