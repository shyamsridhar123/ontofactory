"""Test-integrity guard: refuse a branch that weakens the test suite to get green.

Evidence: a 2026 migration benchmark (FreshBrew) found agents passing builds by deleting tests or
modules. Verification is only as good as the tests it runs, so before verify accepts a branch it
compares the branch with its merge base on the default branch and reports:
- test files deleted or renamed away,
- test functions (def test_...) that existed at the base and are gone,
- an increase in skip or expected-failure markers in any test file.
A legitimately obsolete test is a decision for a person (a decision card), not for the agent.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

TEST_FILE = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.py)$")
TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(", re.M)
SKIP_MARK = re.compile(
    r"@pytest\.mark\.(?:skip|skipif|xfail)\b|@unittest\.(?:skip|skipIf|skipUnless|expectedFailure)\b"
    r"|\bpytest\.(?:skip|xfail)\(|\bself\.skipTest\("
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def integrity_problems(repo: str | Path, base_ref: str) -> list[str]:
    """Problems that show the branch at HEAD (plus its working tree) weakened tests relative to base_ref."""
    repo = Path(repo)
    base = _git(repo, "merge-base", "HEAD", base_ref).strip()
    problems: list[str] = []
    base_files = [p for p in _git(repo, "ls-tree", "-r", "--name-only", base).splitlines() if TEST_FILE.search(p)]
    for path in base_files:
        now = repo / path
        if not now.exists():
            problems.append(f"test file deleted or moved: {path}")
            continue
        before = _git(repo, "show", f"{base}:{path}")
        after = now.read_text(encoding="utf-8", errors="replace")
        gone = sorted(set(TEST_DEF.findall(before)) - set(TEST_DEF.findall(after)))
        if gone:
            problems.append(f"{path}: test functions removed: {', '.join(gone)}")
        added_skips = len(SKIP_MARK.findall(after)) - len(SKIP_MARK.findall(before))
        if added_skips > 0:
            problems.append(f"{path}: {added_skips} skip or expected-failure marker(s) added")
    return problems
