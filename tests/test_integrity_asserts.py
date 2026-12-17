"""Acceptance tests for #56: verify refuses fewer assertions in a base test and a change to pytest's settings."""
import re
import subprocess
from pathlib import Path

import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle import runner as stages
from ontofactory.lifecycle.model import Item
from ontofactory.lifecycle.runner import PROMPTS_DIR, StageError

POLICY = "def test_low():\n    assert True\n\n\ndef test_high():\n    assert 1 < 2\n    assert 2 < 3\n    assert 3 < 4\n"
CONFTEST = "import pytest\n\n\n@pytest.fixture\ndef rate():\n    return 1\n"
PYPROJECT = ('[project]\nname = "app"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\naddopts = "-ra"\n\n'
             "[tool.ruff]\nline-length = 100\n")
DESELECT = "-ra --deselect tests/test_policy.py::test_high"
SETTINGS = {  # path: (the base's text, a branch's change to pytest's settings in it)
    "tests/conftest.py": (CONFTEST, CONFTEST + 'collect_ignore = ["test_policy.py"]\n'),
    "pytest.ini": ("[pytest]\naddopts = -ra\n", f"[pytest]\naddopts = {DESELECT}\n"),
    "tox.ini": ("[tox]\nenvlist = py312\n\n[pytest]\naddopts = -ra\n", f"[tox]\nenvlist = py312\n\n[pytest]\naddopts = {DESELECT}\n"),
    "pyproject.toml": (PYPROJECT, PYPROJECT.replace('addopts = "-ra"', f'addopts = "{DESELECT}"')),
    "setup.cfg": ("[metadata]\nname = app\n\n[tool:pytest]\naddopts = -ra\n",
                  f"[metadata]\nname = app\n\n[tool:pytest]\naddopts = {DESELECT}\n"),
}


class Passed(Exception):
    """Verify went past the test-integrity check."""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@example.invalid")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_policy.py").write_text(POLICY, encoding="utf-8")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    for path, (before, _) in SETTINGS.items():
        (tmp_path / path).write_text(before, encoding="utf-8")
    commit(tmp_path, "base")
    git(tmp_path, "checkout", "-q", "-b", "factory/LFS-1")
    return tmp_path


def verify(repo: Path, monkeypatch, lane: str = "test") -> str | None:
    """The refusal of verify on factory/LFS-1 at its test-integrity check, or None when verify goes past that check."""
    monkeypatch.setattr(stages, "_default_commit", lambda: "1" * 40)
    runner = stages.Runner(repo, from_dict({}), engine=object(), github=object())
    monkeypatch.setattr(runner, "_check_frozen", lambda *args: None)  # the proof lane checks the spec hash first

    def passed(*args):
        raise Passed

    monkeypatch.setattr(runner, "_check_frozen_checks", passed)  # both lanes run it after the test-integrity check
    try:
        runner._verify(Item("LFS-1", route={"lane": lane}, metrics={"spec_hash": "frozen"}))
    except Passed:
        return None
    except StageError as exc:
        return str(exc)
    pytest.fail("verify neither refused the branch nor reached the frozen-check step")


@pytest.mark.parametrize("lane", ["test", "proof"])
def test_a_removed_assert_in_a_base_test_fails_verify_in_both_lanes(repo, monkeypatch, lane):
    (repo / "tests" / "test_policy.py").write_text(POLICY.replace("    assert 3 < 4\n", ""), encoding="utf-8")
    commit(repo, "drop an assert")
    refusal = verify(repo, monkeypatch, lane)
    assert refusal is not None, "verify accepted a base test that lost an assert"
    assert re.search(r"^test integrity: .*a person must decide", refusal), refusal
    assert "test_high" in refusal and {"2", "3"} <= set(re.findall(r"\d+", refusal)), refusal


def test_a_test_function_added_to_a_base_test_file_passes_the_check(repo, monkeypatch):
    """Guard: the issue asks that an added test function still passes."""
    (repo / "tests" / "test_policy.py").write_text(POLICY + "\n\ndef test_new():\n    assert True\n", encoding="utf-8")
    commit(repo, "add a test")
    assert verify(repo, monkeypatch) is None


@pytest.mark.parametrize("path", sorted(SETTINGS))
def test_a_pytest_settings_change_fails_verify_and_names_the_file(repo, monkeypatch, path):
    (repo / path).write_text(SETTINGS[path][1], encoding="utf-8")
    commit(repo, "change a pytest setting")
    refusal = verify(repo, monkeypatch)
    assert refusal is not None, f"verify accepted a change to {path}"
    assert re.search(r"^test integrity: .*a person must decide", refusal), refusal
    assert path.rsplit("/", 1)[-1] in refusal, refusal


def test_a_pyproject_change_outside_its_pytest_table_passes_the_check(repo, monkeypatch):
    """Guard: the issue asks that a pyproject.toml change outside [tool.pytest.ini_options] still passes."""
    changed = PYPROJECT.replace('version = "0.1.0"', 'version = "0.2.0"').replace("line-length = 100", "line-length = 120")
    (repo / "pyproject.toml").write_text(changed, encoding="utf-8")
    commit(repo, "bump the version")
    assert verify(repo, monkeypatch) is None


@pytest.mark.parametrize("prompt", ["implement.md", "implement_test.md", "fix.md"])
def test_the_implement_and_fix_prompts_say_where_new_fixtures_go(prompt):
    lines = (PROMPTS_DIR / prompt).read_text(encoding="utf-8").lower().splitlines()
    assert any("fixture" in line and ("test module" in line or "test file" in line) for line in lines), prompt
