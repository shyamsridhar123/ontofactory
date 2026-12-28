"""The agent's own test run against verify's test command (#58), over the runner test sandbox: the implement,
implement_test and fix prompts name the command verify runs, `ontofactory metrics` counts each fix that said fixed
while the next verify run failed, ruff is in the agents' rules only when a final check runs it, and the two pytest
fallbacks pass the same flags."""

import json
import re
import subprocess
import sys

import pytest

from ontofactory.cli import main as cli_main
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.runner import CODE_TOOLS, PROMPTS_DIR

from test_lifecycle_runner import F2P, f, factory_checkout, sandbox  # noqa: F401  (fixtures)

AGENT_PROMPTS = ("implement", "implement_test", "fix")
TEST_LANE = {"lane": "test", "work_type": "chore", "load_graph": False, "abstained": False}
RUFF = re.compile(r"(?:^|[\s/\\])ruff(?:\.exe)?(?:\s|$)")  # the program, not a path such as this test's tmp_path


@pytest.mark.parametrize("lane, names", [("proof", ("implement", "fix")), ("test", ("implement_test", "fix"))])
def test_implement_and_fix_prompts_name_the_test_command_verify_runs(f, monkeypatch, lane, names):
    """Each agent call also renders the real template with the values that call got. The sandbox's implement leaves
    the suite red, so one fix runs in each lane."""
    rendered = {}
    fill = runner_mod.render_template

    def real_template_too(name, values, required=("ontology_brief",), prompts_dir=PROMPTS_DIR):
        rendered.setdefault(name, fill(name, values, required, PROMPTS_DIR)[0])
        return fill(name, values, required, prompts_dir)

    monkeypatch.setattr(runner_mod, "render_template", real_template_too)
    if lane == "test":
        f.route = TEST_LANE
        f.runner().run("LFS-1", issue=1)
    else:
        f.through_decide()
    assert [c.name for c in f.engine.calls if c.name in AGENT_PROMPTS] == list(names)
    command = f.config.tests.command
    for name in names:
        assert command in rendered[name], f"the rendered {name} prompt does not name `{command}`"


def test_metrics_count_a_fix_that_said_fixed_when_the_next_verify_failed(f, capsys):
    """Two fix attempts end `RESULT: fixed`. The first leaves the suite red, so the count is 1. The second turns it
    green, so it is not counted."""
    f.route = TEST_LANE
    f.engine.replies["fix"] = "changed app/discount.py and ran the failing test: passed\nRESULT: fixed"
    fixes = []

    def first_fix_misses(root, spec):
        fixes.append(root)
        if len(fixes) == 1:
            (root / "app" / "discount.py").write_text("def needs_approval(bp):\n    return bp >= 1000  # missed\n")

    f.engine.actions["fix"] = first_fix_misses
    item = f.runner().run("LFS-1", issue=1)
    assert [c.name for c in f.engine.calls] == ["plan_test", "implement_test", "fix", "fix", "review_diff"]
    assert item.stage("verify").status == "passed" and item.metrics["fix_attempts"] == 2
    capsys.readouterr()
    assert cli_main(["metrics", "--repo", str(f.repo)]) == 0
    (row,) = json.loads(capsys.readouterr().out)["items"]
    assert row["metrics"].get("fixed_then_failed") == 1


def test_ruff_is_in_the_agents_rules_only_when_a_final_check_runs_it(f, monkeypatch):
    """The rules are the code agents' Bash patterns and their three prompts. The final checks are every command the
    runner starts through a whole test-lane run, verify and ci included."""
    launched, start = [], subprocess.run

    def record(argv, *args, **kw):
        launched.append(" ".join(map(str, argv)) if isinstance(argv, (list, tuple)) else str(argv))
        return start(argv, *args, **kw)

    monkeypatch.setattr(runner_mod.subprocess, "run", record)
    f.route = TEST_LANE
    item = f.runner().run("LFS-1", issue=1)
    assert item.stage("verify").status == "passed"
    checks = any(RUFF.search(command) for command in launched)
    rules = any("ruff" in tool for tool in CODE_TOOLS) or any(
        "ruff" in (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8") for name in AGENT_PROMPTS)
    assert rules == checks, f"ruff in the agents' rules: {rules}; ruff in a final check: {checks}"


def test_suite_and_single_test_fallbacks_pass_pytest_the_same_flags(f, monkeypatch):
    """With [tests] command and trusted_command empty, verify falls back to this interpreter's pytest twice: once for
    the repository tests, once for each test alone."""
    f.config.tests.command = f.config.tests.trusted_command = ""
    runner = f.runner()
    launched = []

    def fake_run(argv, **kw):
        launched.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "1 passed in 0.01s", "")

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    runner._repo_tests()
    runner._one_test(F2P)
    suite, single = launched
    assert suite[:3] == single[:3] == [sys.executable, "-m", "pytest"] and single[-1] == F2P
    assert suite[3:] == single[3:-1], f"suite run flags {suite[3:]}, single-test run flags {single[3:-1]}"
