"""Claude Code in the agent cell (engine/claude.py, cell mode): one container per call on a network whose one route out
is the model gateway. The cell's environment is built from nothing and names exactly the gateway's address, every
refusal on the factory's own environment stays, and the gateway's token exists only while a call runs."""

from types import SimpleNamespace

import pytest
from test_engine_claude import MODEL, OK, REFUSED, RESOURCE, TENANT, FakeProc

from ontofactory.engine import claude
from ontofactory.engine.claude import CELL_IMAGE, CELL_NETWORK, GATEWAY_URL, ClaudeEngine, cell_argv, cell_env
from ontofactory.lifecycle.runner import CODE_TOOLS

HOST_SECRETS = {"GH_TOKEN": "ghp_" + "a" * 36, "AZURE_CLIENT_SECRET": "s3cret", "ANTHROPIC_API_KEY": "sk-ant-x",
                "USERPROFILE": "C:\\Users\\someone", "PATH": "C:\\Windows"}
DOCKER = "C:\\Program Files\\Docker\\docker.exe"  # docker_cli() hands back an absolute path only
PRICES = (5.0, 6.25, 0.5, 25.0)  # [engine] usd_per_mtok: input, cache write, cache read, output


def test_the_cell_env_names_exactly_the_gateway_and_nothing_from_the_host(monkeypatch):
    for name, value in HOST_SECRETS.items():
        monkeypatch.setenv(name, value)
    env = cell_env(MODEL)
    assert env["ANTHROPIC_FOUNDRY_BASE_URL"] == GATEWAY_URL == "http://gateway:8080/anthropic"
    assert env["CLAUDE_CODE_SKIP_FOUNDRY_AUTH"] == "1" and env["CLAUDE_CODE_USE_FOUNDRY"] == "1"
    assert set(REFUSED) & set(env) == {"ANTHROPIC_FOUNDRY_BASE_URL", "CLAUDE_CODE_SKIP_FOUNDRY_AUTH"}
    assert not {"ANTHROPIC_FOUNDRY_RESOURCE", "AZURE_TOKEN_CREDENTIALS", "CLAUDE_CODE_GIT_BASH_PATH", "USERPROFILE",
                *HOST_SECRETS} - {"PATH"} & set(env)
    assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin" and env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == MODEL
    assert not any(value in str(env) for value in HOST_SECRETS.values() if len(value) > 8)


def test_cell_argv_runs_one_locked_down_container_on_the_internal_network(tmp_path):
    env = cell_env(MODEL)
    argv = cell_argv("ontofactory-cell-call-x", tmp_path, env, ["claude", "-p"])
    assert argv[:6] == ["docker", "run", "--rm", "-i", "--name", "ontofactory-cell-call-x"]
    pairs = list(zip(argv, argv[1:]))
    for flag in [("--network", CELL_NETWORK), ("--cap-drop", "ALL"), ("--security-opt", "no-new-privileges"),
                 ("--user", "1000:1000"), ("--workdir", "/work"), ("--tmpfs", "/work/factory-runs")]:
        assert flag in pairs
    assert "--read-only" in argv and argv[-3:] == [CELL_IMAGE, "claude", "-p"]
    mounts = [b for a, b in pairs if a == "--mount"]
    assert mounts == [f"type=bind,source={tmp_path},target=/work",
                      f"type=bind,source={tmp_path / '.git'},target=/work/.git,readonly"]
    assert sorted(b for a, b in pairs if a == "--env") == sorted(f"{k}={v}" for k, v in env.items())


class Cell:
    """Every docker and az step of a cell call, faked and recorded."""

    def __init__(self, monkeypatch, tmp_path):
        self.steps, self.left, self.up_error, self.token_error, self.gateway = [], [], None, None, None
        self.token = tmp_path / "secret" / "token"
        monkeypatch.setattr(claude, "CELL_SECRET", self.token)
        monkeypatch.setattr(claude, "cell_containers", lambda: self.steps.append("list") or self.left)
        monkeypatch.setattr(claude, "cell_up", self.up)
        monkeypatch.setattr(claude, "write_token", self.write)
        monkeypatch.setattr(claude, "_docker_kill", lambda name: self.steps.append(("kill", name)))
        monkeypatch.setattr(claude, "docker_cli", lambda: DOCKER)
        monkeypatch.setattr(claude, "az_tenant", lambda env: TENANT)
        for name in REFUSED:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", RESOURCE)
        monkeypatch.setenv("ONTOFACTORY_ENGINE_TENANT", TENANT)

    def up(self, resource, model, *gateway):
        self.steps.append(("up", resource, model))
        self.gateway = gateway  # the gateway's budget and prices
        return self.up_error

    def write(self, path, env):
        self.steps.append("token")
        if self.token_error:
            return self.token_error
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("a-token")
        return None


@pytest.fixture
def cell(monkeypatch, tmp_path):
    return Cell(monkeypatch, tmp_path)


def engine():
    return ClaudeEngine(model=MODEL, max_turns=60, cell=True)


