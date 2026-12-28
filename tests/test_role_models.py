"""A model per agent role (#39). [engine] models maps agent roles to models, and [engine] model serves every other role.
An unknown role fails when the config loads. The agent cell's gateway passes every configured model, a call runs on the
model it names, each agent line names the model its role asked for, and `ontofactory replay --agents` recomputes it
from the config of the line's commit. With no per-role setting every role runs on [engine] model, as before."""

import json
from types import SimpleNamespace

import pytest

from ontofactory.cli import main
from ontofactory.config import ConfigError, from_dict, load_config
from ontofactory.engine import claude
from ontofactory.engine.cell import gateway
from ontofactory.engine.claude import ClaudeEngine
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle import runner as runner_mod

from test_engine_cell import cell, checkout, through  # noqa: F401  (fixtures)
from test_engine_claude import OK, FakeProc, popen, ready  # noqa: F401  (fixtures)
from test_lifecycle_runner import (  # noqa: F401  (fixtures)
    COMMIT, ENGINE_FIXTURES, RESOURCE, STREAM, TENANT, f, factory_checkout, git, sandbox,
)

# every agent call renders the prompt template its role names, and its agent line names that role
ROLES = sorted(path.stem for path in claude.PROMPTS.glob("*.md"))
DEFAULT, PLANNER, FIXER = "example-default", "example-planner", "example-fixer"
PER_ROLE = f'[engine]\nmodel = "{DEFAULT}"\n\n[engine.models]\nplan = "{PLANNER}"\nfix = "{FIXER}"\n'
DEFAULT_ONLY = f'[engine]\nmodel = "{DEFAULT}"\n'


def write_config(folder, text):
    (folder / ".ontofactory").mkdir(parents=True, exist_ok=True)
    (folder / ".ontofactory" / "config.toml").write_text(text, encoding="utf-8")
    return folder


def test_config_maps_each_role_to_its_model_and_the_default_serves_the_rest(tmp_path):
    assert {"plan", "implement", "fix", "review_intent"} <= set(ROLES)
    engine = load_config(write_config(tmp_path, PER_ROLE)).engine
    assert {role: engine.model_for(role) for role in ROLES} == {**dict.fromkeys(ROLES, DEFAULT), "plan": PLANNER,
                                                                "fix": FIXER}
    every = from_dict({"engine": {"models": {role: f"example-{role}" for role in ROLES}}}).engine
    assert [every.model_for(role) for role in ROLES] == [f"example-{role}" for role in ROLES]


@pytest.mark.parametrize("entry, named", [('plann = "example-planner"', "unknown role 'plann'"),
                                          ('plan = ""', "plan"), ("plan = 3", "models")])
def test_an_unknown_role_or_an_entry_that_names_no_model_fails_when_the_config_loads(tmp_path, entry, named):
    write_config(tmp_path, f'[engine]\nmodel = "{DEFAULT}"\n\n[engine.models]\n{entry}\n')
    with pytest.raises(ConfigError, match=r"\[engine\] models") as refused:
        load_config(tmp_path)
    assert named in str(refused.value)


def gateway_env(folder, monkeypatch, text):
    """The environment the engine that the runner builds from text starts the cell's gateway with. The test's docker
    refuses `compose up`, so the call stops there."""
    started = []
    monkeypatch.setattr(claude, "_docker", lambda *args, **kw: started.append(kw["env"]) or SimpleNamespace(
        returncode=1, stdout="", stderr="the test's docker starts nothing"))
    monkeypatch.setattr(claude, "cell_containers", lambda: [])
    monkeypatch.setattr(claude, "az_tenant", lambda env: TENANT)
    monkeypatch.setattr(claude, "CELL_SECRET", folder / "secret" / "token")
    monkeypatch.setattr(claude, "CELL_LOG", folder / "log")
    for name in claude.REFUSED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(claude.RESOURCE_ENV, RESOURCE)
    monkeypatch.setenv(claude.TENANT_ENV, TENANT)
    config = load_config(write_config(folder, text.replace("[engine]\n", "[engine]\ncell = true\n", 1)))
    result = runner_mod._default_engine(config).run("p", folder, ["Read"])
    assert not result.ok and "starts nothing" in result.error
    (env,) = started
    return env


def test_the_cell_gateway_passes_every_configured_model_and_refuses_another(tmp_path, monkeypatch):
    env = gateway_env(tmp_path, monkeypatch, PER_ROLE)
    allowed = [d for d in env["CELL_DEPLOYMENTS"].split(",") if d]  # as gateway.main() reads it
    assert sorted(allowed) == sorted({DEFAULT, PLANNER, FIXER})
    passes = gateway.Gateway(env["CELL_UPSTREAM"], allowed, tmp_path / "token", tmp_path / "gateway.jsonl")
    for model in (DEFAULT, PLANNER, FIXER):
        assert passes.request(gateway.PATH, json.dumps({"model": model}).encode())[1]["model"] == model
    with pytest.raises(gateway.Refused) as refused:
        passes.request(gateway.PATH, json.dumps({"model": "example-other"}).encode())
    assert refused.value.status == 403


def test_a_host_call_names_its_model_to_claude_code_and_its_subagents(ready, popen):
    proc = popen(FakeProc(OK))
    assert ClaudeEngine(command=ready, model=DEFAULT, models=(PLANNER, FIXER)).run(
        "p", cwd="work", allowed_tools=["Read"], model=PLANNER).ok
    ((argv, kwargs),) = proc.calls
    assert argv[argv.index("--model") + 1] == PLANNER
    assert {kwargs["env"][name] for name in claude.MODEL_VARS} == {PLANNER}


