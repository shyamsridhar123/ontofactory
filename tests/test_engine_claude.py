"""Claude Code adapter (scratch/engine-claude-design.md, revision 4): the argv and child environment every recorded
probe call ran with, the checks that start nothing, and parse_stream on recorded streams. Expected readings are the
frozen mission gate's own reading of the same bytes (scratch/gate-v2-evidence/harness.py --read). The R1, R2 and A1
streams differ from those bytes only in the init line's cwd, which parse_stream does not read."""

import contextlib
import hashlib
import io
import json
import os
import re
import string
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ontofactory.engine import claude
from ontofactory.engine.claude import ClaudeEngine, engine_env, parse_stream, render_prompt
from ontofactory.lifecycle.metrics import counted
from ontofactory.lifecycle.runner import CHECK_REVIEW_TOOLS, CODE_TOOLS, PLAN_TOOLS, REVIEW_TOOLS

FIXTURES = Path(__file__).parent / "fixtures" / "engine"
MODEL, RESOURCE, TENANT = "claude-opus-5", "example-foundry", "abcdef00-0000-4000-8000-000000000001"
OK = (FIXTURES / "claude_stream_ok.jsonl").read_bytes()  # R1, a real call on the Foundry deployment
R1_TOKENS = {"input": 4, "cache_read": 9071, "cache_write": 876, "output": 88}
SETTINGS = '{"permissions":{"blockReadsOutsideWorkingDirectories":true}}'
DENY = "Bash(git:*),Bash(gh:*),Bash(docker:*),Bash(curl:*),Bash(wget:*)"
# probe_foundry.py --dry-run --tools code, argv[1:], pasted, less its Bash(python -m ruff:*) rule, which no final check
# ran; --tools plan differs in the allowed rules only
PROBE_CODE = ["-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "manual", "--permission-prompts",
              "none", "--max-turns", "60", "--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence",
              "--settings", SETTINGS, "--tools", "Read,Grep,Glob,Edit,Write,Bash", "--allowedTools",
              "Read,Grep,Glob,Edit,Write,Bash(python -m pytest:*),Bash(pytest:*),Bash(python -m py_compile:*)",
              "--disallowedTools", DENY, "--max-budget-usd", "10", "--model", MODEL]
PROBE_PLAN = [*PROBE_CODE[:19], "Read,Grep,Glob,Edit,Write,Bash(python -P -m py_compile:*)", *PROBE_CODE[20:]]
KEEP = ["SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
        "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)", "SYSTEMDRIVE", "USERNAME", "USERDOMAIN", "COMPUTERNAME", "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE", "OS"]
FIXED = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "CLAUDE_CODE_NO_MODEL_FALLBACK": "1",
         "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1",
         "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1", "BASH_DEFAULT_TIMEOUT_MS": "600000",
         "CLAUDE_CODE_GIT_BASH_PATH": "C:\\Program Files\\Git\\bin\\bash.exe", "AZURE_TOKEN_CREDENTIALS": "dev",
         "NoDefaultCurrentDirectoryInExePath": "1"}
MODEL_VARS = ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
              "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")
REFUSED = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_FOUNDRY_API_KEY",
           "ANTHROPIC_FOUNDRY_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_FOUNDRY_BASE_URL", "CLAUDE_CODE_SKIP_FOUNDRY_AUTH")
# variables 2.1.295 reads that change counts, cost, retries, the provider or the tools, and credentials of other tools
LEAKS = ("DISABLE_PROMPT_CACHING", "API_TIMEOUT_MS", "MAX_THINKING_TOKENS", "FALLBACK_FOR_ALL_PRIMARY_MODELS", "CLAUDECODE",
         "CLAUDE_CODE_USE_POWERSHELL_TOOL", "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST", "CLAUDE_CODE_USE_BEDROCK",
         "AZURE_CLIENT_ID", "GH_TOKEN")
REAL_MANAGED_SETTINGS = claude.managed_settings  # before any test stubs it


def fixture(name):
    return (FIXTURES / f"claude_stream_{name}.jsonl").read_bytes()


def with_result(change, data=OK):
    """data with its last result event passed through change(event), written back as one compact JSON line."""
    lines = data.split(b"\n")
    n = max(i for i, raw in enumerate(lines) if raw and json.loads(raw).get("type") == "result")
    event = json.loads(lines[n])
    change(event)
    lines[n] = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return b"\n".join(lines)


class Stdin(io.BytesIO):
    """The child's stdin: what was written to it goes to inputs when it is closed."""

    def __init__(self, inputs):
        super().__init__()
        self.inputs = inputs

    def close(self):
        if not self.closed:
            self.inputs.append(self.getvalue())
        super().close()


