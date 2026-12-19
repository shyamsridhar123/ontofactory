"""Headless Claude Code adapter: one `claude -p` run per stage on Microsoft Foundry, read from its stream-json events.

The route (scratch/engine-claude-design.md, revision 4): Claude Code 2.1.295 reaches the Foundry deployment that the
model names on the resource ANTHROPIC_FOUNDRY_RESOURCE names, with CLAUDE_CODE_USE_FOUNDRY=1 and no credential
variable, so it signs in through the Azure identity chain, which AZURE_TOKEN_CREDENTIALS=dev limits to the operator's
az login. argv() and engine_env() build what scratch/gate-v2-evidence/probe_foundry.py built for every recorded call:
stream-json on stdout, manual permission mode with prompts off, --restricted and --safe-mode, only the tools the
stage names, git, gh, docker, curl and wget denied, a 10 US dollar cap per call, and an allowlisted environment.

The prompt goes on stdin as UTF-8 bytes, never in argv: Windows caps a command line at 32,767 characters, and the
prompt holds issue text, which should never pass through command-line parsing. It is written from a thread of its own,
and stdout and stderr are read as they arrive, because Windows writes a pipe synchronously and a process the call
started can hold a pipe open after Claude Code exits: the time limit holds while stdin is written, and a call ends when
Claude Code does, keeping what it wrote.

A call starts nothing, and returns ok False with no events, while a credential, host or gateway variable is set in
the factory's environment, the resource is missing or is not a bare resource name, there is no tenant to check az
against, the binary's sha256 is not the pinned build's, managed settings would reach the call, az's default account
is in another tenant, or a process an earlier call left, in this factory process or an earlier one (LEFT_FILE), is
still running or cannot be checked because the process list cannot be read.

In cell mode (ClaudeEngine(cell=True); docs/DESIGN.md, "The agent cell") the same argv runs in a Linux container: the
linux-x64 build of 2.1.295 in the cell image, one container per call (cell_argv) on a Docker network whose one other
container is the model gateway (cell/gateway.py), the only route out. The container's environment is built from
nothing and holds no credential (cell_env): Claude Code takes the gateway as its Foundry endpoint with its own sign-in
off, and the gateway adds an Entra token that the engine gets from az and writes for it only while the call runs
(write_token). The refusals on the factory's environment, the resource and the tenant stay. Managed settings and the
process checks give way to the cell's own: a container an earlier call left refuses the call, the gateway must come
up, and the time limit removes the container by name, since killing the docker CLI would leave it running.

parse_stream reads stdout as mission gate version 2 reads it (claude_events): lines split on LF only, the CLI version
from the init event, the model ids from every assistant event except Claude Code's own <synthetic> one and from every
result's modelUsage keys, and the counts and cost of the last accounting record, a result whose modelUsage gives a
model a count above 0. events keeps stdout as bytes, as it arrived, for the factory log.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

PROMPTS = Path(__file__).parent / "prompts"
CLAUDE_SHA256 = "a30012741c3d0b55e2a6c252dab3781134b75be95896ae89d40a93e10f83bcd6"  # the pinned 2.1.295 claude.exe
DENY = ("Bash(git:*)", "Bash(gh:*)", "Bash(docker:*)", "Bash(curl:*)", "Bash(wget:*)")  # before allow rules (P4)
MAX_BUDGET_USD = "10"  # Claude Code's own list-price estimate; a capped call ends error_max_budget_usd, counted
SETTINGS = '{"permissions":{"blockReadsOutsideWorkingDirectories":true}}'
KEEP = frozenset({"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "HOME", "USERPROFILE",
                  "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
                  "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "SYSTEMDRIVE", "USERNAME",
                  "USERDOMAIN", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS"})
FIXED = {
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",  # one turn, one result event, no idle wait after it
    "CLAUDE_CODE_NO_MODEL_FALLBACK": "1",  # a fallback to another model raises instead of switching
    "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",  # also stops feature-flag fetching; --permission-mode pins the mode
    "DISABLE_AUTOUPDATER": "1",
    "BASH_DEFAULT_TIMEOUT_MS": "600000",  # 2.1.295 defaults to 120000 and caps at 600000
    "CLAUDE_CODE_GIT_BASH_PATH": "C:\\Program Files\\Git\\bin\\bash.exe",
    "AZURE_TOKEN_CREDENTIALS": "dev",  # Azure CLI, Azure PowerShell and Azure Developer CLI only, no managed identity
    "NoDefaultCurrentDirectoryInExePath": "1",  # cmd.exe does not search the working folder for bare names
}
MODEL_VARS = ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
              "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")
# a token or key in place of Entra, a gateway that authenticates for it, or another host: none shows in the events
REFUSED = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_FOUNDRY_API_KEY",
           "ANTHROPIC_FOUNDRY_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_FOUNDRY_BASE_URL", "CLAUDE_CODE_SKIP_FOUNDRY_AUTH")
RESOURCE_ENV = "ANTHROPIC_FOUNDRY_RESOURCE"  # the resource when ClaudeEngine gets none (protocol.md foundry_resource)
TENANT_ENV = "ONTOFACTORY_ENGINE_TENANT"  # the tenant az must be in when ClaudeEngine gets none (protocol.md azure_tenant)
RESOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}[A-Za-z0-9]")  # a bare Foundry resource name, as 2.1.295 wants
POLICY_KEY = "SOFTWARE\\Policies\\ClaudeCode"  # under HKLM and HKCU
POLICY_DIRS = ("C:\\Program Files\\ClaudeCode", "C:\\ProgramData\\ClaudeCode")
TOKENS = {"input": "inputTokens", "cache_read": "cacheReadInputTokens", "cache_write": "cacheCreationInputTokens",
          "output": "outputTokens"}  # the factory log's token kinds and the modelUsage fields they sum
SYNTHETIC = "<synthetic>"  # the model id Claude Code writes on a message it made itself, such as an API error notice
SYSTEM32 = Path(os.environ.get("SYSTEMROOT", "C:\\Windows")) / "System32"  # by full path, never a copy in the cwd
POWERSHELL = str(SYSTEM32 / "WindowsPowerShell" / "v1.0" / "powershell.exe")
TASKKILL = str(SYSTEM32 / "taskkill.exe")
LEFT_FILE = Path(tempfile.gettempdir()) / "ontofactory-claude-left.json"  # what calls left running, for later processes
READ_GRACE_S = 10.0  # how long output may trail Claude Code's exit: a process it started can hold a pipe for good
UNLISTED = (-1, -1, "the process list could not be read after the call")  # waits for a list that can be read
CELL = Path(__file__).parent / "cell"  # the cell image's Dockerfile, the gateway and its compose file
CELL_IMAGE = "ontofactory-cell:2.1.295"
CHECK_IMAGE = "ontofactory-check:1"  # the prove cell: Python 3.12, pytest and hypothesis, no Claude Code
PACKAGE = Path(__file__).resolve().parents[1]  # the ontofactory package, read-only in the prove cell
CELL_CLAUDE = "/usr/local/bin/claude"
CLAUDE_LINUX_SHA256 = "4503bfe11a6c7fcc1e0b39b5e0d347c04248f750b03b0977b3ad6b531fe6f358"  # 2.1.295 linux-x64, per its manifest
CELL_NETWORK = "ontofactory-cell-internal"  # internal: no route out, and the gateway is the one other container on it
CELL_PREFIX = "ontofactory-cell-call-"  # every agent container's name starts so; one that is left refuses the next call
GATEWAY_URL = "http://gateway:8080/anthropic"
CELL_PATH = "/usr/local/bin:/usr/bin:/bin"
HOST_ONLY = ("CLAUDE_CODE_GIT_BASH_PATH", "AZURE_TOKEN_CREDENTIALS", "NoDefaultCurrentDirectoryInExePath")  # not in a cell
CELL_HOME = Path.home() / ".ontofactory" / "cell"
CELL_SECRET = CELL_HOME / "secret" / "token"  # the gateway's token, there only while a call runs
CELL_LOG = CELL_HOME / "log"  # the gateway's gateway.jsonl
GATEWAY_LOG = CELL_LOG / "gateway.jsonl"  # its meter: the runner counts it toward [engine] day_cap_usd
TOKEN_RESOURCE = "https://cognitiveservices.azure.com"
TOKEN_REFRESH_S = 240  # az hands back a new token once the cached one has under 5 minutes left
# sh -c PREAMBLE <sha256> <binary> <args>: a rebuilt image with another build of Claude Code refuses to run
PREAMBLE = ('echo "$0  $1" | sha256sum --check --status - || '
            '{ echo "refusing to start: $1 is not the pinned build (sha256 $0)" >&2; exit 97; }; exec "$@"')


@dataclass
class EngineResult:
    text: str
    usage: dict  # the four token kinds of the last accounting record, {} unless every model gave all four
    cost_usd: float | None  # that record's total_cost_usd, Claude Code's estimate from its bundled price table
    duration_s: float
    session_id: str | None
    ok: bool
    error: str | None = None
    model: str | None = None  # the model ids the events report, sorted and comma-joined
    cli: str | None = None  # claude_code_version of the init event
    events: bytes | None = None  # stdout as it arrived, kept by the factory log
    route: tuple | None = None  # (apiKeySource, providers, cost bases) as the gate reads them
    env_sha256: str | None = None  # sha256 of the child's sorted variable names, LF-joined
    foundry_resource: str | None = None  # the resource the child got
    azure_tenant: str | None = None  # the tenant az's default account was in just before the call
    survivors: list[str] = field(default_factory=list)  # "<pid> <command line>" killed or still running after it


class _KeepUnknown(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_prompt(template_name: str, **values: object) -> str:
    """Fill prompts/<template_name>.md. Placeholders with no value stay as written."""
    template = (PROMPTS / f"{template_name}.md").read_text(encoding="utf-8")
    return template.format_map(_KeepUnknown(values))


def resolve_command(command: str) -> str:
    """Absolute path of the claude executable. Refuses .cmd and .bat shims: cmd.exe would parse the arguments."""
    path = shutil.which(command) or command
    if Path(path).suffix.lower() in (".cmd", ".bat"):
        raise ValueError(f"refusing {path}: a .cmd or .bat shim would let cmd.exe parse the arguments")
    return path


def engine_env(env: Mapping[str, str], config_dir: str | Path, model: str, resource: str) -> dict[str, str]:
    """The child's environment: only the KEEP names from env, then the Foundry route, the fixed variables, a config
    folder and the model variables (probe_foundry.py child_env). No credential variable reaches it: 2.1.295 reads
    unprefixed variables that change counts, cost or retries, which a denylist would pass on."""
    out = {k: v for k, v in env.items() if k.upper() in KEEP}
    out.update(FIXED, CLAUDE_CODE_USE_FOUNDRY="1", ANTHROPIC_FOUNDRY_RESOURCE=resource,
               CLAUDE_CONFIG_DIR=str(config_dir), **dict.fromkeys(MODEL_VARS, model))
    return out


def env_sha256(env: Mapping[str, str]) -> str:
    return hashlib.sha256("\n".join(sorted(env)).encode("utf-8")).hexdigest()


def parse_stream(data: bytes, returncode: int, stderr: str) -> EngineResult:
    """The EngineResult of `claude -p --output-format stream-json --verbose` stdout, read as mission gate version 2's
    claude_events reads it. ok needs exit 0 and a last result event with subtype success, is_error false,
    terminal_reason completed or absent, and no refusal; usage and cost_usd stay {} and None unless the last
    accounting record gives every model an integer for all four token kinds (and a numeric cost)."""
    cli = session = source = last = record = None
    models, providers, bases, said = set(), set(), set(), ""
    for raw in data.split(b"\n"):  # result text can hold U+2028 or U+0085, which str.splitlines() also splits on
        try:
            event = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            cli = event.get("claude_code_version") or cli
            source = event.get("apiKeySource") or source
            session = event.get("session_id") or session
        elif kind == "assistant" and isinstance(event.get("message"), dict):
            message = event["message"]
            if isinstance(message.get("model"), str) and message["model"] and message["model"] != SYNTHETIC:
                models.add(message["model"])
            content = message.get("content") if isinstance(message.get("content"), list) else []
            said = "\n".join(c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)) or said
        elif kind == "result":
            last = event
            usage = event.get("modelUsage") if isinstance(event.get("modelUsage"), dict) else {}
            models.update(m for m in usage if m)
            rows = [u if isinstance(u, dict) else {} for u in usage.values()]
            if any(_whole(u.get(f)) and u[f] > 0 for u in rows for f in TOKENS.values()):
                record = (event, rows)  # zeroed totals, as a crash writes, are not a record: the one before stands
                providers.update(u.get("provider") for u in rows)
                bases.update(u.get("costBasis") for u in rows)
    usage, cost = {}, None
    if record and all(_whole(u.get(f)) for u in record[1] for f in TOKENS.values()):
        usage = {kind: sum(u[f] for u in record[1]) for kind, f in TOKENS.items()}
        cost = record[0].get("total_cost_usd") if _number(record[0].get("total_cost_usd")) else None
    ok = (returncode == 0 and last is not None and last.get("subtype") == "success" and last.get("is_error") is False
          and last.get("terminal_reason") in (None, "completed") and last.get("stop_reason") != "refusal")
    text = last.get("result") if last is not None and isinstance(last.get("result"), str) else said
    return EngineResult(text, usage, cost, 0.0, (last or {}).get("session_id") or session, ok,
                        None if ok else _error(last, returncode, stderr), ",".join(sorted(models)) or None, cli, data,
                        (source, tuple(sorted(map(str, providers))), tuple(sorted(map(str, bases)))))


def _error(last: dict | None, returncode: int, stderr: str) -> str:
    """Why a call is not ok: exit code, subtype, errors, is_error, terminal_reason, api_error_status, a refusal, the
    error text of an is_error result, or no result event; then the stderr tail."""
    parts = [f"exit {returncode}" if returncode else ""]
    if last is None:
        parts.append("no result event")
    else:
        errors = last.get("errors")
        parts += ["" if last.get("subtype") == "success" else str(last.get("subtype")),
                  *(map(str, errors) if isinstance(errors, list) else [str(errors or "")]),
                  "" if last.get("is_error") is False else f"is_error {json.dumps(last.get('is_error'))}",
                  "" if last.get("terminal_reason") in (None, "completed") else f"terminal_reason {last['terminal_reason']}",
                  "" if last.get("api_error_status") is None else f"api_error_status {last['api_error_status']}",
                  "stop_reason refusal" if last.get("stop_reason") == "refusal" else "",
                  last["result"] if last.get("is_error") and isinstance(last.get("result"), str) else ""]
    return _join(*parts, stderr)


def _campaign_key(checkout):
    return hashlib.sha256(os.fsencode(os.path.normcase(Path(checkout).resolve()))).hexdigest()


def provision_opus_budget(checkout, usd: int) -> str:
    """Operator only. Provision once, outside the checkout. Never invoked by a runner or a retry."""
    from .cell import gateway
    from ..lifecycle.bend_state import _directory

    root = Path(checkout).resolve(strict=True)
    if not (root / ".git").exists() or CELL_HOME.resolve().is_relative_to(root):
        raise ValueError("campaign requires a distinct checkout and private operator state")
    if type(usd) is not int or not 1 <= usd <= 20:
        raise ValueError("campaign requires 1 to 20 whole USD")
    key = _campaign_key(root)
    _directory(CELL_HOME, create=True, private=True)
    _directory(CELL_LOG, create=True, private=True)
    # Keep the binding separate: even removal of the whole log directory must stop the next call.
    with (CELL_HOME / f"opus-{key}.limit").open("x", encoding="ascii") as f:
        f.write(str(usd))
        f.flush()
        os.fsync(f.fileno())
    gateway.OpusBudget(CELL_LOG, key).create(usd)
    return key


def _opus_campaign(cwd, engine):
    from .cell import gateway

    key = _campaign_key(cwd)
    budget = gateway.OpusBudget(CELL_LOG, key)
    try:
        limit = int((CELL_HOME / f"opus-{key}.limit").read_text(encoding="ascii"))
    except FileNotFoundError:
        try:
            budget.path.lstat()
        except FileNotFoundError:
            return None
        raise ValueError("missing campaign binding") from None
    if (not engine.cell or engine.model != gateway.OPUS or engine.usd_per_mtok != gateway.OPUS_RATES
            or not 1 <= limit <= 20 or budget.balance()[0] != limit * 1_000_000):
        raise ValueError("campaign requires the selected Opus cell, prices and original budget")
    return limit, key


class ClaudeEngine:
    def __init__(self, command: str = "claude", model: str | None = None, max_turns: int = 60, timeout_s: float = 3600,
                 foundry_resource: str | None = None, azure_tenant: str | None = None, cell: bool = False,
                 day_cap_usd: float = 0.0, usd_per_mtok: Sequence[float] = ()) -> None:
        self.command = command
        self.model = model
        self.max_turns = max_turns
        self.timeout_s = timeout_s
        self.foundry_resource = foundry_resource  # else ANTHROPIC_FOUNDRY_RESOURCE of the factory's environment
        self.azure_tenant = azure_tenant  # else ONTOFACTORY_ENGINE_TENANT of the factory's environment
        self.cell = cell  # each call in the agent cell, a container with no credential and no route out but the gateway
        # the cell's gateway meters each reply at these prices and refuses once the UTC day's metered cost reaches the
        # day cap plus one call's budget: a call that started under the cap may finish, and nothing more gets through
        self.day_cap_usd, self.usd_per_mtok = day_cap_usd, tuple(usd_per_mtok)
        self.left: list[tuple[int, int, str]] = []  # (pid, creation time, command line) left running: calls wait

    def argv(self, allowed_tools: Sequence[str], max_turns: int | None = None, binary: str | None = None) -> list[str]:
        """probe_foundry.py argv() for these tools: --tools carries their base names, --allowedTools the rules. binary,
        else the resolved command, comes first."""
        if not self.model:
            raise ValueError("ClaudeEngine needs a model: on Microsoft Foundry it names the deployment")
        names = ",".join(dict.fromkeys(tool.split("(", 1)[0] for tool in allowed_tools))
        return [binary or resolve_command(self.command), "-p", "--output-format", "stream-json", "--verbose",
                "--permission-mode", "manual", "--permission-prompts", "none",
                "--max-turns", str(self.max_turns if max_turns is None else max_turns),
                "--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence",
                "--settings", SETTINGS, "--tools", names, "--allowedTools", ",".join(allowed_tools),
                "--disallowedTools", ",".join(DENY), "--max-budget-usd", MAX_BUDGET_USD, "--model", self.model]

    def run(self, prompt: str, cwd: str | Path, allowed_tools: Sequence[str], *, max_turns: int | None = None,
            timeout: float | None = None) -> EngineResult:
        """One headless session in cwd, in a fresh CLAUDE_CONFIG_DIR. On the time limit the process tree is killed and
        what stdout held is kept: a call killed after an accounting record still counts. Processes started during the
        call whose command line names cwd are killed after it. A refused call starts nothing (see the module doc). In
        cell mode the session runs in the agent cell instead (_run_cell)."""
        start = time.monotonic()
        limit = self.timeout_s if timeout is None else timeout
        resource = self.foundry_resource or os.environ.get(RESOURCE_ENV, "")
        tenant = (self.azure_tenant or os.environ.get(TENANT_ENV, "")).strip()
        from .cell.gateway import Refused
        try:
            campaign = _opus_campaign(cwd, self)
        except (OSError, ValueError, Refused):
            return _refused(start, "refusing to start: campaign binding, budget, model or cell unavailable")
        reason = self._refusal(resource, tenant)
        if not reason:
            try:
                argv = self.argv(allowed_tools, max_turns, CELL_CLAUDE) if self.cell else self.argv(allowed_tools,
                                                                                                    max_turns)
                reason = None if self.cell else _binary_problem(argv[0])
            except ValueError as exc:
                reason = str(exc)
        if not reason and not self.cell and (policy := managed_settings()):
            reason = f"refusing to start: managed settings would reach the call ({', '.join(policy)})"
        if reason:
            return _refused(start, reason)
        if self.cell:
            return self._run_cell(start, prompt, cwd, argv, resource, tenant, limit, campaign)
        with tempfile.TemporaryDirectory(prefix="ontofactory-claude-", ignore_cleanup_errors=True) as config:
            env = engine_env(os.environ, config, self.model, resource)
            found = az_tenant(env)
            if (found or "").lower() != tenant.lower():
                return _refused(start, _wrong_tenant(found, tenant))
            begun = time.time()
            try:
                proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
            except OSError as exc:
                return _refused(start, f"could not start {argv[0]!r}: {exc}")
            result = _call(proc, prompt, limit, lambda: _kill(proc.pid))
        result.duration_s, result.env_sha256 = time.monotonic() - start, env_sha256(env)
        result.foundry_resource, result.azure_tenant = resource, found
        result.survivors = self._reap(str(cwd), begun, proc.pid if proc.poll() is None else None)
        return result

    def _run_cell(self, start: float, prompt: str, cwd: str | Path, argv: list[str], resource: str, tenant: str,
                  limit: float, campaign=None) -> EngineResult:
        """One call in the agent cell: az's tenant checked with the factory's own KEEP variables, the gateway up, its
        token written for as long as the container runs and rewritten every TOKEN_REFRESH_S, the container removed by
        name on the time limit, and any agent container still there after the call removed and reported. The
        container works on a copy of cwd (copy_checkout), ends itself a minute after the time limit, so one that
        outlives a killed factory ends too, and only once no agent container is left does bring_back copy its changes
        into cwd. A path bring_back refuses fails the call."""
        host = host_env()
        found = az_tenant(host)
        if (found or "").lower() != tenant.lower():
            return _refused(start, _wrong_tenant(found, tenant))
        budget = self.day_cap_usd + float(MAX_BUDGET_USD) if self.day_cap_usd else 0.0
        options = (campaign[0], self.usd_per_mtok, campaign[1]) if campaign else (budget, self.usd_per_mtok)
        if error := cell_up(resource, self.model, *options):
            return _refused(start, f"refusing to start: the cell's gateway is not up: {error}")
        docker = docker_cli()
        if not docker:
            return _refused(start, "refusing to start: no docker CLI at an absolute path on PATH")
        name, env = CELL_PREFIX + os.urandom(6).hex(), cell_env(self.model)
        work = Path(tempfile.mkdtemp(prefix="ontofactory-cell-work-"))
        try:
            stop, refresher = threading.Event(), None
            try:
                if error := write_token(CELL_SECRET, host):
                    return _refused(start, f"refusing to start: no token for the gateway: {error}")
                try:
                    before = copy_checkout(cwd, work)
                except OSError as exc:
                    return _refused(start, f"refusing to start: the checkout could not be copied for the cell: {exc}")
                refresher = threading.Thread(target=_refresh, args=(stop, host), daemon=True)
                refresher.start()
                command = ["timeout", "-s", "KILL", str(int(limit) + 60), "sh", "-c", PREAMBLE, CLAUDE_LINUX_SHA256,
                           *argv]
                try:  # from the docker CLI's own folder: the agent writes cwd, where it could plant a DLL
                    proc = subprocess.Popen([docker, *cell_argv(name, work, env, command)[1:]],
                                            cwd=os.path.dirname(docker), env=host, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                except OSError as exc:
                    return _refused(start, f"could not start {docker!r}: {exc}")
                result = _call(proc, prompt, limit, lambda: _docker_kill(name))
            finally:
                stop.set()
                if refresher:
                    refresher.join()
                for path in (CELL_SECRET, CELL_SECRET.with_name(CELL_SECRET.name + ".part")):
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)
            result.duration_s, result.env_sha256 = time.monotonic() - start, env_sha256(env)
            result.foundry_resource, result.azure_tenant = resource, found
            left = cell_containers()
            for leftover in left or ():
                _docker_kill(leftover)
            unlisted = [] if left is not None else ["the cell's containers could not be listed after the call"]
            result.survivors = [f"container {leftover}" for leftover in left or ()] + unlisted
            try:
                refused = (bring_back(work, cwd, before) if left is not None
                           else ["all of them: a container may still write the copy"])
            except OSError as exc:
                refused = [f"all of them: {exc}"]
            if refused:
                result.ok = False
                result.error = _join(result.error or "", "the engine did not bring these changes from the cell's copy "
                                     f"into the checkout: {', '.join(refused)}")
            return result
        finally:
            remove_copy(work)

    def _refusal(self, resource: str, tenant: str) -> str | None:
        found = [name for name in REFUSED if os.environ.get(name)]
        if found:
            return (f"refusing to start: {', '.join(found)} is set in the factory's environment; the engine signs in "
                    "to Microsoft Foundry through az login only, with no key, token, gateway or other host")
        if not RESOURCE.fullmatch(resource):
            return (f"refusing to start: the Foundry resource {resource!r} (the engine's foundry_resource, else "
                    f"{RESOURCE_ENV}) is not a bare resource name of 2 to 64 letters, digits and hyphens")
        if not tenant:
            return (f"refusing to start: no tenant to check az's sign-in against; pass azure_tenant or set {TENANT_ENV} "
                    "to protocol.md's azure_tenant")
        if self.cell:
            if (containers := cell_containers()) is None:
                return "refusing to start: the cell's containers could not be listed to check what earlier calls left"
            return ("refusing to start: containers an earlier call left still exist: " + ", ".join(containers)
                    if containers else None)
        if (left := self._left_running()) is None:
            return "refusing to start: the process list could not be read to check what earlier calls left running"
        if left:
            return ("refusing to start: processes an earlier call left are still running: "
                    + "; ".join(f"{pid} {cmd}" for pid, _, cmd in left))
        return None

    def _left_running(self) -> list[tuple[int, int, str]] | None:
        """What earlier calls left, in this process (self.left) or an earlier one (LEFT_FILE), that still runs: an entry
        whose pid and creation time no longer appear together has ended. None when the process list cannot be read."""
        try:
            saved = [(pid, created, cmd) for pid, created, cmd in json.loads(LEFT_FILE.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError):  # no file, or not this list
            saved = []
        want = {(pid, created) for pid, created, _ in (*self.left, *saved)}
        if not want:
            return []
        listed = processes()
        return None if listed is None else self._keep([p for p in listed if (p[0], p[1]) in want])

    def _keep(self, left: list) -> list:
        """What later calls wait on, here and, through LEFT_FILE, in later factory processes."""
        self.left = left
        with contextlib.suppress(OSError):
            if left:
                LEFT_FILE.write_text(json.dumps(left), encoding="utf-8")
            else:
                LEFT_FILE.unlink(missing_ok=True)
        return left

    def _reap(self, cwd: str, begun: float, child: int | None = None) -> list[str]:
        """Kill each process started since `begun` whose command line names cwd (taskkill /T reaches only the tree it
        can see), then list again. What still runs, with the call's own process when no kill ended it (its command line
        never names cwd), is kept for later calls to wait on, and so is a list that could not be read. Returns what
        was found."""
        found = survivors(cwd, begun)
        for pid, _, _ in found or ():
            _kill(pid)
        listed = processes() if found or child is not None else []
        if found is None or listed is None:
            self._keep([*(found or ()), UNLISTED])
            return [f"{pid} {cmd}" for pid, _, cmd in found or ()] + [UNLISTED[2]]
        killed = {(pid, created) for pid, created, _ in found}
        left = self._keep([p for p in listed if (p[0], p[1]) in killed or p[0] == child])
        return [f"{pid} {cmd}" for pid, _, cmd in (*found, *(p for p in left if p[0] == child))]


def managed_settings() -> list[str]:
    """What would bring managed settings into every call (--restricted and --safe-mode keep them): a ClaudeCode policy
    key under HKLM or HKCU that holds any value or subkey, or a ClaudeCode policy folder."""
    found = [folder for folder in POLICY_DIRS if os.path.exists(folder)]
    try:
        import winreg
    except ImportError:  # not Windows: no policy keys to read
        return found
    for hive, name in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
        try:
            with winreg.OpenKey(hive, POLICY_KEY) as key:
                subkeys, values, _ = winreg.QueryInfoKey(key)
        except OSError:  # no such key
            continue
        if subkeys or values:
            found.append(f"{name}\\{POLICY_KEY}")
    return found


def az_tenant(env: Mapping[str, str]) -> str | None:
    """The tenant az's default account is in (`az account show --query tenantId -o tsv`), run with the child's
    environment from SystemRoot, as Claude Code runs az; None when az cannot say."""
    az = shutil.which("az", path=env.get("PATH"))
    if not az or not os.path.isabs(az):  # which() looks in the factory's own working folder first: an az planted there
        return None
    try:
        proc = subprocess.run([az, "account", "show", "--query", "tenantId", "-o", "tsv"], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=120, env=dict(env), cwd=env.get("SYSTEMROOT"))
    except (OSError, subprocess.SubprocessError):
        return None
    return (proc.stdout.strip() or None) if proc.returncode == 0 else None


def host_env(names: Sequence[str] = ()) -> dict[str, str]:
    """The factory's environment cut to the KEEP names: what the docker and az CLIs get on the host in cell mode. Each
    name in names that the environment sets is kept too. A repository's command adds the pass_env list of its section
    (command_env in lifecycle/runner.py)."""
    keep = KEEP.union(name.upper() for name in names)
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def cell_env(model: str) -> dict[str, str]:
    """The cell's environment, built from nothing, so none of the factory's variables reach the container: the fixed
    variables that mean something on Linux, a home and config folder on the container's /tmp, the model variables,
    and the gateway as the Foundry endpoint with Claude Code's own Azure sign-in off, since the gateway adds the
    token. Two of its names are REFUSED on the factory's own environment: here only the engine sets them. The
    subprocess scrub is off: on Linux 2.1.295 wants bubblewrap for it, which needs the user namespaces that Docker's
    default seccomp profile refuses, and there is no credential here to scrub; the container is the isolation."""
    env = {k: v for k, v in FIXED.items() if k not in HOST_ONLY}
    env.update(PATH=CELL_PATH, HOME="/tmp", CLAUDE_CONFIG_DIR="/tmp/claude", CLAUDE_CODE_USE_FOUNDRY="1",
               ANTHROPIC_FOUNDRY_BASE_URL=GATEWAY_URL, CLAUDE_CODE_SKIP_FOUNDRY_AUTH="1",
               CLAUDE_CODE_SUBPROCESS_ENV_SCRUB="0", **dict.fromkeys(MODEL_VARS, model))
    return env


def cell_argv(name: str, work: str | Path, env: Mapping[str, str], command: Sequence[str]) -> list[str]:
    """`docker run` for one agent call, with the bare name docker first (run() puts docker_cli() there): a container
    removed when it exits, on the internal network, with a read-only root file system, no capabilities, no new
    privileges, uid 1000, and at most 1024 processes, 2 CPUs and 4 GiB of memory, with no swap. work, the copy of
    the checkout that copy_checkout made, is at /work, and an empty in-memory folder covers /tmp. Each variable of env
    goes in as --env; none holds a secret. ponytail: the CPU and memory values here and in check_argv are first
    estimates; resize them from docker stats once a real item runs."""
    argv = ["docker", "run", "--rm", "-i", "--name", name, "--network", CELL_NETWORK, "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "1000:1000", "--pids-limit", "1024",
            "--cpus", "2", "--memory", "4g", "--memory-swap", "4g", "--tmpfs", "/tmp:exec", "--workdir", "/work",
            "--mount", f"type=bind,source={Path(os.path.abspath(work))},target=/work"]
    for key, value in env.items():
        argv += ["--env", f"{key}={value}"]
    return [*argv, CELL_IMAGE, *command]


def check_argv(work: str | Path, command: Sequence[str]) -> list[str]:
    """`docker run` for the prove cell, with the bare name docker first: a container removed when it exits, with
    no network at all, a read-only root file system, no capabilities, no new privileges, uid 1000, and at most 1024
    processes, 2 CPUs and 2 GiB of memory, with no swap. work, a copy of the checkout (copy_checkout), is
    read-only at /work, the factory's ontofactory package is read-only at /factory/ontofactory, and the working
    folder /tmp is in memory. No variable holds a secret."""
    return ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", "1000:1000", "--pids-limit", "1024",
            "--cpus", "2", "--memory", "2g", "--memory-swap", "2g", "--tmpfs", "/tmp", "--workdir", "/tmp",
            "--mount", f"type=bind,source={Path(os.path.abspath(work))},target=/work,readonly",
            "--mount", f"type=bind,source={PACKAGE},target=/factory/ontofactory,readonly",
            "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1", CHECK_IMAGE, *command]


def copy_checkout(repo: str | Path, dest: Path) -> dict[str, str]:
    """Copy into dest the files git lists in repo: the tracked ones and the untracked ones that .gitignore does not
    cover, but no link and nothing that _kept_out names. Returns the sha256 of each copied file by its path. The agent
    cell and the prove cell get this copy, never the checkout: Docker Desktop's share ignores case and resolves
    8.3 names, so /work/.GIT and /work/GIT~1 wrote the host's .git through a read-only .git mount (2026-12-05), and a
    hook or config there is code that a later git runs on the host. An ignored file may hold a secret."""
    repo = Path(repo)
    proc = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if proc.returncode:
        raise OSError(f"git ls-files exited {proc.returncode}: {proc.stderr.strip()}")
    root, copied = os.path.realpath(repo), {}
    for rel in filter(None, proc.stdout.split("\0")):
        src = repo / rel
        if _kept_out(rel) or _link(src) or not src.is_file() or not _inside(os.path.realpath(src), root):
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest / rel)
        copied[rel] = _sha256(dest / rel)
    return copied


def bring_back(work: Path, repo: str | Path, before: Mapping[str, str]) -> list[str]:
    """Copy into repo what an agent call changed in its copy, work: new, changed and deleted files (before is what
    copy_checkout returned). Returns the paths it refused: a link, anything that is not a regular file, a .gitignore,
    and a path that _kept_out names or that resolves into .git or factory-runs/ or out of the checkout. On Windows
    .GIT and git's 8.3 name GIT~1 are .git too, so the resolved path decides. Ignore rules decide what the path guard
    and the commits see, so a new, changed or deleted .gitignore at any depth is refused (2026-12-06 review). A new
    file that the checkout's .gitignore covers, and bytecode, stay in the copy and are not listed."""
    repo, after, refused = Path(repo), {}, []
    for folder, dirs, files in os.walk(work):
        for name in [*dirs, *files]:
            path = Path(folder, name)
            if _link(path) or (name in files and not path.is_file()):
                refused.append(path.relative_to(work).as_posix())
                if name in dirs:
                    dirs.remove(name)  # never entered
            elif name in files:
                after[path.relative_to(work).as_posix()] = _sha256(path)
    root = os.path.realpath(repo)
    outside = [os.path.realpath(repo / name) for name in KEPT_OUT]
    changed = [p for p in sorted(before.keys() | after.keys()) if before.get(p) != after.get(p)]
    ignored = _ignored(repo, [p for p in changed if p not in before])
    for rel in sorted(changed, key=lambda p: p in after):  # deletions first, so a file can take a folder's place
        target = os.path.realpath(repo / rel)
        if (_kept_out(rel) or rel.rsplit("/", 1)[-1].rstrip(" .").lower() == ".gitignore"
                or not _inside(target, root) or any(_inside(target, o) or _same(target, o) for o in outside)):
            refused.append(rel)
        elif rel in ignored or "__pycache__/" in f"/{rel}" or rel.endswith(".pyc"):
            continue
        elif rel in after:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(work / rel, target)
        elif os.path.isfile(target):
            os.unlink(target)
    return refused


