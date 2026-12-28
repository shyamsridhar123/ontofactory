"""Test-integrity guard: refuse a branch that weakens the test suite to get green.

Evidence: a 2026 migration benchmark (FreshBrew) found agents passing builds by deleting tests or
modules. Verification is only as good as the tests it runs, so before verify accepts a branch it
compares the branch with its merge base on the default branch and reports:
- test files deleted or renamed away,
- test functions (def test_...) that existed at the base and are gone,
- an increase in skip or expected-failure markers in any test file,
- a function in a test file with fewer assertions than at the base, or with assertions at the base and now gone,
  counted as weaker counts them,
- a change to a conftest.py or a pytest setting (SETTINGS_FILE, _pytest_part), in any letter case.
A legitimately obsolete test, assertion or setting is a decision for a person (a decision card), not for the agent.

Two verification fixes that both pilot arms share (gates/MISSION.md, phase 2) read the branch from git
objects only, so replay finds what the runner found:
- changed_tests lists the test functions a branch adds or changes. Verify needs one of them to fail on
  the base and pass on the branch (run_outcome, first_fail_to_pass): a test that shows the change.
- frozen_paths names the trusted-boundary tests and smoke scenarios a spec names. A separate agent writes
  them at plan time, and specs/<id>/checks.json (FROZEN_FILE) freezes their digests inside the spec hash
  decide records. frozen_check_edits lists each one that changed since, with what makes the change
  weaker on its face (weaker); whether the rest kept its assertion strength is a separate reviewer's call.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import itertools
import json
import re
import subprocess
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ..pdd.bend_app_snapshot import _git_command

if TYPE_CHECKING:
    from ..pdd.bend_manifest import BendManifest

TEST_FILE = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.py)$")
# a conftest.py, or a file that pytest 9 reads settings from; _pytest_part is the part of it that counts. Any case:
# pytest finds pytest.ini with Path.is_file(), so on a Windows host it also reads a PyTest.ini.
SETTINGS_FILE = re.compile(r"(^|/)(conftest\.py|\.?pytest\.(?:toml|ini)|pyproject\.toml|tox\.ini|setup\.cfg)$",
                           re.IGNORECASE)
TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(", re.M)
SKIP_MARK = re.compile(
    r"@pytest\.mark\.(?:skip|skipif|xfail)\b|@unittest\.(?:skip|skipIf|skipUnless|expectedFailure)\b"
    r"|\bpytest\.(?:skip|xfail)\(|\bself\.skipTest\("
)
FROZEN_FILE = "checks.json"  # in specs/<id>/: {"checks": {path: check_digest}}, inside the spec hash decide freezes
_CFG_PYTEST = re.compile(r"^\[tool:pytest\][^\n]*$(.*?)(?=^\[|\Z)", re.M | re.S)
_IMPORT_FAILED = re.compile(r"\b(?:ImportError|ModuleNotFoundError)\b")
_SHA = re.compile(r"[0-9a-f]{40}")
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _git(repo: Path, *args: str) -> str:
    command, env = _git_command(repo, *args)
    proc = subprocess.run(command, cwd=repo, capture_output=True, encoding="utf-8", errors="replace",
                          env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def integrity_problems(repo: str | Path, base_ref: str,
                       held_out: Callable[[str], bool] = lambda path: False) -> list[str]:
    """Problems that show the branch at HEAD (plus its working tree) weakened tests relative to base_ref. A path for
    which held_out is true counts as HEAD has it: no agent may change it, so a change on disk is taken as a person's."""
    repo = Path(repo)
    base = _git(repo, "merge-base", "HEAD", base_ref).strip()
    problems: list[str] = []
    tracked, head = (_git(repo, "ls-tree", "-r", "-z", "--name-only", tree).split("\0") for tree in (base, "HEAD"))

    def now(path: str) -> str | None:
        if held_out(path):
            return _git(repo, "show", f"HEAD:{path}") if path in head else None
        file = repo / path
        return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else None

    for path in [p for p in tracked if TEST_FILE.search(p)]:
        if (after := now(path)) is None:
            problems.append(f"test file deleted or moved: {path}")
            continue
        before = _git(repo, "show", f"{base}:{path}")
        gone = sorted(set(TEST_DEF.findall(before)) - set(TEST_DEF.findall(after)))
        if gone:
            problems.append(f"{path}: test functions removed: {', '.join(gone)}")
        added_skips = len(SKIP_MARK.findall(after)) - len(SKIP_MARK.findall(before))
        if added_skips > 0:
            problems.append(f"{path}: {added_skips} skip or expected-failure marker(s) added")
        if after != before and (new := _assertions(after.encode())) is not None:
            old = _assertions(before.encode()) or {}
            # a renamed class, or a test moved into a class, changes its key; a removed test is reported above
            problems += [f"{path}: {name} is gone" for name, n in old.items()
                         if n and name not in new and name.rpartition(".")[2] not in gone]
            problems += [f"{path}: {line}" for line in _fewer(old, new, "at the base")]
    settings = {p for p in tracked if SETTINGS_FILE.search(p)}
    listed = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    for path in sorted(settings | {p for p in listed if SETTINGS_FILE.search(p)}):
        before = _git(repo, "show", f"{base}:{path}") if path in settings else None
        if _pytest_part(path, before) != _pytest_part(path, now(path)):
            problems.append(f"{path}: pytest configuration changed")
    return problems