class FakeProc:
    """Stands in for subprocess.Popen: records each launch and the bytes its stdin got; stdout and stderr read from
    memory; wait raises TimeoutExpired once when hang is set, and every time when stuck is set, where kill does
    nothing either (a process that outlives every kill)."""

    pid = 4242

    def __init__(self, stdout=b"", returncode=0, stderr=b"", hang=False, stuck=False):
        self.out, self.code, self.err, self.hang, self.stuck = stdout, returncode, stderr, hang, stuck
        self.calls, self.inputs, self.waits, self.returncode, self.on_launch = [], [], [], None, None

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        self.returncode, self.stdin = None, Stdin(self.inputs)
        self.stdout, self.stderr = io.BytesIO(self.out), io.BytesIO(self.err)
        if self.on_launch:
            self.on_launch(kwargs["env"])
        return self

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.hang or self.stuck:
            self.hang = False
            raise subprocess.TimeoutExpired("claude", timeout)
        self.returncode = self.code
        return self.code

    def poll(self):
        return self.returncode

    def kill(self):
        if not self.stuck:
            self.returncode = 1


@pytest.fixture
def ready(monkeypatch, tmp_path):
    """Every check before launch passes: a stand-in binary whose sha256 is the pin, no managed settings, az signed in
    to the protocol's tenant, no process left from an earlier call, the resource and the tenant set, no refused
    variable. Returns the binary's path."""
    exe = tmp_path / "bin" / "claude.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"stands in for Claude Code 2.1.295")
    monkeypatch.setattr(claude, "CLAUDE_SHA256", hashlib.sha256(exe.read_bytes()).hexdigest())
    monkeypatch.setattr(claude, "managed_settings", lambda: [])
    monkeypatch.setattr(claude, "az_tenant", lambda env: TENANT)
    monkeypatch.setattr(claude, "processes", lambda: [])
    monkeypatch.setattr(claude, "LEFT_FILE", tmp_path / "left.json")  # never the operator's temp folder
    for name in REFUSED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", RESOURCE)
    monkeypatch.setenv("ONTOFACTORY_ENGINE_TENANT", TENANT)
    return str(exe)


@pytest.fixture
def popen(monkeypatch):
    def install(proc):
        monkeypatch.setattr(claude.subprocess, "Popen", proc)
        return proc

    return install


def engine(command, **kw):
    return ClaudeEngine(command=command, model=MODEL, max_turns=60, **kw)


def refused(proc, result):
    return proc.calls == [] and result.ok is False and result.events is None and bool(result.error)


# ---------------------------------------------------------------- argv and environment
def test_argv_matches_the_step_1_probe(ready, popen):
    """Each runner tool list gets the argv probe_foundry.py built for every recorded call, less the probe's ruff rule
    in the code list; the prompt goes to stdin as UTF-8 bytes, with no shell."""
    e = engine(ready)
    assert e.argv(CODE_TOOLS, 60) == [ready, *PROBE_CODE]
    assert e.argv(PLAN_TOOLS, 60) == [ready, *PROBE_PLAN]
    for tools in (REVIEW_TOOLS, CHECK_REVIEW_TOOLS):
        names = ",".join(tools)  # no Bash rule: the base names are the rules
        assert e.argv(tools, 60) == [ready, *PROBE_CODE[:17], names, "--allowedTools", names, *PROBE_CODE[20:]]
    proc = popen(FakeProc(OK))
    prompt = "Plan LFS-1: café, naïve {item_id}"
    assert e.run(prompt, cwd="work", allowed_tools=CODE_TOOLS).ok
    ((argv, kwargs),) = proc.calls
    assert argv == [ready, *PROBE_CODE] and proc.inputs == [prompt.encode("utf-8")] and proc.waits == [3600]
    assert kwargs["cwd"] == "work" and not kwargs.get("shell")
    assert (kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]) == (subprocess.PIPE,) * 3


def test_argv_denies_git_gh_docker_curl_wget_and_caps_spend(ready):
    for tools in (PLAN_TOOLS, CODE_TOOLS, REVIEW_TOOLS, CHECK_REVIEW_TOOLS, ["Read"]):
        argv = engine(ready).argv(tools, 3)
        assert argv[argv.index("--disallowedTools") + 1] == DENY and argv.count("--disallowedTools") == 1
        assert argv[argv.index("--max-budget-usd") + 1] == "10" and argv[argv.index("--max-turns") + 1] == "3"
        assert not {"--dangerously-skip-permissions", "bypassPermissions", "auto"} & set(argv)


