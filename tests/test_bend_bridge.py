"""Discover the reference contract as data. Only the isolated runtime imports it."""
import ast
from pathlib import Path

from ontofactory.pdd.bend_manifest import load_manifest


def test_all_discount_python_and_test_goals_are_in_the_manifest():
    root = Path(__file__).resolve().parents[1] / "examples/bend_discount"
    manifest = load_manifest(root, "specs", "SALE")
    sources = {p.relative_to(root).as_posix() for p in root.rglob("*.py")}
    assert {p for p in manifest.candidate_files if p.endswith(".py")} == sources
    goals = {
        f"{source}::{node.name}"
        for source in sources if source.startswith("tests/")
        for node in ast.parse((root / source).read_bytes()).body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }
    assert goals == {goal for _, group in manifest.boundary_tests for goal in group}
