import subprocess
from pathlib import Path

import pytest

from ontofactory.lifecycle.integrity import integrity_problems


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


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