def test_env_is_an_allowlist_with_the_foundry_route(tmp_path):
    shell = {**dict.fromkeys(KEEP, "kept"), **dict.fromkeys(LEAKS, "leak"), **dict.fromkeys(REFUSED, "secret")}
    env = engine_env(shell, tmp_path, MODEL, RESOURCE)
    assert sorted(env) == sorted([*KEEP, *FIXED, "CLAUDE_CODE_USE_FOUNDRY", "ANTHROPIC_FOUNDRY_RESOURCE",
                                  "CLAUDE_CONFIG_DIR", *MODEL_VARS])
    assert {k: env[k] for k in FIXED} == FIXED and all(env[k] == MODEL for k in MODEL_VARS)
    assert (env["CLAUDE_CODE_USE_FOUNDRY"], env["ANTHROPIC_FOUNDRY_RESOURCE"]) == ("1", RESOURCE)
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path) and all(env[k] == "kept" for k in KEEP)
    assert not {"leak", "secret"} & set(env.values()) and not set(LEAKS + REFUSED) & set(env)
    # revision 4's P4, S1 and R9 ran from a shell with every KEEP name: 44 child names, sha256 08db5db41737...
    assert len(env) == 44
    assert claude.env_sha256(env) == "08db5db41737fccff866a918230e8e3fa9f9e4e6e5de5d50554f49b0bcb411cb"
    assert claude.env_sha256(env) == hashlib.sha256("\n".join(sorted(env)).encode()).hexdigest()


def test_env_sets_the_dev_credential_chain_and_no_cwd_search(tmp_path):
    azure = ("AZURE_TENANT_ID", "AZURE_CLIENT_SECRET", "AZURE_FEDERATED_TOKEN_FILE", "AZURE_AUTHORITY_HOST",
             "IDENTITY_ENDPOINT", "MSI_ENDPOINT", "AZURE_CONFIG_DIR")
    shell = {"PATH": "C:\\bin", **dict.fromkeys(azure, "x"), "AZURE_TOKEN_CREDENTIALS": "prod",
             "NODEFAULTCURRENTDIRECTORYINEXEPATH": "0"}
    env = engine_env(shell, tmp_path, MODEL, RESOURCE)
    assert env["AZURE_TOKEN_CREDENTIALS"] == "dev" and env["NoDefaultCurrentDirectoryInExePath"] == "1"
    assert not set(azure) & set(env) and "NODEFAULTCURRENTDIRECTORYINEXEPATH" not in env


# ---------------------------------------------------------------- checks that start nothing
@pytest.mark.parametrize("name", REFUSED)
def test_a_credential_or_gateway_variable_refuses_to_start(ready, popen, monkeypatch, name):
    assert set(claude.REFUSED) == set(REFUSED)
    monkeypatch.setenv(name, "value-in-the-factory-shell")
    proc = popen(FakeProc(OK))
    result = engine(ready).run("p", "work", ["Read"])
    assert refused(proc, result) and name in result.error and "value-in-the-factory-shell" not in result.error


@pytest.mark.parametrize("value", [None, "", f"https://{RESOURCE}.services.ai.azure.com",
                                   f"{RESOURCE}.services.ai.azure.com", "a", "-aihub", "x" * 65])
