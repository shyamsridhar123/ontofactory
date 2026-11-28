import json
import subprocess
from pathlib import Path

import pytest

from ontofactory.engine import copilot
from ontofactory.engine.copilot import ALWAYS_DENY, CopilotEngine, copilot_rules, parse_events, resolve_command
from ontofactory.lifecycle import runner as runner_mod

FIXTURE = Path(__file__).parent / "fixtures" / "engine" / "copilot_ok.jsonl"
HOSTILE = 'title"; & calc.exe | rm -rf / $(whoami) %PATH% ^& echo pwned'


def test_parse_real_event_stream():
    result = parse_events(FIXTURE.read_text(encoding="utf-8").splitlines())
    assert result.ok and result.text == "ok" and result.session_id
    assert (result.premium_requests, result.model) == (1, "gpt-6.1-sol")
    assert result.usage.get("cache_write", 0) > 0


def test_parse_failure_and_garbage():
    result = parse_events(["not json", json.dumps({"type": "result", "exitCode": 1})])
    assert not result.ok and "exit code 1" in result.error


def test_rules_map_claude_tools_without_allow_all():
    rules = copilot_rules(["Read", "Grep", "Edit", "Write", "Bash(python -m pytest:*)", "Bash(pytest:*)"])
    assert rules == ["write", "shell(python)", "shell(pytest)"]
    assert copilot_rules(["Read", "Grep", "Glob"]) == []


def test_argv_never_carries_prompt_text_and_denies_github(monkeypatch):
    monkeypatch.setattr(copilot.shutil, "which", lambda c: r"C:\Tools\copilot.EXE")
    argv = CopilotEngine().argv(".ontofactory/cache/prompts/abc.md", ["Edit", "Bash(pytest:*)"])
    joined = " ".join(argv)
    assert "--allow-all-tools" not in argv and "--disable-builtin-mcps" in argv
    for rule in ALWAYS_DENY:
        assert ("--deny-tool", rule) in list(zip(argv, argv[1:]))
    assert ".ontofactory/cache/prompts/abc.md" in joined


@pytest.mark.parametrize("shim", [r"C:\npm\copilot.cmd", r"C:\npm\copilot.BAT"])
def test_cmd_and_bat_shims_are_refused(monkeypatch, shim):
    monkeypatch.setattr(copilot.shutil, "which", lambda c: shim)
    with pytest.raises(ValueError):
        resolve_command("copilot")
    result = CopilotEngine().run("x", cwd=".", allowed_tools=["Read"])
    assert not result.ok and "refusing" in result.error


def test_run_puts_prompt_in_a_file_and_removes_it(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(copilot.shutil, "which", lambda c: r"C:\Tools\copilot.EXE")
    monkeypatch.setenv("ONTOFACTORY_DECISION_API_KEY", "secret-value")

    def fake_run(argv, **kw):
        prompt_rel = argv[2].split("the file ", 1)[1].split(". Read", 1)[0]
        seen["prompt"] = (tmp_path / prompt_rel).read_text(encoding="utf-8")
        seen["argv"], seen["kw"] = argv, kw
        return subprocess.CompletedProcess(argv, 0, FIXTURE.read_text(encoding="utf-8"), "")

    monkeypatch.setattr(copilot.subprocess, "run", fake_run)
    result = CopilotEngine().run(HOSTILE, cwd=tmp_path, allowed_tools=["Read", "Edit"])
    assert result.ok and result.text == "ok"
    assert seen["prompt"] == HOSTILE
    assert HOSTILE not in " ".join(seen["argv"])
    assert not seen["kw"].get("shell")
    assert "ONTOFACTORY_DECISION_API_KEY" not in seen["kw"]["env"]
    assert not list((tmp_path / ".ontofactory" / "cache" / "prompts").glob("*.md"))


def test_run_reports_timeout_and_cleans_up(monkeypatch, tmp_path):
    monkeypatch.setattr(copilot.shutil, "which", lambda c: r"C:\Tools\copilot.EXE")

    def fake_run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(copilot.subprocess, "run", fake_run)
    result = CopilotEngine(timeout_s=1).run("x", cwd=tmp_path, allowed_tools=["Read"])
    assert not result.ok and "timed out" in result.error
    assert not list((tmp_path / ".ontofactory" / "cache" / "prompts").glob("*.md"))


def test_run_keeps_the_raw_events_and_the_cli_version_they_name(monkeypatch, tmp_path):
    """The factory log keeps each call's raw events, so token counts and model can be checked against them."""
    events = FIXTURE.read_text(encoding="utf-8")
    monkeypatch.setattr(copilot.shutil, "which", lambda c: r"C:\Tools\copilot.EXE")
    monkeypatch.setattr(copilot.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, events, ""))
    result = CopilotEngine().run("x", cwd=tmp_path, allowed_tools=["Read"])
    assert result.ok and result.events == events and result.copilot_cli == "1.0.115-3"


def test_a_timeout_keeps_the_events_that_arrived_and_stays_a_failed_call(monkeypatch, tmp_path):
    """subprocess.run hands a timed-out child's output to TimeoutExpired, as bytes on POSIX."""
    partial = FIXTURE.read_text(encoding="utf-8").splitlines(keepends=True)[0]
    monkeypatch.setattr(copilot.shutil, "which", lambda c: r"C:\Tools\copilot.EXE")

    def fake_run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1, output=partial.encode("utf-8"))

    monkeypatch.setattr(copilot.subprocess, "run", fake_run)
    result = CopilotEngine(timeout_s=1).run("x", cwd=tmp_path, allowed_tools=["Read"])
    assert not result.ok and "timed out" in result.error and result.usage == {}
    assert result.events == partial


def test_runner_picks_copilot_engine_from_config():
    class E:
        command, model, max_turns = "copilot", "", 40

    class C:
        engine = E()

    assert isinstance(runner_mod._default_engine(C()), CopilotEngine)
    E.command = "claude"
    assert not isinstance(runner_mod._default_engine(C()), CopilotEngine)