KEPT_OUT = (".git", "factory-runs")  # git's folder, and the factory's run record and log
_SHORT_NAME = re.compile(r"~\d")  # the shape of a Windows 8.3 name: GIT~1 can be .git


def _kept_out(rel: str) -> bool:
    """rel is under factory-runs/, or a part of it is .git by another case or with trailing dots or spaces, which
    Windows drops, or has an 8.3 name's shape."""
    parts = rel.split("/")
    return (parts[0].lower() == KEPT_OUT[1]
            or any(p.rstrip(" .").lower() == KEPT_OUT[0] or _SHORT_NAME.search(p) for p in parts))


def _ignored(repo: Path, paths: Sequence[str]) -> set[str]:
    """The paths that the checkout's .gitignore covers."""
    if not paths:
        return set()
    proc = _git(repo, "check-ignore", "-z", "--stdin", stdin="\0".join(paths) + "\0")
    if proc.returncode not in (0, 1):  # 1: none is ignored
        raise OSError(f"git check-ignore exited {proc.returncode}: {proc.stderr.strip()}")
    return set(filter(None, proc.stdout.split("\0")))


def _git(repo: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    """git in repo with the KEEP environment, running no hook and no fsmonitor that the checkout's .git names."""
    git = on_path("git")
    if not git:
        raise OSError("no git on PATH")
    return subprocess.run([git, "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *args], cwd=repo,
                          input=stdin, capture_output=True, encoding="utf-8", errors="replace", env=host_env())


def _link(path: Path) -> bool:
    """path is a link or a junction, or an entry Windows cannot read: a link that a Linux container makes on Docker
    Desktop's share is one, and lstat fails on it with WinError 1920 (2026-12-05)."""
    try:
        return path.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(path)  # isjunction: 3.12
    except OSError:
        return True


def _inside(path: str, folder: str) -> bool:
    return os.path.normcase(path).startswith(os.path.normcase(folder).rstrip(os.sep) + os.sep)


def _same(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def _sha256(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def on_path(name: str) -> str | None:
    """The first file for a bare program name in the absolute folders of PATH, with each PATHEXT extension on
    Windows, or None. Never the working folder: shutil.which and CreateProcess look there first on Windows, and the
    factory runs from the checkout that agents write."""
    exts = [""]
    if os.name == "nt":
        pathext = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if e]
        if not name.upper().endswith(tuple(e.upper() for e in pathext)):
            exts = pathext
    for folder in filter(os.path.isabs, os.environ.get("PATH", "").split(os.pathsep)):
        for ext in exts:
            if os.path.isfile(found := os.path.join(folder, name + ext)) and os.access(found, os.X_OK):
                return found
    return None


def docker_cli() -> str | None:
    """The docker CLI's absolute path from PATH (on_path), or None."""
    return on_path("docker")


def _docker(*args: str, timeout: float = 120, env: Mapping[str, str] | None = None):
    """Run the docker CLI from its own folder with the host's KEEP variables, or env; None when it could not run."""
    docker = docker_cli()
    if not docker:
        return None
    try:
        return subprocess.run([docker, *args], capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env=dict(env or host_env()), cwd=os.path.dirname(docker))
    except (OSError, subprocess.SubprocessError):
        return None


def remove_copy(work: Path) -> None:
    """Delete the cell's copy. Windows cannot delete a link that a Linux container made on the share (WinError 1920),
    so a container of the cell image deletes what rmtree leaves; find does not follow links. ponytail: with docker
    down, the copy stays in the temp folder."""
    shutil.rmtree(work, ignore_errors=True)
    if work.exists():
        _docker("run", "--rm", "--network", "none", "--mount", f"type=bind,source={work},target=/w", "--entrypoint",
                "find", CELL_IMAGE, "/w", "-mindepth", "1", "-delete")
        shutil.rmtree(work, ignore_errors=True)


def cell_containers() -> list[str] | None:
    """The names of the agent containers that exist, running or not; None when docker cannot list them."""
    proc = _docker("ps", "--all", "--filter", f"name={CELL_PREFIX}", "--format", "{{.Names}}")
    if proc is None or proc.returncode:
        return None
    return [name for name in proc.stdout.split() if name.startswith(CELL_PREFIX)]


def cell_up(resource: str, model: str, budget_usd: float = 0.0, prices: Sequence[float] = (),
            campaign: str = "") -> str | None:
    """Start the gateway (cell/compose.yaml) for this resource and deployment, with the UTC day's budget (0: none) and
    the prices it meters at (empty: none), or say why not. Compose leaves a gateway that runs with these settings as it
    is and recreates one that runs with others."""
    try:
        for folder in (CELL_SECRET.parent, CELL_LOG):
            folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"the gateway's folders could not be made: {exc}"
    env = {**host_env(), "CELL_UPSTREAM": f"https://{resource}.services.ai.azure.com/anthropic",
           "CELL_DEPLOYMENTS": model, "CELL_SECRET_DIR": str(CELL_SECRET.parent), "CELL_LOG_DIR": str(CELL_LOG),
           "CELL_BUDGET_USD": f"{budget_usd:g}", "CELL_USD_PER_MTOK": ",".join(f"{p:g}" for p in prices),
           "CELL_OPUS_CAMPAIGN": campaign}
    proc = _docker("compose", "--file", str(CELL / "compose.yaml"), "up", "--detach", "--wait", timeout=300, env=env)
    if proc is None:
        return "no docker CLI at an absolute path on PATH, or it could not run"
    return _join(f"docker compose up exited {proc.returncode}", proc.stderr) if proc.returncode else None


def write_token(path: Path, env: Mapping[str, str]) -> str | None:
    """Get an Entra token for Foundry from az, the operator's sign-in, run as az_tenant runs it, and write it to path,
    which only the gateway reads; or say why not."""
    az = shutil.which("az", path=env.get("PATH"))
    if not az or not os.path.isabs(az):  # see az_tenant
        return "no az CLI at an absolute path on PATH"
    try:
        proc = subprocess.run([az, "account", "get-access-token", "--resource", TOKEN_RESOURCE, "--query",
                               "accessToken", "-o", "tsv"], capture_output=True, encoding="utf-8", errors="replace",
                              timeout=120, env=dict(env), cwd=env.get("SYSTEMROOT"))
        token = proc.stdout.strip()
        if proc.returncode or not token:
            return _join(f"az account get-access-token exited {proc.returncode}", proc.stderr)
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        part.write_text(token, encoding="utf-8")
        os.replace(part, path)  # the gateway never reads half a token
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the token could not be written: {exc}"
    return None


def _refresh(stop: threading.Event, env: Mapping[str, str]) -> None:
    """Rewrite the gateway's token every TOKEN_REFRESH_S until stop is set. ponytail: a refresh that fails is not
    reported; the call goes on with the token it has, which lasts at least another minute."""
    while not stop.wait(TOKEN_REFRESH_S):
        write_token(CELL_SECRET, env)


def _docker_kill(name: str) -> None:
    _docker("rm", "--force", name, timeout=60)


def _wrong_tenant(found: str | None, tenant: str) -> str:
    return (f"refusing to start: az's default account is in tenant {found or 'unknown (az account show failed)'}, "
            f"not {tenant}")


def processes() -> list[tuple[int, int, str]] | None:
    """(pid, creation time in epoch seconds, command line) of every process Windows lists, [] elsewhere, and None when
    the list cannot be read (PowerShell failed, timed out or listed nothing, which a running system never does), so a
    failure never reads as no process left."""
    if os.name != "nt":
        return []  # ponytail: Windows only, where the pinned binary runs
    script = ("Get-CimInstance Win32_Process | Where-Object CreationDate | ForEach-Object { \"$($_.ProcessId)`t"
              "$(([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds())`t$($_.CommandLine)\" }")
    try:
        proc = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    out = []
    for line in proc.stdout.splitlines():
        pid, _, rest = line.partition("\t")
        created, _, cmd = rest.partition("\t")
        if pid.isdigit() and created.isdigit():
            out.append((int(pid), int(created), cmd))
    return out if proc.returncode == 0 and out else None


def survivors(cwd: str, begun: float) -> list[tuple[int, int, str]] | None:
    """(pid, creation time, command line) of each process created at or after `begun` whose command line names cwd;
    None when the list cannot be read. Older processes (an editor open on the folder, the factory itself) are never
    touched. ponytail: a process started with relative paths only is not seen; a job object around the call would
    catch every descendant."""
    def norm(text: str) -> str:
        return text.replace("\\", "/").lower()

    listed = processes()
    if listed is None:
        return None
    want = norm(os.path.abspath(cwd))
    return [(pid, created, cmd) for pid, created, cmd in listed
            if created >= int(begun) and pid != os.getpid() and want in norm(cmd)]


def _kill(pid: int) -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run([TASKKILL, "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=60)


def _call(proc, prompt: str, limit: float, kill) -> EngineResult:
    """Feed the prompt and read stdout and stderr from threads of their own (the module doc says why), wait up to
    limit, kill() on the time limit, then parse what arrived. A call ended by the time limit is not ok."""
    out, err, timed_out = [], [], False
    pumps = [threading.Thread(target=_drain, args=(proc.stdout, out), daemon=True),
             threading.Thread(target=_drain, args=(proc.stderr, err), daemon=True),
             threading.Thread(target=_feed, args=(proc.stdin, prompt.encode("utf-8")), daemon=True)]
    for pump in pumps:
        pump.start()
    try:
        proc.wait(timeout=limit)  # the process, not its pipes, which a process it started may hold open
    except subprocess.TimeoutExpired:
        timed_out = True
        kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=60)
    if proc.poll() is None:  # the kill could not end it: TerminateProcess through this process's own handle
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=10)
    until = time.monotonic() + READ_GRACE_S
    for pump in pumps:  # what arrived by the exit; a pipe a descendant still holds gives no EOF
        pump.join(max(0.0, until - time.monotonic()))
    result = parse_stream(b"".join(out), proc.returncode, b"".join(err).decode("utf-8", "replace"))
    if timed_out:
        result.ok, result.error = False, _join(f"timed out after {limit:g}s", result.error or "")
    return result


def _drain(pipe, chunks: list) -> None:
    """Read a pipe to EOF in pieces, so what arrived is kept when EOF never comes; closed at EOF."""
    with contextlib.suppress(OSError, ValueError):
        while chunk := pipe.read1(65536):
            chunks.append(chunk)
        pipe.close()


def _feed(pipe, data: bytes) -> None:
    """Write the prompt and close stdin. On the caller's thread a child that never reads would hold the call past its
    time limit: Windows writes a pipe synchronously."""
    with contextlib.suppress(OSError):  # the child exited or closed stdin: BrokenPipeError, or EINVAL on Windows
        pipe.write(data)
    with contextlib.suppress(OSError):
        pipe.close()


def _binary_problem(path: str) -> str | None:
    """Why the binary at path is not the pinned build: a replaced binary could still report 2.1.295 in its init event."""
    try:
        with open(path, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
    except OSError as exc:
        return f"refusing to start: cannot read {path} to check its sha256: {exc}"
    if digest != CLAUDE_SHA256:
        return f"refusing to start: {path} has sha256 {digest}, not the pinned build's {CLAUDE_SHA256}"
    return None


def _refused(start: float, error: str) -> EngineResult:
    return EngineResult("", {}, None, time.monotonic() - start, None, False, error)


def _whole(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _number(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _join(*parts: str) -> str:
    return "; ".join(p.strip()[-500:] for p in parts if p and p.strip())
