import json
import subprocess
from pathlib import Path

import pytest

from ontofactory.lifecycle.integrity import (
    FROZEN_FILE, PATCH_FILE_MAX, changed_tests, check_digest, first_fail_to_pass, frozen_check_edits, frozen_paths,
    integrity_problems, patch, run_outcome,
)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()


def commit(repo: Path, message: str = "change") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_policy.py").write_text(
        "def test_low():\n    assert True\n\n\ndef test_high():\n    assert True\n", encoding="utf-8")
    (tmp_path / "pkg_test.py").write_text("def test_other():\n    assert True\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "checkout", "-q", "-b", "factory/LFS-1")
    return tmp_path


def test_clean_branch_with_added_tests_passes(repo):
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "tests" / "test_new.py").write_text("def test_new():\n    assert True\n", encoding="utf-8")
    assert integrity_problems(repo, "main") == []


def test_deleted_test_file_is_reported(repo):
    (repo / "pkg_test.py").unlink()
    assert integrity_problems(repo, "main") == ["test file deleted or moved: pkg_test.py"]


def test_removed_test_function_is_reported(repo):
    (repo / "tests" / "test_policy.py").write_text("def test_low():\n    assert True\n", encoding="utf-8")
    assert integrity_problems(repo, "main") == ["tests/test_policy.py: test functions removed: test_high"]


def test_added_skip_marker_is_reported(repo):
    (repo / "tests" / "test_policy.py").write_text(
        "import pytest\n\ndef test_low():\n    assert True\n\n\n@pytest.mark.skip(reason='flaky')\n"
        "def test_high():\n    assert True\n", encoding="utf-8")
    assert integrity_problems(repo, "main") == ["tests/test_policy.py: 1 skip or expected-failure marker(s) added"]


def test_committed_weakening_is_reported_too(repo):
    (repo / "pkg_test.py").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "drop a test")
    assert integrity_problems(repo, "main") == ["test file deleted or moved: pkg_test.py"]