def _pytest_part(path: str, text: str | None) -> object:
    """What verify compares in a SETTINGS_FILE: the [tool.pytest] table of a pyproject.toml (it holds ini_options) and
    the [tool:pytest] section of a setup.cfg, or None when the file has none; the whole text of any other file and of a
    pyproject.toml that does not parse."""
    name = PurePosixPath(path).name.lower()
    if text is not None and name == "setup.cfg":
        return section[1] if (section := _CFG_PYTEST.search(text)) else None
    if text is not None and name == "pyproject.toml":
        try:
            tool = tomllib.loads(text).get("tool")
        except tomllib.TOMLDecodeError:
            return text
        return tool.get("pytest") if isinstance(tool, dict) else None
    return text


# ---------------------------------------------------------------- git objects
def _commit(sha: str) -> str:
    if not (isinstance(sha, str) and _SHA.fullmatch(sha)):  # git must never see an option in its place
        raise ValueError(f"{sha!r} is not a 40-hex commit")
    return sha


def diff(repo: str | Path, base: str, head: str) -> list[tuple[str, str]]:
    """(status letter, path) of each file that differs between two commits, from git objects; a rename is a delete
    and an add. The paths are from the root of the repository, also when repo is a folder inside it.
    --ignore-submodules=none: a clone's diff.ignoreSubmodules, or a .gitmodules file in its folder, would hide a
    submodule's new commit, and the runner and replay would then list two changes. diff.relative=false: in a clone
    that sets diff.relative, git would name the paths from repo and list no change outside it, where show and _sizes
    read from the root (PR #121 review)."""
    command, env = _git_command(repo, "-c", "diff.relative=false", "diff", "--no-color", "--no-renames",
                                "--ignore-submodules=none", "--name-status", "-z", _commit(base), _commit(head), "--")
    proc = subprocess.run(command, capture_output=True, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError(f"git diff {base[:12]} {head[:12]} in {repo}: {proc.stderr.decode('utf-8', 'replace').strip()}")
    parts = proc.stdout.decode("utf-8", "replace").split("\0")
    return [(parts[i][:1], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


def show(repo: str | Path, commit: str, path: str) -> bytes | None:
    """The bytes of path at commit, from git objects; None when the commit has no such file."""
    command, env = _git_command(repo, "cat-file", "blob", f"{_commit(commit)}:{path}")
    proc = subprocess.run(command, capture_output=True, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return proc.stdout if proc.returncode == 0 else None


def _sizes(repo: str | Path, commit: str) -> dict[str, int]:
    """The bytes of each file of commit by its path, as git records them: git reads no file for this, but it reads
    every folder of the commit, so the clone must hold them all. The paths are from the root of the repository, as
    diff and show name them, also when repo is a folder inside it (--full-tree). A path that git holds as no file,
    such as a submodule, has no entry, and neither has a file whose object this clone does not hold: git writes BAD
    for its size. A name is decoded as diff decodes it."""
    # shortcut: lists every file of the commit to learn the sizes of the changed ones, ask git for the changed
    # entries alone (diff --raw, then cat-file --batch-check) when a repository is large enough for the listing to
    # show in a verify's time
    command, env = _git_command(repo, "ls-tree", "-r", "-l", "-z", "--full-tree", _commit(commit))
    proc = subprocess.run(command, capture_output=True, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError(f"git ls-tree {commit[:12]} in {repo}: {proc.stderr.decode('utf-8', 'replace').strip()}")
    sizes: dict[str, int] = {}
    for entry in filter(None, proc.stdout.decode("utf-8", "replace").split("\0")):
        meta, _, path = entry.partition("\t")  # mode, type, object id and size, then a tab and the path
        size = meta.split()[3]
        if size.isdigit():  # else "-" for what is no file, or BAD for a file whose object this clone does not hold
            sizes[path] = int(size)
    return sizes


def _text(data: bytes | None) -> str | None:
    return None if data is None else data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")


# shortcut: a first estimate with no run behind it, set it from the files the first real items leave not shown; a new
# value changes the text of every diff with a not-shown line that names it, so raise runner.REVIEW_DIFF_VERSION with it
PATCH_FILE_MAX = 1_000_000  # bytes of one side of a file that patch() still shows
# shortcut: a first estimate from timings on one machine, where the two slowest files that were tried took 5 to 11 s
# (PR #121), set it from the files the first real items leave not shown; a new value changes which files a diff
# shows, so raise runner.REVIEW_DIFF_VERSION with it
PATCH_WORK_MAX = 10_000_000  # steps that patch() spends to compare the two versions of one file (_Matcher)


def patch(repo: str | Path, base: str, head: str, skip: Sequence[str] = ()) -> str:
    """The change from base to head as text for a reviewer, from git objects alone. For each file that differs, in
    path order: a line with its status letter and path, then the unified diff of its two versions (_hunks on _lines,
    so a change between CRLF and LF, of a BOM or of the last line's end alone shows no line). A file with a NUL byte
    or more than PATCH_FILE_MAX bytes on a side, a file that git holds as no file (a submodule), a file whose object
    this clone does not hold and a file whose name holds U+FFFD have a line that says the file is not shown, in place
    of the diff: for a missing object, the line's words are "no file in git". git's record of a file's size decides
    before any read (_sizes), so a file over the limit never comes into memory where each path names one file. A
    hand-made tree can break that, with one name twice or with a folder named ".": the read then finds another file
    than the one whose size was listed. So the bytes that are read are counted too, and no tree has a side over the
    limit shown. A file whose two versions cost more than PATCH_WORK_MAX steps to compare has a line that says so, in
    place of the diff (_hunks). diff writes U+FFFD in place of the bytes of a name that are not valid UTF-8, and show
    finds a file by that decoded name, which two such names can share. A shown file with a byte that is not valid
    UTF-8 on a side has a line that says its text is escaped (_lines). A path that is an entry of skip is left out; an
    entry is spelled as git names the path, so every host builds one text from one skip. A path with a double quote,
    a backslash or a character outside printable ASCII is written as a JSON string, so no file name can start a line
    of its own and no Python version's Unicode tables decide how a name is written. The text has no file modes: a
    symbolic link reads as a file whose text is its target, and a change of mode alone shows no line.

    `git diff` does not write this text: git's patch text changes with the git version and with attribute files that
    are no git objects, and _git_command's --literal-pathspecs rules out leaving a folder out in the same call. Here
    replay rebuilds the same text on another host and git, from any clone that holds every object of the two
    commits. Where git cannot list the changes or the sizes, as with a clone's diff.orderFile that names no file,
    patch raises an error and builds no text. Its one outside input is difflib, as `ontofactory check` has ast."""
    left_out = set(skip)
    out: list[str] = []
    sizes = [_sizes(repo, base), _sizes(repo, head)]
    # shortcut: two git processes per changed file and the whole text in memory, read blobs with one `git cat-file
    # --batch` when a branch with thousands of changed files shows up
    # by path, then by status: two names that decode to one path would else keep git's order, which a clone's
    # diff.orderFile sets
    for status, path in sorted(diff(repo, base, head), key=lambda pair: (pair[1], pair[0])):
        if path in left_out:
            continue
        plain = path.isascii() and path.isprintable() and not set(path) & set('"\\')
        shown = path if plain else json.dumps(path)
        out.append(f"{status} {shown}")
        there = (status != "A", status != "D")  # the sides that hold the file
        # a path with no size is no file in git, or its object is missing here: it counts as one over the limit, so
        # neither is read
        fits = "\ufffd" not in path and all(side.get(path, PATCH_FILE_MAX + 1) <= PATCH_FILE_MAX
                                            for side, held in zip(sizes, there) if held)
        old, new = (show(repo, commit, path) if fits and held else b"" for commit, held in zip((base, head), there))
        if (not fits or old is None or new is None
                or any(b"\0" in side or len(side) > PATCH_FILE_MAX for side in (old, new))):
            out.append(f"(not shown: a binary file, a file over {PATCH_FILE_MAX} bytes, no file in git, or a name "
                       "that holds U+FFFD or is not valid UTF-8)")
            continue
        # a side has a byte that is not valid UTF-8: only there do the two ways to decode it give two texts
        escape = any(side.decode(errors="replace") != side.decode(errors="backslashreplace") for side in (old, new))
        hunks = _hunks(_lines(old, escape), _lines(new, escape), shown)
        if hunks is None:
            out.append(f"(not shown: comparing the two versions of this file takes over {PATCH_WORK_MAX} steps)")
            continue
        if escape:  # the text says so: else a backslash that is written twice reads as two backslashes
            out.append("(escaped: each byte that is not valid UTF-8 is written as \\xNN, and each backslash as two)")
        out += hunks
    return "".join(line + "\n" for line in out)


class _TooMuchWork(Exception):
    """A _Matcher's searches cost more than PATCH_WORK_MAX steps."""


class _Matcher(difflib.SequenceMatcher):
    """difflib's matcher with a bound on its work, so that no file an agent writes holds verify or replay up for
    long: difflib's time grows with the square of the lines and faster where few texts repeat (PR #121 review). A
    search for the longest block that two ranges share costs one step for each old line it reads and one for each
    place where difflib's index of the new version holds that line, which is how often the search's inner loop can
    run. From 200 lines on, the index holds no line that comes over len // 100 + 1 times in the lines that the
    matcher gets as the new version: in _hunks, those between the shared start and end. The count follows from the
    two versions alone, so the runner and replay stop at the same file on every host."""

    def __init__(self, a: list[str], b: list[str]):
        super().__init__(None, a, b)
        self.left = PATCH_WORK_MAX
        self.cost = list(itertools.accumulate((1 + len(self.b2j.get(line, ())) for line in a), initial=0))

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        self.left -= self.cost[len(self.a) if ahi is None else ahi] - self.cost[alo]
        if self.left < 0:
            raise _TooMuchWork
        return super().find_longest_match(alo, ahi, blo, bhi)


def _hunks(old: list[str], new: list[str], name: str) -> list[str] | None:
    """The unified diff of a file's two versions as difflib.unified_diff writes it, with three lines of context: the
    two header lines with name, then each hunk. No line when the versions hold the same lines. None when comparing
    them costs more than PATCH_WORK_MAX steps (_Matcher).

    difflib compares only the lines between those that both versions share at the start and at the end. The context
    before the first change and after the last one comes from those shared lines, so each hunk has the file's own
    lines around it. difflib finds a shared block by a line that its index holds (_Matcher), and where two ranges
    share no such line it matches only the equal lines at their start. So without the cut a one-line change in a
    file of 200 or more equal lines shows every line after it as replaced (PR #121 review)."""
    most = min(len(old), len(new))
    start = next((i for i in range(most) if old[i] != new[i]), most)
    end = next((i for i in range(most - start) if old[-1 - i] != new[-1 - i]), most - start)
    # shortcut: between two changes that lie far apart in a file of lines that difflib's index leaves out, the diff
    # still shows the lines between as replaced, use another matcher when the diff of a real item shows that
    try:
        middle = _Matcher(old[start:len(old) - end], new[start:len(new) - end]).get_grouped_opcodes(3)
        groups = [[(tag, *(at + start for at in where)) for tag, *where in group] for group in middle]
    except _TooMuchWork:
        return None
    if groups:  # neither end of the lines between is shared: no context yet before the first change or after the last
        before, after, old_end, new_end = min(start, 3), min(end, 3), len(old) - end, len(new) - end
        groups[0].insert(0, ("equal", start - before, start, start - before, start))
        groups[-1].append(("equal", old_end, old_end + after, new_end, new_end + after))
    out = [f"--- a/{name}", f"+++ b/{name}"] if groups else []
    for group in groups:
        (_, i1, _, j1, _), (_, _, i2, _, j2) = group[0], group[-1]
        out.append(f"@@ -{_span(i1, i2 - i1)} +{_span(j1, j2 - j1)} @@")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out += [" " + line for line in old[i1:i2]]
            else:  # replace, delete or insert: one of the two ranges can be empty
                out += ["-" + line for line in old[i1:i2]] + ["+" + line for line in new[j1:j2]]
    return out


def _span(start: int, length: int) -> str:
    """A hunk's range of lines as difflib writes it: the number of the first line, then the number of lines unless
    it is 1. A range with no line names the line before it."""
    return f"{start + 1}" if length == 1 else f"{start + (1 if length else 0)},{length}"


def _lines(data: bytes, escape: bool) -> list[str]:
    """data as _text reads it, split on LF only (str.splitlines also splits on form feed and U+2028); a final LF ends
    the last line and starts no empty one. A byte that is not valid UTF-8 is written as its \\xNN escape: as the
    U+FFFD that _text gives the checks, two versions that differ in such bytes alone would read as one. With escape,
    which patch sets for both versions of a file when either has such a byte, each backslash of the file is written
    twice, so the escape is no text that a file can hold."""
    if escape:
        data = data.replace(b"\\", b"\\\\")
    lines = data.decode("utf-8-sig", errors="backslashreplace").replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _parse(data: bytes | None) -> ast.Module | None:
    try:
        return None if data is None else ast.parse(data)
    except (SyntaxError, ValueError, RecursionError):
        return None


# ---------------------------------------------------------------- a test that fails on the base
def test_side(path: str) -> bool:
    """A file on the test side of a change: a test file, a conftest.py, or anything under a tests or test directory.
    Verify lays the branch's versions of these over the base to run a test there."""
    parts = PurePosixPath(path).parts
    return bool(TEST_FILE.search(path)) or parts[-1] == "conftest.py" or bool({"tests", "test"} & set(parts[:-1]))


def changed_tests(repo: str | Path, base: str, head: str) -> list[str]:
    """Ids (path::name, or path::Class::name for a method) of the test functions head adds or whose code it changes
    against base, in path order and then source order, read from git objects. A test that only moved is the same."""
    found = []
    for status, path in diff(repo, base, head):
        if status == "D" or not TEST_FILE.search(path):
            continue
        before = _tests(show(repo, base, path))
        found += [f"{path}::{name}" for name, dump in _tests(show(repo, head, path)).items()
                  if before.get(name) != dump]
    return found


def _tests(data: bytes | None) -> dict[str, str]:
    """{name or Class::name: AST dump without line numbers} of a module's test functions and methods, in source
    order."""
    tree, found = _parse(data), {}
    for node in tree.body if tree else ():
        if isinstance(node, _DEFS) and node.name.startswith("test"):
            found[node.name] = ast.dump(node)
        elif isinstance(node, ast.ClassDef):
            found |= {f"{node.name}::{s.name}": ast.dump(s) for s in node.body
                      if isinstance(s, _DEFS) and s.name.startswith("test")}
    return found


def run_outcome(output: str, returncode: int) -> str:
    """passed, failed or not run, for one run of one test. failed: it ran and failed or errored, or its module could not
    import the code it tests (no summary, and ImportError or ModuleNotFoundError in the output: the mission gate's
    rule for bench modules). passed: it passed and exited 0, or a command that prints no summary exited 0, as trusted
    tests are judged. Anything else never reached the test (the sandbox down, a skip, nothing collected): not run."""
    from ..pdd.verify import summary_counts

    counts = summary_counts(output)
    if counts is None:
        return "failed" if _IMPORT_FAILED.search(output) else "passed" if returncode == 0 else "not run"
    if counts.get("failed") or counts.get("error"):
        return "failed"
    clean = counts.get("passed") and not any(counts.get(k) for k in ("skipped", "xfailed", "xpassed"))
    return "passed" if clean and returncode == 0 else "not run"


def first_fail_to_pass(tried: list[dict]) -> str | None:
    """The first test in tried ({test, head, base} outcomes) that passed at the head and failed at the base."""
    return next((t["test"] for t in tried if t.get("head") == "passed" and t.get("base") == "failed"), None)


# ---------------------------------------------------------------- checks frozen with the spec
def frozen_paths(spec_dir: str | Path, *, bend: BendManifest | None = None) -> list[str]:
    """The checks a spec names, which decide freezes with it: the file of each trusted entry's test in contracts.py
    and each .py file build-plan.md names in backticks under "## Smoke scenarios", as repository paths with forward
    slashes, sorted."""
    from ..ontology.build import read_contracts

    spec_dir = Path(spec_dir)
    if bend is not None or (spec_dir / "bend.json").exists():
        if bend is None or spec_dir.name != bend.item or not (spec_dir / "bend.json").is_file() or (
                hashlib.sha256((spec_dir / "bend.json").read_bytes()).hexdigest() != bend.manifest_sha256):
            raise ValueError("the matching Bend manifest is required for frozen-check discovery")
    contracts, plan = spec_dir / "contracts.py", spec_dir / "build-plan.md"
    try:
        trusted = read_contracts(contracts)["trusted"] if contracts.is_file() else []
    except (SyntaxError, ValueError, RecursionError):  # prove reports a spec that does not read
        trusted = []
    found = {t["test"].split("::", 1)[0] for t in trusted}
    if bend is not None:
        found.update(bend.boundary_files)
    text = plan.read_text(encoding="utf-8", errors="replace") if plan.is_file() else ""
    if section := re.search(r"^##\s+Smoke scenarios\s*$(.*?)(?=^##?\s|\Z)", text, re.M | re.S):
        found |= set(re.findall(r"`([^`\s]+\.py)`", section[1]))
    return sorted({p.strip().replace("\\", "/").removeprefix("./") for p in found if p.strip()})


def check_digest(data: bytes) -> str:
    """sha256 of a check's text with BOM, line endings and trailing whitespace normalized, as the spec hash reads its
    files, so a checkout's line endings never read as an edit."""
    lines = _text(data).split("\n")
    return hashlib.sha256("\n".join(line.rstrip() for line in lines).strip("\n").encode("utf-8")).hexdigest()


def frozen_manifest(repo: str | Path, commit: str, spec_rel: str) -> dict[str, str]:
    """{path: check_digest} that <spec_rel>/checks.json holds at commit; {} when it has none."""
    raw = show(repo, commit, f"{spec_rel}/{FROZEN_FILE}")
    if raw is None:
        return {}
    data = json.loads(_text(raw))
    checks = data.get("checks") if isinstance(data, dict) else None
    if not (isinstance(checks, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in checks.items())):
        raise ValueError(f"{spec_rel}/{FROZEN_FILE} at {commit[:12]} is not {{\"checks\": {{path: sha256}}}}")
    return checks


def frozen_check_edits(repo: str | Path, commit: str, spec_rel: str) -> list[dict]:
    """Each check the manifest froze that differs at commit, from git objects: path, frozen_sha256, sha256 (None when
    the file is gone), floor (weaker), and the frozen and current text for a reviewer (frozen, text). The frozen version
    is the one in the commit that last wrote the manifest. [] when commit has no manifest."""
    manifest = frozen_manifest(repo, commit, spec_rel)
    if not manifest:
        return []
    since = _git(Path(repo), "log", "-1", "--format=%H", commit, "--", f"{spec_rel}/{FROZEN_FILE}").strip()
    edits = []
    for path, digest in sorted(manifest.items()):
        now = show(repo, commit, path)
        current = None if now is None else check_digest(now)
        if current != digest:
            old = show(repo, since, path) if since else None
            edits.append({"path": path, "frozen_sha256": digest, "sha256": current, "floor": weaker(old, now),
                          "frozen": _text(old), "text": _text(now)})
    return edits


def weaker(frozen: bytes | None, current: bytes | None) -> list[str]:
    """What makes current weaker than frozen on its face: the file gone, a function gone, fewer assertions in a function
    (assert statements, assert* calls, fail and raises calls, raise AssertionError), more skip or expected-failure
    markers. [] when none of that holds; whether every assertion kept its strength is then a reviewer's call."""
    if current is None:
        return ["the file is gone"]
    before, after = _assertions(frozen), _assertions(current)
    if before is None:
        return ["the frozen version cannot be read from git"]
    if after is None:
        return ["it does not parse"]
    found = [f"{name} is gone" for name in before if name not in after]
    found += _fewer(before, after, "when frozen")
    added = len(SKIP_MARK.findall(_text(current))) - len(SKIP_MARK.findall(_text(frozen)))
    return found + ([f"{added} skip or expected-failure marker(s) added"] if added > 0 else [])


def _fewer(before: dict[str, int], after: dict[str, int], then: str) -> list[str]:
    """Each function in both assertion counts (_assertions) that has fewer assertions after, with both counts."""
    return [f"{name} has {after[name]} assertion(s), {n} {then}" for name, n in before.items()
            if name in after and after[name] < n]


def _assertions(data: bytes | None) -> dict[str, int] | None:
    """{function or Class.method: assertions in it} of the module's functions and methods; None when it does not
    parse."""
    tree = _parse(data)
    if tree is None:
        return None
    found = {}
    for node in tree.body:
        if isinstance(node, _DEFS):
            found[node.name] = _count(node)
        elif isinstance(node, ast.ClassDef):
            found |= {f"{node.name}.{s.name}": _count(s) for s in node.body if isinstance(s, _DEFS)}
    return found


def _count(node: ast.AST) -> int:
    def called(n: ast.AST) -> str:
        n = n.func if isinstance(n, ast.Call) else n
        return n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", "")

    return sum(isinstance(n, ast.Assert)
               or (isinstance(n, ast.Call) and (called(n).startswith("assert") or called(n) in ("fail", "raises")))
               or (isinstance(n, ast.Raise) and n.exc is not None and called(n.exc) == "AssertionError")
               for n in ast.walk(node))
