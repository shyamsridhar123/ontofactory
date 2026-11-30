"""Headless Claude Code adapter: one `claude -p` run per stage on Microsoft Foundry, read from its stream-json events.

The route (scratch/engine-claude-design.md, revision 4): Claude Code 2.1.295 reaches the Foundry deployment that the
model names on the resource ANTHROPIC_FOUNDRY_RESOURCE names, with CLAUDE_CODE_USE_FOUNDRY=1 and no credential
variable, so it signs in through the Azure identity chain, which AZURE_TOKEN_CREDENTIALS=dev limits to the operator's
az login. argv() and engine_env() build what scratch/gate-v2-evidence/probe_foundry.py built for every recorded call:
stream-json on stdout, manual permission mode with prompts off, --restricted and --safe-mode, only the tools the
stage names, git, gh, docker, curl and wget denied, a 10 US dollar cap per call, and an allowlisted environment.

The prompt goes on stdin as UTF-8 bytes, never in argv: Windows caps a command line at 32,767 characters, and the
prompt holds issue text, which should never pass through command-line parsing.

A call starts nothing, and returns ok False with no events, while a credential, host or gateway variable is set in
the factory's environment, the resource is missing or is not a bare resource name, there is no tenant to check az
against, the binary's sha256 is not the pinned build's, managed settings would reach the call, az's default account
is in another tenant, or a process an earlier call left is still running.

parse_stream reads stdout as mission gate version 2 reads it (claude_events): lines split on LF only, the CLI version
from the init event, the model ids from every assistant event except Claude Code's own <synthetic> one and from every
result's modelUsage keys, and the counts and cost of the last accounting record, a result whose modelUsage gives a
model a count above 0. events keeps stdout as bytes, as it arrived, for the factory log.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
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
    survivors: list[str] = field(default_factory=list)  # "<pid> <command line>" of processes killed after the call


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


class ClaudeEngine:
    def __init__(self, command: str = "claude", model: str | None = None, max_turns: int = 60, timeout_s: float = 3600,
                 foundry_resource: str | None = None, azure_tenant: str | None = None) -> None:
        self.command = command
        self.model = model
        self.max_turns = max_turns
        self.timeout_s = timeout_s
        self.foundry_resource = foundry_resource  # else ANTHROPIC_FOUNDRY_RESOURCE of the factory's environment
        self.azure_tenant = azure_tenant  # else ONTOFACTORY_ENGINE_TENANT of the factory's environment
        self.left: list[str] = []  # processes an earlier call left that taskkill could not end: the next call waits

    def argv(self, allowed_tools: Sequence[str], max_turns: int | None = None) -> list[str]:
        """probe_foundry.py argv() for these tools: --tools carries their base names, --allowedTools the rules."""
        if not self.model:
            raise ValueError("ClaudeEngine needs a model: on Microsoft Foundry it names the deployment")
        names = ",".join(dict.fromkeys(tool.split("(", 1)[0] for tool in allowed_tools))
        return [resolve_command(self.command), "-p", "--output-format", "stream-json", "--verbose",
                "--permission-mode", "manual", "--permission-prompts", "none",
                "--max-turns", str(self.max_turns if max_turns is None else max_turns),
                "--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence",
                "--settings", SETTINGS, "--tools", names, "--allowedTools", ",".join(allowed_tools),
                "--disallowedTools", ",".join(DENY), "--max-budget-usd", MAX_BUDGET_USD, "--model", self.model]

    def run(self, prompt: str, cwd: str | Path, allowed_tools: Sequence[str], *, max_turns: int | None = None,
            timeout: float | None = None) -> EngineResult:
        """One headless session in cwd, in a fresh CLAUDE_CONFIG_DIR. On the time limit the process tree is killed and
        what stdout held is kept: a call killed after an accounting record still counts. Processes started during the
        call whose command line names cwd are killed after it. A refused call starts nothing (see the module doc)."""
        start = time.monotonic()
        limit = self.timeout_s if timeout is None else timeout
        resource = self.foundry_resource or os.environ.get(RESOURCE_ENV, "")
        tenant = (self.azure_tenant or os.environ.get(TENANT_ENV, "")).strip()
        reason = self._refusal(resource, tenant)
        if not reason:
            try:
                argv = self.argv(allowed_tools, max_turns)
                reason = _binary_problem(argv[0])
            except ValueError as exc:
                reason = str(exc)
        if not reason and (policy := managed_settings()):
            reason = f"refusing to start: managed settings would reach the call ({', '.join(policy)})"
        if reason:
            return _refused(start, reason)
        with tempfile.TemporaryDirectory(prefix="ontofactory-claude-", ignore_cleanup_errors=True) as config:
            env = engine_env(os.environ, config, self.model, resource)
            found = az_tenant(env)
            if (found or "").lower() != tenant.lower():
                return _refused(start, f"refusing to start: az's default account is in tenant "
                                       f"{found or 'unknown (az account show failed)'}, not {tenant}")
            begun = time.time()
            try:
                proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
            except OSError as exc:
                return _refused(start, f"could not start {argv[0]!r}: {exc}")
            timed_out = False
            try:
                out, err = proc.communicate(prompt.encode("utf-8"), timeout=limit)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill(proc.pid)
                try:
                    out, err = proc.communicate(timeout=60)
                except subprocess.TimeoutExpired:  # ponytail: a process outside the tree holds stdout; its bytes are lost
                    out, err = b"", b""
        result = parse_stream(out, proc.returncode, err.decode("utf-8", "replace"))
        if timed_out:
            result.ok, result.error = False, _join(f"timed out after {limit:g}s", result.error or "")
        result.duration_s, result.env_sha256 = time.monotonic() - start, env_sha256(env)
        result.foundry_resource, result.azure_tenant = resource, found
        result.survivors = self._reap(str(cwd), begun)
        return result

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
        if self.left:
            return f"refusing to start: processes an earlier call left are still running: {'; '.join(self.left)}"
        return None

    def _reap(self, cwd: str, begun: float) -> list[str]:
        """Kill each process started since `begun` whose command line names cwd (taskkill /T reaches only the tree it
        can see); any still listed afterwards blocks the next call. Returns what was found."""
        found = survivors(cwd, begun)
        for pid, _ in found:
            _kill(pid)
        self.left = [f"{pid} {cmd}" for pid, cmd in survivors(cwd, begun)] if found else []
        return [f"{pid} {cmd}" for pid, cmd in found]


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
    if not az:
        return None
    try:
        proc = subprocess.run([az, "account", "show", "--query", "tenantId", "-o", "tsv"], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=120, env=dict(env), cwd=env.get("SYSTEMROOT"))
    except (OSError, subprocess.SubprocessError):
        return None
    return (proc.stdout.strip() or None) if proc.returncode == 0 else None


def processes() -> list[tuple[int, int, str]]:
    """(pid, creation time in epoch seconds, command line) of every process Windows lists; [] elsewhere, or when the
    list cannot be read."""
    if os.name != "nt":
        return []  # ponytail: Windows only, where the pinned binary runs
    script = ("Get-CimInstance Win32_Process | Where-Object CreationDate | ForEach-Object { \"$($_.ProcessId)`t"
              "$(([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds())`t$($_.CommandLine)\" }")
    try:
        proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in proc.stdout.splitlines():
        pid, _, rest = line.partition("\t")
        created, _, cmd = rest.partition("\t")
        if pid.isdigit() and created.isdigit():
            out.append((int(pid), int(created), cmd))
    return out


def survivors(cwd: str, begun: float) -> list[tuple[int, str]]:
    """(pid, command line) of each process created at or after `begun` whose command line names cwd. Older processes
    (an editor open on the folder, the factory itself) are never touched. ponytail: a process started with relative
    paths only is not seen; a job object around the call would catch every descendant."""
    def norm(text: str) -> str:
        return text.replace("\\", "/").lower()

    want = norm(os.path.abspath(cwd))
    return [(pid, cmd) for pid, created, cmd in processes()
            if created >= int(begun) and pid != os.getpid() and want in norm(cmd)]


def _kill(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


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