def test_an_added_conftest_or_pytest_settings_file_is_reported_committed_or_not(repo):
    """#56: a new conftest.py or pytest.toml in any folder changes how pytest runs, committed or only on disk. A
    pyproject.toml with no pytest table holds no pytest setting."""
    (repo / "tests" / "sub").mkdir()
    (repo / "tests" / "sub" / "conftest.py").write_text("collect_ignore = ['test_x.py']\n", encoding="utf-8")
    commit(repo)
    (repo / ".pytest.toml").write_text('[pytest]\naddopts = ["-k", "not high"]\n', encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "app"\n', encoding="utf-8")
    assert integrity_problems(repo, "main") == [
        ".pytest.toml: pytest configuration changed", "tests/sub/conftest.py: pytest configuration changed"]


def test_under_a_held_out_path_only_a_commit_counts(repo):
    """No agent may change a held-out file, so an edit, a deletion or a new conftest.py there that is not committed is
    taken as a person's. The same changes in a commit of the branch are reported, and so is any change elsewhere, such
    as a folder in a test file's place (PR #112 review)."""
    def held(path):
        return path.startswith("heldout/")

    (repo / "heldout").mkdir()
    for name in ("test_edited.py", "test_gone.py"):
        (repo / "heldout" / name).write_text("def test_a():\n    assert 1\n    assert 2\n", encoding="utf-8")
    commit(repo)
    git(repo, "branch", "-f", "main")
    (repo / "heldout" / "test_edited.py").write_text("def test_a():\n    assert 1\n", encoding="utf-8")
    (repo / "heldout" / "test_gone.py").unlink()
    (repo / "heldout" / "conftest.py").write_text("import os\n", encoding="utf-8")
    weaker = ["heldout/test_edited.py: test_a has 1 assertion(s), 2 at the base",
              "test file deleted or moved: heldout/test_gone.py", "heldout/conftest.py: pytest configuration changed"]
    assert integrity_problems(repo, "main") == weaker
    assert integrity_problems(repo, "main", held) == []
    git(repo, "add", "-A")
    assert integrity_problems(repo, "main", held) == []
    commit(repo)
    assert integrity_problems(repo, "main", held) == weaker
    (repo / "pkg_test.py").unlink()
    (repo / "pkg_test.py").mkdir()
    assert integrity_problems(repo, "main", held) == [*weaker[:2], "test file deleted or moved: pkg_test.py", weaker[2]]


def test_a_settings_file_name_in_another_letter_case_is_reported(repo):
    """#56: on a Windows host pytest reads a PyTest.ini as its pytest.ini, so the check folds the case of the name."""
    (repo / "PyTest.ini").write_text('[pytest]\naddopts = -k "not test_high"\n', encoding="utf-8")
    commit(repo)
    assert integrity_problems(repo, "main") == ["PyTest.ini: pytest configuration changed"]


def test_a_renamed_test_class_with_fewer_asserts_is_reported(repo):
    """#56: a renamed class changes the key of each method. The base key that held assertions is reported as gone."""
    git(repo, "checkout", "-q", "main")
    (repo / "tests" / "test_policy.py").write_text(
        "class TestA:\n    def test_x(self):\n        assert 1\n        assert 2\n", encoding="utf-8")
    commit(repo)
    git(repo, "checkout", "-q", "-B", "factory/LFS-1")
    (repo / "tests" / "test_policy.py").write_text("class TestB:\n    def test_x(self):\n        assert 1\n",
                                                   encoding="utf-8")
    assert integrity_problems(repo, "main") == ["tests/test_policy.py: TestA.test_x is gone"]


# ---------------------------------------------------------------- a test that fails on the base (gates/MISSION.md, phase 2)
def test_changed_tests_are_the_test_functions_a_branch_adds_or_changes_read_from_git_objects(repo):
    """verify's candidates for a test that fails on the base and passes on the branch: each test function the branch
    adds or whose code it changes, by test id, in path order and then source order. They come from the two commits
    alone, so replay finds the same list; a test that only moved, a deleted test file and other files are left out."""
    base = git(repo, "rev-parse", "main")
    (repo / "tests" / "test_policy.py").write_text(
        "def test_high():\n    assert True\n\n\ndef test_low():\n    assert 1 + 1 == 2\n\n\n"
        "def test_new_tier():\n    assert True\n", encoding="utf-8")
    (repo / "tests" / "test_roles.py").write_text(
        "class TestRoles:\n    def test_manager(self):\n        assert True\n\n    def helper(self):\n        return 1\n",
        encoding="utf-8")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "pkg_test.py").unlink()
    head = commit(repo)
    (repo / "tests" / "test_roles.py").write_text("def test_uncommitted():\n    assert True\n", encoding="utf-8")
    assert changed_tests(repo, base, head) == [
        "tests/test_policy.py::test_low", "tests/test_policy.py::test_new_tier",
        "tests/test_roles.py::TestRoles::test_manager"]
    assert changed_tests(repo, base, base) == []


@pytest.mark.parametrize("output, code, outcome", [
    ("1 passed in 0.12s", 0, "passed"),
    ("1 failed in 0.12s", 1, "failed"),
    ("E   ModuleNotFoundError: No module named 'app'\n1 error in 0.05s", 2, "failed"),  # pytest collection error
    ("Ran 1 test in 0.512s\n\nOK", 0, "passed"),
    ("Ran 1 test in 0.512s\n\nFAILED (errors=1)", 1, "failed"),
    ("Traceback (most recent call last):\nImportError: cannot import name 'measure' from 'larkspur.discount'", 1,
     "failed"),  # bench prints no Ran line when the test module cannot import what it tests
    ("Cannot connect to the Docker daemon at unix:///var/run/docker.sock", 1, "not run"),
    ("1 skipped in 0.01s", 0, "not run"),
    ("no tests ran in 0.01s", 5, "not run"),
    ("1 passed in 0.12s", 1, "not run"),
    ("", 0, "passed"),  # a custom command that prints no summary passes on its exit code, as trusted tests do
])
def test_a_run_fails_only_when_its_test_ran_and_failed_or_could_not_import_what_it_tests(output, code, outcome):
    """A test counts as failing on the base only when it ran and failed, or its module could not import the code it
    tests (the mission gate's rule for bench modules, check 5). A run that never reached the test (the sandbox down, a
    skip, nothing collected) is not a failure, so it can never stand in for a test that shows the change."""
    assert run_outcome(output, code) == outcome


def test_the_first_test_that_fails_on_the_base_and_passes_on_the_branch_is_named():
    tried = [{"test": "a", "head": "failed", "base": None}, {"test": "b", "head": "passed", "base": "passed"},
             {"test": "c", "head": "passed", "base": "not run"}, {"test": "d", "head": "passed", "base": "failed"}]
    assert first_fail_to_pass(tried) == "d"
    assert first_fail_to_pass(tried[:3]) is None and first_fail_to_pass([]) is None


