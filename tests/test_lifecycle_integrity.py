import json
import subprocess
from pathlib import Path

import pytest

from ontofactory.lifecycle.integrity import (
    FROZEN_FILE, changed_tests, check_digest, first_fail_to_pass, frozen_check_edits, frozen_paths, integrity_problems,
    run_outcome,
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