def test_a_cell_call_names_its_model_and_the_gateway_passes_every_model_the_engine_knows(cell, monkeypatch, tmp_path):
    proc = FakeProc(OK)
    monkeypatch.setattr(claude.subprocess, "Popen", through(proc))
    assert ClaudeEngine(model=DEFAULT, models=(PLANNER, FIXER), cell=True).run(
        "p", checkout(tmp_path), ["Read"], model=FIXER).ok
    ((argv, _),) = proc.calls
    assert argv[argv.index("--model") + 1] == FIXER
    assert {a.split("=", 1)[1] for a in argv if a.split("=", 1)[0] in claude.MODEL_VARS} == {FIXER}
    (up,) = [step for step in cell.steps if step[0] == "up"]
    assert sorted(up[2].split(",")) == sorted({DEFAULT, PLANNER, FIXER})


class Asked:
    """The sandbox's fake engine, noting the model each call asks for. Its events report that model, as Claude Code's
    do on Foundry."""

    def __init__(self, engine, stream):
        self.engine, self.stream, self.models = engine, stream, []

    def run(self, prompt, cwd, allowed_tools, max_turns, timeout, model=None):
        self.models.append((prompt.split("\n", 1)[0].split()[1], model))
        self.engine.stream = self.stream.replace(b'"claude-opus-5"', json.dumps(model).encode()) if model else self.stream
        return self.engine.run(prompt, cwd, allowed_tools, max_turns, timeout)


def on(f, text, stream=STREAM):
    """Commit text as the sandbox's [engine] config, as an operator would. Returns the engine, which notes the model
    each call asks for."""
    path = f.repo / ".ontofactory" / "config.toml"
    path.write_text(path.read_text(encoding="utf-8") + "\n" + text, encoding="utf-8")
    git(f.repo, "commit", "-q", "-am", "agent models")
    git(f.repo, "push", "-q", "origin", "main")
    f.config.engine, f.engine = load_config(f.repo).engine, Asked(f.engine, stream)
    return f.engine


def log(f):
    return f.repo / "factory-runs" / "attempts.jsonl"


def agent_lines(f):
    return [rec for rec, _ in attempts.read(log(f)) if rec["kind"] == "agent"]


def replay_agents(f, record, capsys, *extra):
    capsys.readouterr()
    code = main(["replay", "--repo", str(f.repo), "--record", str(record), "--item", "LFS-1", "--at", COMMIT,
                 "--agents", *extra])
    return code, capsys.readouterr().out.splitlines()


def rechained(record, out, seq, **fields):
    """A copy of the log with fields changed on line seq and the hash chain rebuilt, as a forger would write it."""
    for rec, _ in attempts.read(record):
        kept = {key: value for key, value in rec.items() if key not in ("seq", "prev")}
        attempts.append(out, {**kept, **(fields if rec["seq"] == seq else {})})
    return out


def test_each_agent_line_names_the_model_its_role_asked_for_and_replay_matches_it(f, capsys, tmp_path):
    engine = on(f, PER_ROLE + 'review_diff = "example-reviewer"\n')
    f.through_decide()
    lines = agent_lines(f)
    assert {"plan", "implement", "fix", "review_diff"} <= {rec["role"] for rec in lines}
    want = {"plan": PLANNER, "fix": FIXER, "review_diff": "example-reviewer"}
    assert [(rec["role"], rec["deployment"]) for rec in lines] == [(rec["role"], want.get(rec["role"], DEFAULT))
                                                                   for rec in lines]
    assert engine.models == [(rec["role"], rec["deployment"]) for rec in lines]
    assert all(rec["model"] == rec["deployment"] for rec in lines)

    assert replay_agents(f, log(f), capsys) == (0, [f"{rec['seq']} match" for rec in lines])
    fix = next(rec for rec in lines if rec["role"] == "fix")
    forged = rechained(log(f), tmp_path / "forged.jsonl", fix["seq"], deployment=DEFAULT, model=DEFAULT)
    code, out = replay_agents(f, forged, capsys)
    assert code == 1 and [line for line in out if "MISMATCH" in line] == [
        f"{fix['seq']} MISMATCH deployment {FIXER} (recorded {DEFAULT}); model {FIXER} (recorded {DEFAULT})"]
    assert replay_agents(f, log(f), capsys, "--lean")[0] == 2  # --agents takes no --lean, --graph or --ontology


def test_a_call_that_was_not_counted_names_the_model_it_asked_for_too(f, capsys):
    """A call with no accounting record names no model of its own, so replay checks its deployment alone."""
    on(f, PER_ROLE, (ENGINE_FIXTURES / "claude_stream_unreachable.jsonl").read_bytes())  # R2, no network
    f.runner().run("LFS-1", issue=1)
    (line,) = agent_lines(f)
    assert (line["role"], line["model"], line["deployment"]) == ("plan", None, PLANNER) and line["error"]
    assert replay_agents(f, log(f), capsys) == (0, [f"{line['seq']} match"])


def test_with_no_per_role_setting_every_role_runs_on_the_default_model_as_before(f, capsys, tmp_path, monkeypatch):
    engine = from_dict({"engine": {"model": DEFAULT}}).engine
    assert engine.models == {} and {engine.model_for(role) for role in ROLES} == {DEFAULT}
    assert gateway_env(tmp_path / "cell", monkeypatch, DEFAULT_ONLY)["CELL_DEPLOYMENTS"] == DEFAULT

    engine = on(f, DEFAULT_ONLY)
    f.through_decide()
    lines = agent_lines(f)
    assert {"plan", "implement", "fix"} <= {rec["role"] for rec in lines}
    assert engine.models == [(rec["role"], DEFAULT) for rec in lines]
    assert {rec["deployment"] for rec in lines} == {rec["model"] for rec in lines} == {DEFAULT}
    assert replay_agents(f, log(f), capsys) == (0, [f"{rec['seq']} match" for rec in lines])