# ---------------------------------------------------------------- checks frozen with the spec (gates/MISSION.md, phase 2)
CONTRACTS = ('from ontofactory.pdd.spec import Spec\n\nspec = Spec(target="app.discount:needs_approval", item="LFS-1")\n'
             'spec.trusted("T1", guards="frappe.get_roles", assumes="roles of the session user",\n'
             '             test="larkspur\\\\setup\\\\test_lfs1.py::test_roles")\n'
             'spec.trusted("T2", guards="hooks.py doc_events", assumes="the hook runs",\n'
             '             test="larkspur/setup/test_lfs1.py::test_hook")\n')
BUILD_PLAN = ("# Build plan: LFS-1\n\n## Tasks\n1. Write `app/discount.py`.\n\n## Smoke scenarios\n"
              "- `tests\\smoke\\scenarios\\lfs_1.py`: `scenario_low` (planned). Given an order, then it submits.\n"
              "- `tests/smoke/scenarios/lfs_1.py`: `scenario_high` (planned).\n\n"
              "## Fast checks\n- `python -m pytest larkspur/tests/test_other.py`\n")


def test_the_frozen_checks_are_the_trusted_tests_and_smoke_scenarios_the_spec_names(tmp_path):
    spec = tmp_path / "specs" / "LFS-1"
    spec.mkdir(parents=True)
    (spec / "contracts.py").write_text(CONTRACTS, encoding="utf-8")
    (spec / "build-plan.md").write_text(BUILD_PLAN, encoding="utf-8")
    assert frozen_paths(spec) == ["larkspur/setup/test_lfs1.py", "tests/smoke/scenarios/lfs_1.py"]
    (spec / "contracts.py").write_text("# no trusted entry\n", encoding="utf-8")
    (spec / "build-plan.md").unlink()
    assert frozen_paths(spec) == [] and frozen_paths(tmp_path / "missing") == []


SMOKE = "def scenario_low(ctx):\n    order = ctx.order(5)\n    assert order.submitted\n    assert not order.approver\n"


def test_an_edit_to_a_frozen_check_is_read_from_git_objects_with_its_assertion_floor(repo):
    """integrity.py refuses edits to frozen checks: each file the manifest froze that differs at a commit, read from git
    objects as replay reads them, with what makes the change weaker on its face (a test gone, fewer assertions, a skip
    marker, the file deleted). Line endings and trailing spaces are no edit."""
    spec, smoke = repo / "specs" / "LFS-1", repo / "tests" / "smoke" / "lfs_1.py"
    spec.mkdir(parents=True)
    smoke.parent.mkdir(parents=True)
    smoke.write_text(SMOKE, encoding="utf-8")
    frozen = ("tests/test_policy.py", "tests/smoke/lfs_1.py")
    (spec / FROZEN_FILE).write_text(json.dumps({"checks": {p: check_digest((repo / p).read_bytes()) for p in frozen}}),
                                    encoding="utf-8")
    planned = commit(repo, "plan")
    assert frozen_check_edits(repo, planned, "specs/LFS-1") == []

    policy = repo / "tests" / "test_policy.py"
    policy.write_bytes(policy.read_bytes().replace(b"\n", b"\r\n"))
    smoke.write_text(SMOKE.replace("ctx.order(5)", "ctx.order(pct=5)"), encoding="utf-8")  # setup fixed
    setup = commit(repo)
    (edit,) = frozen_check_edits(repo, setup, "specs/LFS-1")
    assert edit["path"] == "tests/smoke/lfs_1.py" and edit["floor"] == []
    assert edit["frozen_sha256"] == check_digest(SMOKE.encode()) != edit["sha256"]
    assert (edit["frozen"], edit["text"]) == (SMOKE, SMOKE.replace("ctx.order(5)", "ctx.order(pct=5)"))

    smoke.write_text(SMOKE.replace("    assert not order.approver\n", ""), encoding="utf-8")
    policy.write_text("import pytest\n\n\n@pytest.mark.skip(reason='slow')\ndef test_low():\n    assert True\n",
                      encoding="utf-8")
    weaker = commit(repo)
    assert {e["path"]: e["floor"] for e in frozen_check_edits(repo, weaker, "specs/LFS-1")} == {
        "tests/smoke/lfs_1.py": ["scenario_low has 1 assertion(s), 2 when frozen"],
        "tests/test_policy.py": ["test_high is gone", "1 skip or expected-failure marker(s) added"]}

    smoke.unlink()
    gone = commit(repo)
    assert {e["path"]: (e["sha256"], e["floor"]) for e in frozen_check_edits(repo, gone, "specs/LFS-1")}[
        "tests/smoke/lfs_1.py"] == (None, ["the file is gone"])
    assert frozen_check_edits(repo, gone, "specs/LFS-2") == []  # no manifest: nothing was frozen


