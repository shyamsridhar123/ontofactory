import json
import re
import string
import subprocess

import pytest

from ontofactory.engine import claude
from ontofactory.engine.claude import ClaudeEngine, EngineResult, render_prompt


class FakeRun:
    """Stands in for subprocess.run: records each call, then returns or raises the given outcome."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=["claude"], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def fake_run(monkeypatch):
    def install(outcome):
        fake = FakeRun(outcome)
        monkeypatch.setattr(claude.subprocess, "run", fake)
        return fake

    return install


def test_argv_carries_flags_and_the_prompt_goes_on_stdin(fake_run):
    fake = fake_run(done('{"result": "ok"}'))
    ClaudeEngine().run("Plan LFS-1 {item_id}", cwd="larkspur-erp", allowed_tools=["Read", "Edit", "Bash(git diff:*)"])
    argv, kwargs = fake.calls[0]
    assert argv == [
        "claude", "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
        "--max-turns", "60", "--restricted", "--strict-mcp-config", "--tools", "Read,Edit,Bash",
        "--allowedTools", "Read,Edit,Bash(git diff:*)",
    ]
    assert kwargs["input"] == "Plan LFS-1 {item_id}"
    assert kwargs["cwd"] == "larkspur-erp"
    assert kwargs["timeout"] == 3600
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["capture_output"] is True
    assert not kwargs.get("shell")


def test_the_agent_never_inherits_the_factory_credentials(fake_run, monkeypatch):
    for name in ("ONTOFACTORY_DECISION_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", "AZURE_CLIENT_SECRET"):
        monkeypatch.setenv(name, "secret-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "the agent's own key")
    fake = fake_run(done("{}"))
    ClaudeEngine().run("p", ".", ["Read"])
    env = fake.calls[0][1]["env"]
    assert "secret-value" not in env.values()
    assert env["ANTHROPIC_API_KEY"] == "the agent's own key" and "PATH" in {k.upper() for k in env}


def test_model_add_dirs_and_per_call_limits(fake_run):
    fake = fake_run(done("{}"))
    engine = ClaudeEngine(command="C:/tools/claude.exe", model="opus", max_turns=10, timeout_s=50)
    engine.run("p", cwd=".", allowed_tools=["Read"], add_dirs=["../upstream", "/tmp/cache"], max_turns=3, timeout=7)
    argv, kwargs = fake.calls[0]
    assert argv[0] == "C:/tools/claude.exe"
    assert argv[argv.index("--max-turns") + 1] == "3"
    assert argv[argv.index("--model") + 1] == "opus"
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"] == ["../upstream", "/tmp/cache"]
    assert kwargs["timeout"] == 7


def test_constructor_limits_apply_when_run_gives_none(fake_run):
    fake = fake_run(done("{}"))
    ClaudeEngine(max_turns=12, timeout_s=90).run("p", ".", ["Read"])
    argv, kwargs = fake.calls[0]
    assert argv[argv.index("--max-turns") + 1] == "12"
    assert "--model" not in argv and "--add-dir" not in argv
    assert kwargs["timeout"] == 90


def test_parses_result_usage_cost_and_session(fake_run):
    payload = {
        "type": "result", "subtype": "success", "is_error": False, "result": "wrote specs/LFS-1/intent.md",
        "usage": {"input_tokens": 1200, "output_tokens": 340}, "total_cost_usd": 0.0421, "session_id": "s-1",
    }
    fake_run(done(json.dumps(payload)))
    result = ClaudeEngine().run("p", ".", ["Read"])
    assert result.ok and result.error is None
    assert result.text == "wrote specs/LFS-1/intent.md"
    assert result.usage == {"input_tokens": 1200, "output_tokens": 340}
    assert result.cost_usd == pytest.approx(0.0421)
    assert result.session_id == "s-1"
    assert result.duration_s >= 0


def test_missing_fields_are_tolerated(fake_run):
    fake_run(done('{"type": "result"}'))
    result = ClaudeEngine().run("p", ".", [])
    assert result == EngineResult("", {}, None, result.duration_s, None, True, None)


def test_agent_error_is_not_ok_and_keeps_cost_and_session(fake_run):
    payload = {
        "type": "result", "subtype": "error_max_turns", "is_error": True,
        "errors": ["Reached maximum number of turns (60)"], "total_cost_usd": 1.5, "session_id": "s-2",
        "usage": {"output_tokens": 9},
    }
    fake_run(done(json.dumps(payload), returncode=1))
    result = ClaudeEngine().run("p", ".", ["Read"])
    assert not result.ok
    assert "error_max_turns" in result.error and "Reached maximum number of turns (60)" in result.error
    assert result.cost_usd == 1.5 and result.session_id == "s-2" and result.usage == {"output_tokens": 9}


def test_is_error_with_exit_zero_is_not_ok_and_reports_the_result_text(fake_run):
    fake_run(done(json.dumps({"subtype": "success", "is_error": True, "result": "API Error: 401 invalid key"})))
    result = ClaudeEngine().run("p", ".", ["Read"])
    assert not result.ok
    assert "API Error: 401 invalid key" in result.error


def test_nonzero_exit_with_json_is_not_ok(fake_run):
    fake_run(done('{"result": "partial work"}', returncode=2, stderr="killed by signal"))
    result = ClaudeEngine().run("p", ".", ["Read"])
    assert not result.ok
    assert result.text == "partial work"
    assert "exit 2" in result.error and "killed by signal" in result.error


@pytest.mark.parametrize("stdout", ["Error: Input must be provided", "[1, 2]", ""])
def test_output_that_is_not_a_json_object_is_an_error(fake_run, stdout):
    fake_run(done(stdout, returncode=1, stderr="boom"))
    result = ClaudeEngine().run("p", ".", ["Read"])
    assert not result.ok
    assert "unparseable output" in result.error and "boom" in result.error
    assert result.cost_usd is None and result.text == ""


def test_missing_command_is_reported_not_raised(fake_run):
    fake_run(FileNotFoundError(2, "The system cannot find the file specified", "claude"))
    result = ClaudeEngine().run("p", ".", ["Read"])
    assert not result.ok
    assert "could not start 'claude'" in result.error


def test_timeout_is_reported_not_raised(fake_run):
    fake_run(subprocess.TimeoutExpired(["claude"], 5))
    result = ClaudeEngine(timeout_s=5).run("p", ".", ["Read"])
    assert not result.ok
    assert result.error == "timed out after 5s"


def test_render_prompt_fills_known_keys_and_keeps_unknown_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(claude, "PROMPTS", tmp_path)
    (tmp_path / "t.md").write_text("Item {item_id}: {issue_title}\nLeft alone: {not_given}\n", encoding="utf-8")
    out = render_prompt("t", item_id="LFS-1", issue_title="Body has {braces} and {item_id}", unused="x")
    assert out == "Item LFS-1: Body has {braces} and {item_id}\nLeft alone: {not_given}\n"


TEMPLATE_FIELDS = {
    "plan": {"item_id", "issue_title", "issue_body", "ontology_brief", "impact", "repo_conventions"},
    "plan_test": {"item_id", "issue_title", "issue_body", "ontology_brief", "impact", "repo_conventions"},
    "review_intent": {"item_id", "issue_title", "issue_body", "ontology_brief"},
    "review_overpromise": {"item_id", "issue_title", "ontology_brief", "impact"},
    "implement": {"item_id", "issue_title", "ontology_brief", "impact", "repo_conventions"},
    "implement_test": {"item_id", "issue_title", "ontology_brief", "impact", "repo_conventions"},
    "fix": {"item_id", "counterexamples", "surviving_mutants", "failing_tests", "fail_to_pass", "check_findings",
            "repo_conventions", "impact"},
    "plan_checks": {"item_id", "issue_title", "checks", "ontology_brief", "impact", "repo_conventions"},
    "review_check": {"item_id", "path", "frozen", "changed"},
}


@pytest.mark.parametrize("name", sorted(TEMPLATE_FIELDS))
def test_template_placeholders_are_exactly_the_documented_fields(name):
    text = (claude.PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    fields = {field for _, field, _, _ in string.Formatter().parse(text) if field is not None}
    assert fields == TEMPLATE_FIELDS[name]


def test_the_checks_implement_must_pass_come_from_a_separate_agent_and_stay_frozen():
    """gates/MISSION.md, phase 2: plan_checks.md writes the trusted-boundary tests and smoke scenarios before decide;
    implement.md no longer asks the implement agent to write the checks its own code must pass."""
    implement = (claude.PROMPTS / "implement.md").read_text(encoding="utf-8")
    assert "write the trusted-boundary tests and smoke scenarios" not in implement
    assert "specs/{item_id}/checks.json" in implement and "Do not change them" in implement
    assert "trusted-boundary test" in (claude.PROMPTS / "plan_checks.md").read_text(encoding="utf-8")
    assert "RESULT: same strength" in (claude.PROMPTS / "review_check.md").read_text(encoding="utf-8")


# one id R-GUARD resolves (lifecycle/check.py): a dotted Python path, `:` allowed before the function; a DocType; or
# DocType.event or DocType.fieldname
GUARD_ID = re.compile(r"[a-z_]\w*(?:[.:][A-Za-z_]\w*)+|[A-Z][\w ]*\w(?:\.[a-z_]\w*)?")


def test_plan_teaches_guards_values_r_guard_can_resolve():
    """R-GUARD fires on a guards value that names no Symbol, DocEvent, DocType or Field id, and LFS-1's planner copied
    plan.md's prose example into all nine of its guards. Every guards value the template shows is one such id, and
    the rule names the accepted forms and sends prose to assumes."""
    text = (claude.PROMPTS / "plan.md").read_text(encoding="utf-8")
    guards = re.findall(r'guards="([^"]*)"', text)
    assert len(guards) >= 2 and all(GUARD_ID.fullmatch(g) for g in guards), guards
    assert "Stock Entry.before_submit" in guards and 'assumes="hooks.py doc_events runs ' in text
    rule = next(line for line in text.splitlines() if "`guards`" in line)
    assert all(form in rule for form in ("DocType.event", "DocType.fieldname", "`assumes`"))


def test_the_fix_agent_never_gets_a_finding_only_the_proof_lane_can_clear():
    """R-MONEY and R-ACCESS acting in the test lane move the item to the proof lane instead of calling the fix agent
    (runner._check_escalate), so fix.md explains neither rule and no longer counts a lane change as its problem."""
    fix = (claude.PROMPTS / "fix.md").read_text(encoding="utf-8")
    assert "R-MONEY" not in fix and "R-ACCESS" not in fix and "item's lane" not in fix


@pytest.mark.parametrize("name", sorted(TEMPLATE_FIELDS))
def test_template_renders_every_field(name):
    values = {field: f"<<{field} value>>" for field in TEMPLATE_FIELDS[name]}
    out = render_prompt(name, **values)
    for field, value in values.items():
        assert value in out
        assert "{" + field + "}" not in out


@pytest.mark.parametrize("name", ["plan", "review_intent", "review_overpromise", "implement", "fix"])
def test_card_writing_templates_show_the_parseable_card_lines(name):
    lines = render_prompt(name, item_id="LFS-1").splitlines()
    assert "Answer:" in lines and "Approved by:" in lines
    assert any(line.startswith(("## D1: ", "## D7: ")) for line in lines)
