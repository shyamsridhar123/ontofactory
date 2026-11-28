"""Headless Claude Code adapter: one `claude -p` run per stage, with usage and cost captured.

The prompt goes to claude on stdin, not in argv. Windows caps a command line at 32,767
characters and fix prompts carry test output; the prompt also holds GitHub issue text, which
should never pass through command-line parsing. `claude -p` reads its prompt from stdin when
no prompt argument is given.

Prompts carry untrusted issue text, so each run is boxed in: --restricted (no user, project or
local settings from the target repo, file tools confined to the working directory, no writes to
git or settings files without a person) with --tools naming only the tools the stage needs,
--strict-mcp-config (no MCP servers), and an environment without the factory's credentials.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

PROMPTS = Path(__file__).parent / "prompts"
# variables an agent never needs: the decision service key, GitHub tokens and Azure credentials
SECRET_PREFIXES = ("ONTOFACTORY_DECISION_", "GH_", "GITHUB_", "AZURE_")


@dataclass
class EngineResult:
    text: str
    usage: dict
    cost_usd: float | None
    duration_s: float
    session_id: str | None
    ok: bool
    error: str | None = None
    premium_requests: float | None = None  # Copilot reports these; Claude reports cost_usd instead
    model: str | None = None
    copilot_cli: str | None = None  # the Copilot CLI version its session.start event names
    events: str | None = None  # Copilot's raw JSON event stream as it arrived, kept by the factory log


class _KeepUnknown(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_prompt(template_name: str, **values: object) -> str:
    """Fill prompts/<template_name>.md. Placeholders with no value stay as written."""
    template = (PROMPTS / f"{template_name}.md").read_text(encoding="utf-8")
    return template.format_map(_KeepUnknown(values))


class ClaudeEngine:
    def __init__(
        self, command: str = "claude", model: str | None = None, max_turns: int = 60, timeout_s: float = 3600
    ) -> None:
        self.command = command
        self.model = model
        self.max_turns = max_turns
        self.timeout_s = timeout_s

    def run(
        self,
        prompt: str,
        cwd: str | Path,
        allowed_tools: Sequence[str],
        add_dirs: Sequence[str | Path] = (),
        *,
        max_turns: int | None = None,
        timeout: float | None = None,
    ) -> EngineResult:
        """Run one headless session in cwd. A failed or unparseable run returns ok=False with error set."""
        limit = self.timeout_s if timeout is None else timeout
        tools = list(dict.fromkeys(tool.split("(", 1)[0] for tool in allowed_tools))
        argv = [
            self.command, "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
            "--max-turns", str(self.max_turns if max_turns is None else max_turns),
            "--restricted", "--strict-mcp-config", "--tools", ",".join(tools),
            "--allowedTools", ",".join(allowed_tools),
        ]
        if self.model:
            argv += ["--model", self.model]
        for d in add_dirs:
            argv += ["--add-dir", str(d)]
        start = time.monotonic()
        try:
            proc = subprocess.run(
                argv, input=prompt, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=limit,
                env=agent_env(os.environ),
            )
        except subprocess.TimeoutExpired:
            return _failed(start, f"timed out after {limit}s")
        except OSError as exc:
            return _failed(start, f"could not start {self.command!r}: {exc}")
        return _result(proc, time.monotonic() - start)


def agent_env(env: Mapping[str, str]) -> dict[str, str]:
    """env without the variables an agent must never see (SECRET_PREFIXES)."""
    return {k: v for k, v in env.items() if not k.upper().startswith(SECRET_PREFIXES)}


def _result(proc: subprocess.CompletedProcess, duration_s: float) -> EngineResult:
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        error = _join(f"exit {proc.returncode}", f"unparseable output {proc.stdout[:300]!r}", proc.stderr)
        return EngineResult("", {}, None, duration_s, None, False, error)
    text = data.get("result") or ""
    cost = data.get("total_cost_usd")
    ok = proc.returncode == 0 and not data.get("is_error")
    error = None
    if not ok:
        error = _join(
            f"exit {proc.returncode}" if proc.returncode else "",
            str(data.get("subtype") or ""),
            *map(str, data.get("errors") or []),
            text if data.get("is_error") else "",
            proc.stderr,
        )
    cost_usd = None if cost is None else float(cost)
    return EngineResult(text, data.get("usage") or {}, cost_usd, duration_s, data.get("session_id"), ok, error)


def _failed(start: float, error: str) -> EngineResult:
    return EngineResult("", {}, None, time.monotonic() - start, None, False, error)


def _join(*parts: str) -> str:
    return "; ".join(p.strip()[-500:] for p in parts if p and p.strip())