def test_a_cell_call_starts_the_gateway_mints_the_token_runs_the_container_and_drops_the_token(cell, monkeypatch,
                                                                                             tmp_path):
    proc = FakeProc(OK)
    seen = []
    proc.on_launch = lambda env: seen.append(cell.token.read_text())  # the token exists while the call runs
    monkeypatch.setattr(claude.subprocess, "Popen", proc)
    result = engine().run("the prompt", tmp_path, CODE_TOOLS)
    assert result.ok and result.usage and seen == ["a-token"] and not cell.token.exists()
    assert cell.steps[:3] == ["list", ("up", RESOURCE, MODEL), "token"]
    (argv, kwargs), = proc.calls
    assert argv[:2] == [DOCKER, "run"] and CELL_IMAGE in argv and proc.inputs == [b"the prompt"]
    command = argv[argv.index(CELL_IMAGE) + 1:]
    assert command[:2] == ["sh", "-c"] and command[3] == claude.CLAUDE_LINUX_SHA256
    assert command[4] == "/usr/local/bin/claude" and "--restricted" in command and "--max-budget-usd" in command
    assert str(tmp_path) not in kwargs.get("cwd", "")  # the docker CLI never starts from the agent's folder
    assert result.env_sha256 == claude.env_sha256(cell_env(MODEL)) and result.azure_tenant == TENANT


@pytest.mark.parametrize("name", REFUSED)
def test_every_refusal_on_the_factorys_own_environment_stays(cell, monkeypatch, tmp_path, name):
    monkeypatch.setenv(name, GATEWAY_URL)  # even the gateway's own address: only the engine sets it, in the cell
    monkeypatch.setattr(claude.subprocess, "Popen", proc := FakeProc(OK))
    result = engine().run("p", tmp_path, CODE_TOOLS)
    assert result.ok is False and name in result.error and proc.calls == [] and cell.steps == []


@pytest.mark.parametrize("left, said", [(["ontofactory-cell-call-old"], "ontofactory-cell-call-old"),
                                        (None, "could not be listed")])
def test_a_container_an_earlier_call_left_or_an_unreadable_list_refuses_the_call(cell, monkeypatch, tmp_path, left,
                                                                                  said):
    cell.left = left
    monkeypatch.setattr(claude.subprocess, "Popen", proc := FakeProc(OK))
    result = engine().run("p", tmp_path, CODE_TOOLS)
    assert result.ok is False and said in result.error and proc.calls == []


def test_a_tenant_other_than_the_protocols_refuses_before_any_token(cell, monkeypatch, tmp_path):
    monkeypatch.setattr(claude, "az_tenant", lambda env: "other-tenant")
    monkeypatch.setattr(claude.subprocess, "Popen", proc := FakeProc(OK))
    result = engine().run("p", tmp_path, CODE_TOOLS)
    assert result.ok is False and "other-tenant" in result.error and "token" not in cell.steps and proc.calls == []


@pytest.mark.parametrize("field", ["up_error", "token_error"])
def test_no_gateway_or_no_token_starts_no_container(cell, monkeypatch, tmp_path, field):
    setattr(cell, field, f"{field} happened")
    monkeypatch.setattr(claude.subprocess, "Popen", proc := FakeProc(OK))
    result = engine().run("p", tmp_path, CODE_TOOLS)
    assert result.ok is False and f"{field} happened" in result.error and proc.calls == []
    assert not cell.token.exists()


def test_the_time_limit_kills_the_container_and_the_token_goes(cell, monkeypatch, tmp_path):
    monkeypatch.setattr(claude.subprocess, "Popen", FakeProc(OK, hang=True))
    result = engine().run("p", tmp_path, CODE_TOOLS, timeout=5)
    kills = [s for s in cell.steps if isinstance(s, tuple) and s[0] == "kill"]
    assert result.ok is False and "timed out" in result.error and len(kills) >= 1
    assert kills[0][1].startswith("ontofactory-cell-call-") and not cell.token.exists()


def test_the_gateway_gets_the_day_cap_plus_one_calls_budget_and_the_prices(cell, monkeypatch, tmp_path):
    """The gateway refuses once the UTC day's metered cost reaches [engine] day_cap_usd plus one call's budget
    (MAX_BUDGET_USD): a call that started under the cap may finish, and nothing more gets through."""
    monkeypatch.setattr(claude.subprocess, "Popen", FakeProc(OK))
    ClaudeEngine(model=MODEL, cell=True, day_cap_usd=20.0, usd_per_mtok=PRICES).run("p", tmp_path, CODE_TOOLS)
    assert cell.gateway == (30.0, PRICES)
    monkeypatch.setattr(claude.subprocess, "Popen", FakeProc(OK))
    engine().run("p", tmp_path, CODE_TOOLS)
    assert cell.gateway == (0.0, ())  # no day cap: the gateway meters and refuses nothing


def test_cell_up_hands_the_gateway_its_budget_and_prices(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(claude, "_docker", lambda *args, **kw: seen.append(kw["env"])
                        or SimpleNamespace(returncode=0, stderr=""))
    monkeypatch.setattr(claude, "CELL_SECRET", tmp_path / "secret" / "token")
    monkeypatch.setattr(claude, "CELL_LOG", tmp_path / "log")
    assert claude.cell_up("res", MODEL, 30.0, PRICES) is None
    assert (seen[0]["CELL_BUDGET_USD"], seen[0]["CELL_USD_PER_MTOK"]) == ("30", "5,6.25,0.5,25")
