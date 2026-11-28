"""GitHub Copilot CLI engine: one headless `copilot -p` run per stage, parsed from its JSON events.

Hardening (security review, 2026-11-26):
- Issue text never reaches a command line. The full prompt goes to a file under the repo's
  gitignored .ontofactory/cache/prompts/ named by a random id; argv carries only a fixed
  sentence and that path. A command that resolves to a .cmd or .bat shim is refused, because
  cmd.exe would parse its arguments.
- No --allow-all-tools. The runner's Claude-style tool list maps to Copilot permission rules:
  Edit/Write -> write; Bash(python ...) -> shell(python); Bash(pytest ...) -> shell(pytest).
  Read-only tools need no rule. Pushing, gh, docker, curl and wget are always denied, and the
  built-in GitHub MCP server is disabled so an agent cannot act on GitHub with the user's login.
- The agent's environment drops the factory's credentials (engine.claude.agent_env).

Output is JSON lines: the last "assistant.message" carries the text, "result" carries exitCode,
sessionId and premiumRequests, "session.usage_checkpoint" carries token counts and
"session.start" the CLI version. The raw stream is kept on the result (events), also the part that
arrived before a timeout, so the factory log can store it beside the counts read from it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from ontofactory.engine.claude import EngineResult, agent_env

ALWAYS_DENY = ("shell(git push)", "shell(gh)", "shell(docker)", "shell(curl)", "shell(wget)")
PROMPT_DIR = Path(".ontofactory") / "cache" / "prompts"


def copilot_rules(allowed_tools: Sequence[str]) -> list[str]:
    """Map the runner's Claude-style tool names to Copilot --allow-tool rules."""
    rules: list[str] = []
    for tool in allowed_tools:
        name, _, arg = tool.partition("(")
        if name in ("Edit", "Write", "MultiEdit"):
            rules.append("write")
        elif name == "Bash" and arg:
            command = arg.rstrip(")").split(":", 1)[0].split()[0]
            rules.append(f"shell({command})")
    return list(dict.fromkeys(rules))


def resolve_command(command: str) -> str:
    """Absolute path of the copilot executable. Refuses .cmd and .bat shims."""
    path = shutil.which(command) or command
    if Path(path).suffix.lower() in (".cmd", ".bat"):
        raise ValueError(f"refusing {path}: a .cmd or .bat shim would let cmd.exe parse prompt arguments")
    return path


def parse_events(lines: Sequence[str]) -> EngineResult:
    """Parse Copilot CLI JSON lines into an EngineResult with its premium requests, model and CLI version."""
    text, session_id, model, usage, premium, exit_code, cli = "", None, None, {}, None, None, None
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind, data = event.get("type"), event.get("data") or {}
        if kind == "session.start":
            session_id = data.get("sessionId") or session_id
            cli = data.get("copilotVersion") or cli
        elif kind == "assistant.message" and isinstance(data.get("content"), str):
            text = data["content"]
        elif kind == "session.usage_checkpoint":
            snap = data.get("accountingSnapshot") or {}
            usage = {k: (v or {}).get("tokenCount", 0) for k, v in (snap.get("tokenDetails") or {}).items()}
            model = snap.get("currentModel") or model
        elif kind == "result":
            session_id = event.get("sessionId") or session_id
            exit_code = event.get("exitCode")
            premium = (event.get("usage") or {}).get("premiumRequests")
    ok = exit_code == 0
    return EngineResult(text, usage, None, 0.0, session_id, ok, None if ok else f"copilot exit code {exit_code}",
                        premium, model, cli)


class CopilotEngine:
    def __init__(self, command: str = "copilot", model: str | None = None, max_turns: int = 60,
                 timeout_s: float = 3600, reasoning_effort: str | None = None) -> None:
        self.command = command
        self.model = model
        self.max_turns = max_turns  # Copilot CLI has no turn cap; kept for interface parity
        self.timeout_s = timeout_s
        self.reasoning_effort = reasoning_effort

    def argv(self, prompt_rel: str, allowed_tools: Sequence[str], add_dirs: Sequence[str | Path] = ()) -> list[str]:
        cmd = [resolve_command(self.command), "-p",
               f"Your complete task is in the file {prompt_rel}. Read that file first and follow it exactly.",
               "--output-format", "json", "--no-ask-user", "--disable-builtin-mcps"]
        for rule in copilot_rules(allowed_tools):
            cmd += ["--allow-tool", rule]
        for rule in ALWAYS_DENY:
            cmd += ["--deny-tool", rule]
        if self.model:
            cmd += ["--model", self.model]
        if self.reasoning_effort:
            cmd += ["--reasoning-effort", self.reasoning_effort]
        for d in add_dirs:
            cmd += ["--add-dir", str(d)]
        return cmd

    def run(self, prompt: str, cwd: str | Path, allowed_tools: Sequence[str], add_dirs: Sequence[str | Path] = (),
            *, max_turns: int | None = None, timeout: float | None = None) -> EngineResult:
        limit = self.timeout_s if timeout is None else timeout
        prompt_rel = (PROMPT_DIR / f"{uuid.uuid4().hex}.md").as_posix()
        prompt_file = Path(cwd) / prompt_rel
        start = time.monotonic()
        try:
            argv = self.argv(prompt_rel, allowed_tools, add_dirs)
        except ValueError as exc:
            return EngineResult("", {}, None, 0.0, None, False, str(exc))
        prompt_file.parent.mkdir(parents=True, exist_ok=True)
        prompt_file.write_text(prompt, encoding="utf-8")
        try:
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=limit, env=agent_env(os.environ))
        except subprocess.TimeoutExpired as exc:  # a failed call; the events that arrived are kept, not counted
            partial = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout
            return EngineResult("", {}, None, time.monotonic() - start, None, False, f"timed out after {limit}s",
                                events=partial or None)
        except OSError as exc:
            return EngineResult("", {}, None, time.monotonic() - start, None, False, f"could not start copilot: {exc}")
        finally:
            prompt_file.unlink(missing_ok=True)
        result = parse_events(proc.stdout.splitlines())
        result.duration_s, result.events = time.monotonic() - start, proc.stdout
        if proc.returncode != 0 and result.ok:
            result.ok, result.error = False, f"copilot process exit code {proc.returncode}"
        if not result.ok and proc.stderr.strip():
            result.error = f"{result.error}; {proc.stderr.strip()[-400:]}"
        return result