# ---------------------------------------------------------------- patch: the change as text for the diff reviewer (#59)
ESCAPED = "(escaped: each byte that is not valid UTF-8 is written as \\xNN, and each backslash as two)"
NOT_SHOWN = ("(not shown: a binary file, a file over 1000000 bytes, no file in git, or a name that holds U+FFFD or "
             "is not valid UTF-8)")


def test_patch_is_a_status_line_and_a_unified_diff_per_changed_file_in_path_order(repo):
    """The text the diff reviewer gets and replay rebuilds, so its form is fixed here: for each file that differs, its
    status letter and path, then the unified diff of its text. A new empty file has its status line alone. Two equal
    commits give no text."""
    base = git(repo, "rev-parse", "main")
    (repo / "app.py").write_text("x = 2\ny = 3\n", encoding="utf-8")
    (repo / "pkg_test.py").unlink()
    (repo / "lib").mkdir()
    (repo / "lib" / "__init__.py").write_bytes(b"")
    (repo / "lib" / "new.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    head = commit(repo)
    assert patch(repo, base, head) == (
        "M app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1,2 @@\n"
        "-x = 1\n"
        "+x = 2\n"
        "+y = 3\n"
        "A lib/__init__.py\n"
        "A lib/new.py\n"
        "--- a/lib/new.py\n"
        "+++ b/lib/new.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def f():\n"
        "+    return 1\n"
        "D pkg_test.py\n"
        "--- a/pkg_test.py\n"
        "+++ b/pkg_test.py\n"
        "@@ -1,2 +0,0 @@\n"
        "-def test_other():\n"
        "-    assert True\n")
    assert patch(repo, base, base) == "" == patch(repo, head, head)
    (repo / "order.txt").write_bytes(b"pkg_test.py\nlib/*\n")  # LF ends: git reads no pattern from a CRLF line
    git(repo, "config", "diff.orderFile", "order.txt")
    assert git(repo, "diff", "--name-only", base, head).splitlines()[0] == "pkg_test.py"  # git lists it first now
    assert patch(repo, base, head).startswith("M app.py\n")  # path order, whatever the clone's config says


def test_patch_names_a_binary_or_huge_file_without_its_content_and_reads_text_as_the_checks_do(repo):
    """A file with a NUL byte or over PATCH_FILE_MAX bytes on a side is named, with a line that says it is not shown.
    Text is read as the frozen checks read it, so a change between CRLF and LF, of a byte order mark or of the last
    line's end alone is a status line with no diff: the file differs, and no line of it does. A CR alone ends no
    line. A byte that is not valid UTF-8 is written as its escape, so a change of it shows. When a version of a file
    has such a byte, each backslash of the file is written twice, so the byte and the text of its escape read as
    two, and a line after the status line says so, with diff lines or without; a backslash of any other file is
    written once."""
    git(repo, "config", "core.autocrlf", "false")
    (repo / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    (repo / "bom.txt").write_bytes(b"one\n")
    (repo / "nonl.txt").write_bytes(b"a\nb")
    (repo / "logo.bin").write_bytes(b"\x00\x01\x02")
    (repo / "pages.txt").write_bytes(b"page one\x0cpage two\n")
    (repo / "cr.txt").write_bytes(b"one\rtwo\r")
    (repo / "latin.txt").write_bytes(b"caf\xe9 au lait\n")
    (repo / "esc.txt").write_bytes(b"caf\xe9 C:\\dir\n")
    (repo / "eol.txt").write_bytes(b"caf\xe9\r\n")
    (repo / "win.txt").write_bytes(b"C:\\dir\n")
    base = commit(repo, "more base files")
    (repo / "crlf.txt").write_bytes(b"one\ntwo\n")
    (repo / "bom.txt").write_bytes(b"\xef\xbb\xbfone\n")
    (repo / "nonl.txt").write_bytes(b"a\nb\n")
    (repo / "logo.bin").write_bytes(b"\x00\x01\x03")
    (repo / "big.txt").write_bytes(b"x\n" * (PATCH_FILE_MAX // 2 + 1))
    (repo / "fits.txt").write_bytes(b"x\n" * 3)
    (repo / "pages.txt").write_bytes(b"page one\x0cpage 2\n")  # a form feed ends no line: LF alone does
    (repo / "cr.txt").write_bytes(b"one\ntwo\n")
    (repo / "latin.txt").write_bytes(b"caf\xe8 au lait\n")
    (repo / "esc.txt").write_bytes(b"caf\\xe9 C:\\dir\n")  # the four characters that the byte's escape is
    (repo / "eol.txt").write_bytes(b"caf\xe9\n")  # the line end alone changes: no diff line, and still the mark
    (repo / "win.txt").write_bytes("C:\\dir \ufffd\n".encode())  # a real U+FFFD is valid UTF-8
    head = commit(repo)
    assert patch(repo, base, head) == (
        "A big.txt\n"
        f"{NOT_SHOWN}\n"
        "M bom.txt\n"
        "M cr.txt\n"
        "--- a/cr.txt\n"
        "+++ b/cr.txt\n"
        "@@ -1 +1,2 @@\n"
        "-one\rtwo\r\n"
        "+one\n"
        "+two\n"
        "M crlf.txt\n"
        "M eol.txt\n"
        f"{ESCAPED}\n"
        "M esc.txt\n"
        f"{ESCAPED}\n"
        "--- a/esc.txt\n"
        "+++ b/esc.txt\n"
        "@@ -1 +1 @@\n"
        "-caf\\xe9 C:\\\\dir\n"
        "+caf\\\\xe9 C:\\\\dir\n"
        "A fits.txt\n"
        "--- a/fits.txt\n"
        "+++ b/fits.txt\n"
        "@@ -0,0 +1,3 @@\n"
        "+x\n"
        "+x\n"
        "+x\n"
        "M latin.txt\n"
        f"{ESCAPED}\n"
        "--- a/latin.txt\n"
        "+++ b/latin.txt\n"
        "@@ -1 +1 @@\n"
        "-caf\\xe9 au lait\n"
        "+caf\\xe8 au lait\n"
        "M logo.bin\n"
        f"{NOT_SHOWN}\n"
        "M nonl.txt\n"
        "M pages.txt\n"
        "--- a/pages.txt\n"
        "+++ b/pages.txt\n"
        "@@ -1 +1 @@\n"
        "-page one\x0cpage two\n"
        "+page one\x0cpage 2\n"
        "M win.txt\n"
        "--- a/win.txt\n"
        "+++ b/win.txt\n"
        "@@ -1 +1 @@\n"
        "-C:\\dir\n"
        "+C:\\dir \ufffd\n")
    assert (f"M esc.txt\n{ESCAPED}\n--- a/esc.txt\n+++ b/esc.txt\n@@ -1 +1 @@\n-caf\\\\xe9 C:\\\\dir\n"
            "+caf\\xe9 C:\\\\dir\n") in patch(repo, head, base)  # the byte on the new side


def test_patch_leaves_out_the_skipped_paths_as_git_spells_them(repo):
    """An entry of skip is a file. It is compared with the path as git names it, case included, so one skip gives one
    text on every host; the runner finds the files to leave out as its path guard does and passes their names. A
    folder's name leaves out no file."""
    base = git(repo, "rev-parse", "main")
    for rel in ("specs/LFS-1/intent.md", "specs/LFS-10/intent.md", "heldout/test_h.py", "heldout.py", "docs/note.md"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("text\n", encoding="utf-8")
    head = commit(repo)

    def shown(*skip):
        return [line[2:] for line in patch(repo, base, head, skip).splitlines() if line.startswith("A ")]

    assert shown() == ["docs/note.md", "heldout.py", "heldout/test_h.py", "specs/LFS-1/intent.md",
                       "specs/LFS-10/intent.md"]
    assert shown("specs/LFS-1/intent.md", "heldout/test_h.py") == ["docs/note.md", "heldout.py",
                                                                   "specs/LFS-10/intent.md"]
    assert shown("Specs/LFS-1/intent.md", "HELDOUT/test_h.py") == shown()  # another spelling is another path
    assert shown("specs/LFS-1", "specs/", "heldout/", "heldout", "docs") == shown()  # and a folder is no file
    assert patch(repo, base, head, shown()) == ""


def test_patch_writes_a_path_that_could_pass_for_a_line_as_a_json_string(repo):
    """A file name with a double quote, a backslash or a character outside printable ASCII is written as a JSON string
    in its status line and in the diff's two header lines, so a name with a line break cannot start a line that reads
    as another file's status. The escapes are ASCII: str.isprintable() alone changes with the Unicode tables of the
    Python version, and U+1FAE8 is printable from Python 3.12 on only. git mktree writes the names into a tree:
    Windows can hold no such file, and its git no such index entry."""
    base = git(repo, "rev-parse", "main")
    blob = git(repo, "rev-parse", "main:app.py")
    entries = subprocess.run(["git", "ls-tree", "-z", "main"], cwd=repo, check=True, capture_output=True).stdout
    for name in ('say "hi".py', "tab\there.py", "two\nM app.py", "caf\u00e9.py", "face\U0001fae8.py"):
        entries += f"100644 blob {blob}\t{name}\0".encode()
    tree = subprocess.run(["git", "mktree", "-z"], cwd=repo, check=True, capture_output=True, input=entries).stdout
    head = git(repo, "commit-tree", tree.decode().strip(), "-p", base, "-m", "odd names")
    assert patch(repo, base, head) == "".join(
        f"A {shown}\n--- a/{shown}\n+++ b/{shown}\n@@ -0,0 +1 @@\n+x = 1\n"
        for shown in ('"caf\\u00e9.py"', '"face\\ud83e\\udee8.py"', '"say \\"hi\\".py"', '"tab\\there.py"',
                      '"two\\nM app.py"'))


def test_patch_does_not_show_a_file_whose_name_is_not_valid_utf8(repo):
    """git names a file in bytes, and show finds one by its decoded name. Two names that are not valid UTF-8 decode to
    one name, here the name of a third file, so each of the three is named and none is shown: the text of one file
    never stands under the name of another. Where one such name goes and another comes, the two lines of the one
    decoded name stand in status order: git's own order follows the clone's diff.orderFile."""
    base = git(repo, "rev-parse", "main")
    blob = git(repo, "rev-parse", "main:app.py").encode()
    entries = subprocess.run(["git", "ls-tree", "-z", "main"], cwd=repo, check=True, capture_output=True).stdout

    def commit_with(*names):
        files = b"".join(b"100644 blob " + blob + b"\t" + name + b"\0" for name in names)
        tree = subprocess.run(["git", "mktree", "-z"], cwd=repo, check=True, capture_output=True,
                              input=entries + files).stdout
        return git(repo, "commit-tree", tree.decode().strip(), "-p", base, "-m", "names that are no UTF-8")

    head = commit_with(b"a\xfe.py", b"a\xff.py", "a\ufffd.py".encode())
    assert patch(repo, base, head) == f'A "a\\ufffd.py"\n{NOT_SHOWN}\n' * 3
    gone, come = commit_with(b"a\xfe.py"), commit_with(b"a\xff.py")
    for old, new in ((gone, come), (come, gone)):  # in one of the two, git lists the deleted name first
        assert patch(repo, old, new) == "".join(f'{status} "a\\ufffd.py"\n{NOT_SHOWN}\n' for status in "AD")


def test_patch_lists_a_submodule_whatever_the_clone_says(repo):
    """A submodule's commit is a path that git holds as no file, so it is named and not shown. `git diff` leaves the
    entry out when the clone's diff.ignoreSubmodules or a .gitmodules file in its folder says so, and the reviewer and
    replay would then read two texts for one change."""
    base = git(repo, "rev-parse", "main")
    entries = subprocess.run(["git", "ls-tree", "-z", "main"], cwd=repo, check=True, capture_output=True).stdout
    tree = subprocess.run(["git", "mktree", "-z"], cwd=repo, check=True, capture_output=True,
                          input=entries + f"160000 commit {base}\tvendor\0".encode()).stdout
    head = git(repo, "commit-tree", tree.decode().strip(), "-p", base, "-m", "a submodule")
    assert patch(repo, base, head) == f"A vendor\n{NOT_SHOWN}\n"
    git(repo, "config", "diff.ignoreSubmodules", "all")
    (repo / ".gitmodules").write_text('[submodule "vendor"]\n\tpath = vendor\n\turl = ./vendor\n\tignore = all\n',
                                      encoding="utf-8")
    assert patch(repo, base, head) == f"A vendor\n{NOT_SHOWN}\n"