def test_a_missing_or_malformed_foundry_resource_refuses_to_start(ready, popen, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ANTHROPIC_FOUNDRY_RESOURCE")
    else:
        monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", value)
    proc = popen(FakeProc(OK))
    result = engine(ready).run("p", "work", ["Read"])
    assert refused(proc, result) and "ANTHROPIC_FOUNDRY_RESOURCE" in result.error
    result = engine(ready, foundry_resource=RESOURCE).run("p", "work", ["Read"])  # the argument comes first
    assert result.ok and result.foundry_resource == RESOURCE
    assert proc.calls[0][1]["env"]["ANTHROPIC_FOUNDRY_RESOURCE"] == RESOURCE


def test_a_binary_with_another_sha256_refuses_to_start(ready, popen, tmp_path):
    other = tmp_path / "other" / "claude.exe"
    other.parent.mkdir()
    other.write_bytes(b"a replaced binary that still reports 2.1.295 in its init event")
    proc = popen(FakeProc(OK))
    for command in (str(other), str(tmp_path / "missing" / "claude.exe")):
        result = engine(command).run("p", "work", ["Read"])
        assert refused(proc, result) and command in result.error
    assert engine(ready).run("p", "work", ["Read"]).ok and len(proc.calls) == 1  # the pinned build starts


class FakeWinreg:
    """winreg with the ClaudeCode policy key under the hives `keys` names, as (subkeys, values)."""

    HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "HKLM", "HKCU"

    def __init__(self, keys):
        self.keys = keys

    def OpenKey(self, hive, path):
        assert path == "SOFTWARE\\Policies\\ClaudeCode"
        if hive not in self.keys:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return contextlib.nullcontext(hive)

    def QueryInfoKey(self, key):
        subkeys, values = self.keys[key]
        return subkeys, values, 0


def test_managed_policy_settings_refuse_to_start(ready, popen, monkeypatch, tmp_path):
    """Managed settings reach every call under --restricted and --safe-mode, so a policy key that holds a value or a
    subkey, or a policy folder, starts nothing. The HKLM key exists and is empty on the operator's machine today."""
    monkeypatch.setattr(claude, "managed_settings", REAL_MANAGED_SETTINGS)
    folders = (tmp_path / "Program Files" / "ClaudeCode", tmp_path / "ProgramData" / "ClaudeCode")
    monkeypatch.setattr(claude, "POLICY_DIRS", tuple(map(str, folders)))
    cases = [({}, None, []), ({"HKLM": (0, 0)}, None, []),
             ({"HKLM": (0, 1)}, None, ["HKLM\\SOFTWARE\\Policies\\ClaudeCode"]),
             ({"HKLM": (0, 0), "HKCU": (1, 0)}, None, ["HKCU\\SOFTWARE\\Policies\\ClaudeCode"]),
             ({}, folders[1], [str(folders[1])])]
    for keys, folder, want in cases:
        monkeypatch.setitem(sys.modules, "winreg", FakeWinreg(keys))
        if folder:
            folder.mkdir(parents=True)
        assert claude.managed_settings() == want
        proc = popen(FakeProc(OK))
        result = engine(ready).run("p", "work", ["Read"])
        if want:
            assert refused(proc, result) and want[0] in result.error
        else:
            assert result.ok and len(proc.calls) == 1


def test_a_tenant_other_than_the_protocols_refuses_to_start(ready, popen, monkeypatch):
    seen = []
    for found in ("72f988bf-86f1-41af-91ab-2d7cd011db47", None):  # another tenant; az cannot say
        monkeypatch.setattr(claude, "az_tenant", lambda env, found=found: seen.append(env) or found)
        proc = popen(FakeProc(OK))
        result = engine(ready).run("p", "work", ["Read"])
        assert refused(proc, result) and TENANT in result.error
    assert all(env["CLAUDE_CODE_USE_FOUNDRY"] == "1" for env in seen)  # az runs with the child's environment
    monkeypatch.setattr(claude, "az_tenant", lambda env: TENANT.upper())  # tenant ids compare without case
    monkeypatch.delenv("ONTOFACTORY_ENGINE_TENANT")
    proc = popen(FakeProc(OK))
    result = engine(ready).run("p", "work", ["Read"])
    assert refused(proc, result) and "ONTOFACTORY_ENGINE_TENANT" in result.error  # nothing to check az against
    result = engine(ready, azure_tenant=TENANT).run("p", "work", ["Read"])
    assert result.ok and result.azure_tenant == TENANT.upper() and len(proc.calls) == 1


def test_cmd_and_bat_shims_are_refused(ready, popen, monkeypatch):
    proc = popen(FakeProc(OK))
    for shim in (r"C:\Users\op\AppData\Roaming\npm\claude.CMD", r"C:\tools\claude.bat"):
        monkeypatch.setattr(claude.shutil, "which", lambda command, path=None, shim=shim: shim)
        with pytest.raises(ValueError, match="shim"):
            engine("claude").argv(["Read"], 1)
        result = engine("claude").run("p", "work", ["Read"])
        assert refused(proc, result) and shim in result.error
    monkeypatch.setattr(claude.shutil, "which", lambda command, path=None: ready)
    assert engine("claude").argv(["Read"], 1)[0] == ready


# ---------------------------------------------------------------- running
def test_each_call_gets_its_own_config_dir(ready, popen):
    proc = popen(FakeProc(OK))
    e = engine(ready)
    assert e.run("p", "work", ["Read"]).ok and e.run("p", "work", ["Read"]).ok
    dirs = [Path(kwargs["env"]["CLAUDE_CONFIG_DIR"]) for _, kwargs in proc.calls]
    assert dirs[0] != dirs[1] and all(d.name.startswith("ontofactory-claude-") and not d.exists() for d in dirs)
    held = []  # a file the call left open: removing the folder fails on Windows, and the call still returns
    proc.on_launch = lambda env: held.append(open(Path(env["CLAUDE_CONFIG_DIR"]) / "held.txt", "w"))
    try:
        assert e.run("p", "work", ["Read"]).ok
    finally:
        for f in held:
            f.close()


def test_timeout_kills_the_tree_and_keeps_partial_events_and_any_full_counts(ready, popen, monkeypatch):
    killed = []
    monkeypatch.setattr(claude.subprocess, "run",
                        lambda argv, **kw: killed.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    for data, complete in ((OK, True), (fixture("partial"), False)):
        proc = popen(FakeProc(data, returncode=1, hang=True))
        result = engine(ready, timeout_s=5).run("p", "work", CODE_TOOLS)
        assert killed[-1] == [claude.TASKKILL, "/T", "/F", "/PID", "4242"] and proc.waits[0] == 5
        assert result.events == data and not result.ok and result.error.startswith("timed out after 5s")
        assert counted(result) is complete and result.usage == (R1_TOKENS if complete else {})


def stray_and_kills(monkeypatch, listings):
    """processes() answers with each listing in turn; returns the list taskkill's argv lists go to."""
    listed = iter(listings)
    monkeypatch.setattr(claude, "processes", lambda: next(listed))
    killed = []
    monkeypatch.setattr(claude.subprocess, "run",
                        lambda argv, **kw: killed.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    return killed


def test_survivors_after_a_call_are_killed_and_block_the_next_call(ready, popen, monkeypatch, tmp_path):
    """Processes started during a call whose command line names its folder are killed after it and reported; one
    that outlives taskkill refuses the next call until a new process list shows it gone. Older processes (an editor
    on the folder, the factory itself) and processes naming other folders are left alone."""
    work, later = tmp_path / "clone", int(time.time()) + 60
    stray = (31, later, f'"C:\\Python\\python.exe" "{work}\\tests\\server.py"')
    first = [stray, (32, 0, f"code.exe {work}"), (33, later, "notepad.exe C:\\notes.txt")]
    killed = stray_and_kills(monkeypatch, [first, [], [stray], [stray], [stray], [], []])
    proc = popen(FakeProc(OK))
    e = engine(ready)
    result = e.run("p", str(work), CODE_TOOLS)
    assert result.ok and result.survivors == [f"31 {stray[2]}"]
    assert killed == [[claude.TASKKILL, "/T", "/F", "/PID", "31"]]
    result = e.run("p", str(work), CODE_TOOLS)  # this time the process outlives taskkill
    assert result.survivors == [f"31 {stray[2]}"] and len(proc.calls) == 2
    result = e.run("p", str(work), CODE_TOOLS)  # refused while the process list still shows it: no third launch
    assert len(proc.calls) == 2 and result.ok is False and result.events is None and "31" in result.error
    result = e.run("p", str(work), CODE_TOOLS)  # gone now: the block clears
    assert result.ok and len(proc.calls) == 3 and e.left == []


def test_a_new_engine_is_refused_while_a_process_an_earlier_one_left_still_runs(ready, popen, monkeypatch, tmp_path):
    """Each driver run builds its own engine, so what a call left goes to LEFT_FILE as well; a later engine reads it,
    refuses while the process list still shows that pid with that creation time, and starts once it is gone. A pid
    that came back with another creation time is another process."""
    work, later = tmp_path / "clone", int(time.time()) + 60
    stray = (31, later, f'"C:\\Python\\python.exe" "{work}\\tests\\server.py"')
    reused = (31, later + 5, "another.exe")
    stray_and_kills(monkeypatch, [[stray], [stray], [stray], [reused], []])
    proc = popen(FakeProc(OK))
    assert engine(ready).run("p", str(work), CODE_TOOLS).survivors == [f"31 {stray[2]}"]
    assert json.loads(claude.LEFT_FILE.read_text(encoding="utf-8")) == [list(stray)]
    later_engine = engine(ready)  # a new factory process
    result = later_engine.run("p", str(work), CODE_TOOLS)
    assert result.ok is False and result.events is None and "31" in result.error and len(proc.calls) == 1
    result = later_engine.run("p", str(work), CODE_TOOLS)
    assert result.ok and len(proc.calls) == 2 and not claude.LEFT_FILE.exists()


def test_a_call_that_outlives_every_kill_blocks_the_next_call(ready, popen, monkeypatch):
    """Claude Code's own command line never names the folder, so a claude.exe that taskkill and TerminateProcess could
    not end is kept by its pid."""
    later = int(time.time()) + 60
    child = (4242, later, '"C:\\tools\\claude.exe" -p --output-format stream-json')
    killed = stray_and_kills(monkeypatch, [[], [child], [child], [], []])
    proc = popen(FakeProc(OK, stuck=True))
    e = engine(ready, timeout_s=5)
    result = e.run("p", "work", CODE_TOOLS)
    assert killed == [[claude.TASKKILL, "/T", "/F", "/PID", "4242"]] and result.error.startswith("timed out after 5s")
    assert result.survivors == [f"4242 {child[2]}"] and e.left == [child]
    assert "4242" in e.run("p", "work", CODE_TOOLS).error and len(proc.calls) == 1
    proc.stuck = False
    assert e.run("p", "work", CODE_TOOLS).ok and len(proc.calls) == 2


def test_a_process_list_that_cannot_be_read_is_reported_and_blocks_the_next_call(ready, popen, monkeypatch):
    """A list that cannot be read never reads as no process left: the call reports it, and the next call waits for
    a list that can be read."""
    stray_and_kills(monkeypatch, [None, None, [], []])
    proc = popen(FakeProc(OK))
    e = engine(ready)
    result = e.run("p", "work", CODE_TOOLS)
    assert result.ok and result.survivors == ["the process list could not be read after the call"]
    result = e.run("p", "work", CODE_TOOLS)
    assert result.ok is False and "could not be read" in result.error and len(proc.calls) == 1
    assert e.run("p", "work", CODE_TOOLS).ok and len(proc.calls) == 2


def test_processes_is_none_when_windows_cannot_list_them(monkeypatch):
    """PowerShell from System32 by its full path, never a powershell.exe in the working folder; a failed, empty or
    timed-out listing is None."""
    if os.name != "nt":
        assert claude.processes() == []
        return
    seen = []

    def listing(answer):
        def run(argv, **kw):
            seen.append(argv[0])
            if isinstance(answer, Exception):
                raise answer
            return subprocess.CompletedProcess(argv, *answer)
        return run

    for answer in ((1, "", "WMI error"), (0, "", ""), subprocess.TimeoutExpired("powershell", 120), OSError("gone")):
        monkeypatch.setattr(claude.subprocess, "run", listing(answer))
        assert claude.processes() is None
    monkeypatch.setattr(claude.subprocess, "run", listing((0, "8\t1796000000\tC:\\Windows\\a.exe x\n", "")))
    assert claude.processes() == [(8, 1796000000, "C:\\Windows\\a.exe x")]
    assert set(seen) == {claude.POWERSHELL} and Path(claude.POWERSHELL).is_absolute()


def test_az_found_in_the_working_folder_is_not_run(monkeypatch):
    """shutil.which searches the factory's working folder first unless NoDefaultCurrentDirectoryInExePath is set in
    the factory's own environment, so a relative answer is an az planted there: no tenant, and the call is refused."""
    ran = []
    monkeypatch.setattr(claude.shutil, "which", lambda name, path=None: ".\\az.CMD")
    monkeypatch.setattr(claude.subprocess, "run", lambda argv, **kw: ran.append(argv))
    assert claude.az_tenant({"PATH": "C:\\bin"}) is None and ran == []


# a stand-in for Claude Code: python running this code with the prompt on stdin
@pytest.fixture
def child(monkeypatch, ready):
    def install(code):
        argv = [sys.executable, "-c", code]
        monkeypatch.setattr(claude.ClaudeEngine, "argv", lambda self, *args: argv)
        monkeypatch.setattr(claude, "_binary_problem", lambda path: None)
    return install


@pytest.mark.skipif(os.name != "nt", reason="Windows writes a pipe synchronously; taskkill is Windows only")
def test_a_child_that_never_reads_its_stdin_is_still_killed_at_the_limit(child, tmp_path):
    """Popen.communicate on Windows writes stdin before its timed wait starts, so a prompt larger than the pipe
    buffer, sent to a child that never reads it, held the call until the child exited by itself."""
    child("import time; time.sleep(60)")
    started = time.monotonic()
    result = engine("claude", timeout_s=2).run("x" * 1_000_000, str(tmp_path), CODE_TOOLS)
    assert time.monotonic() - started < 20 and result.error.startswith("timed out after 2s")


def test_a_descendant_holding_stdout_open_does_not_hold_up_a_finished_call(child, monkeypatch, tmp_path):
    """A process the call started that inherits stdout keeps the pipe open after Claude Code exits: the call ends
    when Claude Code does, and keeps every byte it wrote, instead of waiting for an EOF that never comes."""
    monkeypatch.setattr(claude, "READ_GRACE_S", 2)
    pid_file = tmp_path / "grandchild.pid"
    child("import subprocess, sys; sys.stdin.buffer.read()\n"
          f"g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], stdout=sys.stdout, "
          f"stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
          f"open({str(pid_file)!r}, 'w').write(str(g.pid))\n"
          f"sys.stdout.buffer.write({OK!r}); sys.stdout.flush()")
    try:
        started = time.monotonic()
        result = engine("claude", timeout_s=30).run("p", str(tmp_path), CODE_TOOLS)
        assert time.monotonic() - started < 20
        assert result.ok and result.events == OK and counted(result)
    finally:
        with contextlib.suppress(OSError, ValueError):
            os.kill(int(pid_file.read_text()), 9)


# ---------------------------------------------------------------- reading the stream
def test_parse_stream_reads_version_model_tokens_cost_and_route():
    """R1's stdout as the gate reads it: CLI 2.1.295, model claude-opus-5, 4/9071/876/88 tokens, 0.0122305 USD, and
    credential source none, provider foundry, cost basis list."""
    # R1 as recorded, except the init line's cwd is now C:\work\clone; the recorded bytes hashed to aca4d993207b...
    assert hashlib.sha256(OK).hexdigest() == "bd0afafc4d1d17143df3941fa06648f5b440fc4fd94bffd7e0964346b8decfe1"
    result = parse_stream(OK, 0, "")
    assert (result.cli, result.model, result.usage, result.cost_usd) == ("2.1.295", MODEL, R1_TOKENS, 0.0122305)
    assert result.route == ("none", ("foundry",), ("list",))
    assert (result.ok, result.error, result.text, result.events) == (True, None, "OK", OK)
    assert result.session_id == "92ffb5bd-7ddf-41f4-991b-3c2768d27ca7" and counted(result)


def test_parse_stream_skips_synthetic_and_names_every_other_model():
    data = fixture("two_models")  # a <synthetic> notice, then claude-opus-5 and claude-haiku-4-5
    assert b'"model":"<synthetic>"' in data
    result = parse_stream(data, 0, "")
    assert result.model == "claude-haiku-4-5,claude-opus-5"  # no single-model pin can equal it
    assert result.usage == {"input": 14, "cache_read": 9071, "cache_write": 1076, "output": 118}
    assert result.cost_usd == 0.0125805 and counted(result)
    unreachable = fixture("unreachable")  # R2: only Claude Code's own <synthetic> message
    # R2 as recorded, except the init line's cwd is now C:\work\clone; the recorded bytes hashed to 182cb0386503...
    assert hashlib.sha256(unreachable).hexdigest() == "6a92e6852fef4f75b1238b67880afa22dcca0cb947480c600199261837328e58"
    assert parse_stream(unreachable, 1, "").model is None


def test_parse_stream_keeps_the_record_before_a_crash_result():
    result = parse_stream(fixture("crash_after_result"), 1, "")
    assert (result.usage, result.cost_usd) == (R1_TOKENS, 0.0122305) and counted(result)
    assert not result.ok and "error_during_execution" in result.error and "the process was killed" in result.error


def drop_output(event):
    del event["modelUsage"][MODEL]["outputTokens"]


def float_input(event):
    event["modelUsage"][MODEL]["inputTokens"] = 4.0


def no_usage(event):
    event["modelUsage"] = {}


@pytest.mark.parametrize("data", [with_result(drop_output), with_result(float_input), with_result(no_usage),
                                  fixture("zeroed"), fixture("partial"), fixture("unreachable")],
                         ids=["missing field", "float count", "empty modelUsage", "zeroed record keeping its key",
                              "no result event", "R2 connection failure"])
def test_parse_stream_has_no_usage_without_a_complete_record(data):
    result = parse_stream(data, 0, "")
    assert (result.usage, result.cost_usd) == ({}, None) and not counted(result)


def test_parse_stream_splits_on_lf_only():
    data = fixture("separators")  # U+2028 and U+0085 in result text, two records, a cut-off last line
    assert len(data.decode("utf-8").splitlines()) > data.count(b"\n")
    result = parse_stream(data, 0, "")
    assert result.usage == {"input": 6, "cache_read": 9500, "cache_write": 900, "output": 120}
    assert result.cost_usd == 0.01395 and result.text == "RESULT: done" + chr(0x2028) and counted(result)


def test_parse_stream_reads_a_token_failure_as_a_failed_call():
    data = fixture("token_failure")  # A1: az could not sign in, no request reached Foundry
    # A1 as recorded, except the init line's cwd is now C:\work\clone; the recorded bytes hashed to c6892839d7b0...
    assert hashlib.sha256(data).hexdigest() == "e27114dbfed7aab3aa45a7e541ff586bc9c2a1329c58ef04b39717e2e50f826e"
    result = parse_stream(data, 1, "")
    assert (result.cli, result.model, result.usage, result.cost_usd, result.ok) == ("2.1.295", None, {}, None, False)
    assert "terminal_reason api_error" in result.error and "az login" in result.error and not counted(result)


@pytest.mark.parametrize("data, code, said", [
    (fixture("max_turns"), 0, "error_max_turns"),  # is_error false: only the subtype says it stopped
    (with_result(lambda e: e.update(terminal_reason="api_error")), 0, "terminal_reason api_error"),
    (with_result(lambda e: e.update(stop_reason="refusal")), 0, "stop_reason refusal"),
    (with_result(lambda e: e.update(is_error=True)), 0, "is_error true"),
    (OK, 1, "exit 1"),
], ids=["turn cap", "success with api_error", "refusal", "is_error", "exit code"])
def test_ok_needs_success_completed_and_no_error(data, code, said):
    result = parse_stream(data, code, "stderr tail")
    assert not result.ok and said in result.error and "stderr tail" in result.error
    assert (result.usage, result.cost_usd) == (R1_TOKENS, 0.0122305) and counted(result)  # the counts are kept


# ---------------------------------------------------------------- prompt templates
def test_render_prompt_fills_known_keys_and_keeps_unknown_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(claude, "PROMPTS", tmp_path)
    (tmp_path / "t.md").write_text("Item {item_id}: {issue_title}\nLeft alone: {not_given}\n", encoding="utf-8")
    out = render_prompt("t", item_id="LFS-1", issue_title="Body has {braces} and {item_id}", unused="x")
    assert out == "Item LFS-1: Body has {braces} and {item_id}\nLeft alone: {not_given}\n"


WORDS = {"entities_word"}  # the adapter's words fill these (SPEC section 5.5)
TEMPLATE_FIELDS = {
    "plan": {"item_id", "issue_title", "issue_body", "ontology_brief", "impact", "repo_conventions", *WORDS,
             "entity_word", "metadata_files", "framework_imports", "framework", "framework_names", "guard_forms",
             "glue_forms", "boundaries", "worked_example"},
    "plan_test": {"item_id", "issue_title", "issue_body", "ontology_brief", "impact", "repo_conventions", *WORDS,
                  "entity_word"},
    "review_intent": {"item_id", "issue_title", "issue_body", "ontology_brief", "boundary_kinds"},
    "review_overpromise": {"item_id", "issue_title", "ontology_brief", "impact", *WORDS},
    "implement": {"item_id", "issue_title", "ontology_brief", "impact", "repo_conventions", *WORDS,
                  "framework_imports", "framework", "test_site", "test_command"},
    "implement_test": {"item_id", "issue_title", "ontology_brief", "impact", "repo_conventions", *WORDS,
                       "test_command"},
    "fix": {"item_id", "counterexamples", "surviving_mutants", "failing_tests", "fail_to_pass", "check_findings",
            "repo_conventions", "impact", *WORDS, "copy_rule", "test_site", "test_command"},
    "plan_checks": {"item_id", "issue_title", "checks", "ontology_brief", "impact", "repo_conventions", *WORDS},
    "review_check": {"item_id", "path", "frozen", "changed"},
    "review_diff": {"item_id", "issue_title", "diff", "spec_dir"},  # no ontology_brief: the item's diff alone (#59)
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
    plan.md's prose example into all nine of its guards. Every guards value the template shows, in the Frappe words and
    in the neutral words, is one such id, and the rule names the accepted forms and sends prose to assumes."""
    from ontofactory.adapters.frappe import ADAPTER
    from ontofactory.ontology import NEUTRAL_WORDS

    for words, forms in ((ADAPTER.words, ("DocType.event", "DocType.fieldname")),
                         (NEUTRAL_WORDS, ("Entity.event", "Entity.fieldname"))):
        text = render_prompt("plan", **words)
        guards = re.findall(r'guards="([^"]*)"', text)
        assert len(guards) >= 2 and all(GUARD_ID.fullmatch(g) for g in guards), guards
        assert "Stock Entry.before_submit" in guards
        rule = next(line for line in text.splitlines() if "`guards`" in line)
        assert all(form in rule for form in (*forms, "`assumes`"))
    assert 'assumes="hooks.py doc_events runs ' in render_prompt("plan", **ADAPTER.words)


def test_the_django_plan_teaches_model_guards_r_guard_can_resolve():
    """With the Django words the worked example guards a function and a model event, app.Model.event, both ids
    R-GUARD resolves, and the rule names the Django forms."""
    from ontofactory.adapters import available

    text = render_prompt("plan", **available()["django"].words)
    guards = re.findall(r'guards="([^"]*)"', text)
    assert guards == ["stock.auth.user_roles", "stock.StockAdjustment.pre_save"]
    assert all(GUARD_ID.fullmatch(g) for g in guards)
    rule = next(line for line in text.splitlines() if "`guards`" in line)
    assert all(form in rule for form in ("app.Model.event", "app.Model.fieldname", "`assumes`"))
    assert "Django installed" in text and "{" + "framework}" not in text


def test_the_glue_and_the_framework_behaviour_it_relies_on_come_from_the_words():
    """plan.md names the forms the glue takes and its trusted boundaries, and review_intent.md the framework behaviour
    a trusted entry must name, through the words: the Frappe words keep the text they replaced, and neither the Django
    nor the neutral words name hooks.py, docstatus, whitelisted methods or submit and cancel."""
    from ontofactory.adapters import available
    from ontofactory.ontology import NEUTRAL_WORDS

    frappe = available()["frappe"].words
    plan = render_prompt("plan", **frappe)
    assert "- The glue (hook handler, controller method or whitelisted method) reads the document and the session," \
        in plan
    assert ("trusted boundary: hook wiring in hooks.py, document fields and their values, database reads, the session "
            "user's roles, permission checks, docstatus changes, validation errors that block a save or submit, and "
            "every unit conversion the glue performs.") in plan
    assert ("framework behaviour (hook wiring, document fields, roles, permissions, database reads, submit and cancel) "
            "that no trusted entry names") in render_prompt("review_intent", **frappe)
    for words in (available()["django"].words, NEUTRAL_WORDS):
        for name in ("plan", "review_intent"):
            text = render_prompt(name, **words)
            assert not re.search(r"hooks\.py|docstatus|whitelisted|submit and cancel|save or submit", text), name
            assert "{" + "glue_forms}" not in text and "{" + "boundar" not in text, name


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


def test_importing_the_factory_turns_off_the_working_folder_search(monkeypatch, tmp_path):
    """Windows' CreateProcess and shutil.which look in the working folder before PATH, so a git.exe in the folder the
    factory ran from started for every bare "git" (2026-12-06 review). Importing ontofactory sets
    NoDefaultCurrentDirectoryInExePath, which turns that search off for the whole process."""
    import importlib
    import shutil

    import ontofactory

    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    importlib.reload(ontofactory)
    assert "NoDefaultCurrentDirectoryInExePath" in os.environ
    if os.name == "nt":  # the planted program is Windows' hostname.exe, named git.exe
        shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "hostname.exe", tmp_path / "git.exe")
        monkeypatch.chdir(tmp_path)
        assert subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.startswith("git version")
