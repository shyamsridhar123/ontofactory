"""The factory log, factory-runs/attempts.jsonl: one JSON line per stage attempt, decision, agent
call, human action, push, CI round and end of a work item (gates/MISSION.md, "Factory log").

Lines are UTF-8 with LF endings and a final LF. A line's sha256 is the sha256 of its stored bytes
without the LF, and the next line's `prev` holds it (64 zeros on line 1), so changing, dropping or
reordering any line breaks the chain. The runner posts each line's sha256 as an
ontofactory/log/<item> commit status, which GitHub keeps and nobody can delete. lifecycle.json is
rewritten in place and loses records on a restart; this file only grows, so append() refuses any line
the mission gate's log reader would refuse (problems()) before it writes a byte.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

from .model import OBSERVE, STAGES

GENESIS = "0" * 64  # prev of line 1
TOKENS = ("input", "cache_read", "cache_write", "output")  # Copilot's token kinds, kept on agent lines
# gates/mission_gate.py KIND_KEYS and _shape, and check 8 for agent and human lines
KIND_FIELDS = {
    "stage": ("stage", "status"),
    "decision": ("rule", "verdict", "acted", "rule_version"),
    "agent": ("stage", "role", "tokens", "premium_requests", "model", "copilot_cli", "events", "events_sha256",
              "prompts_sha256", "brief_sha256"),
    "human": ("action", "approver_kind", "active_minutes"),
    "push": ("head", "pr"),
    "ci": ("head", "passed"),
    "end": ("outcome",),
}
CHECK_RULES = ("B1", "B2", "B3", "R-COPY", "R-MONEY", "R-ACCESS", "R-GUARD")  # `ontofactory check` (phase 2)
LANES = ("proof", "test", "human")
LANE_SOURCES = ("keyword", "router", "typed-fact", "abstention")
ACTIONS = ("card", "lane", "override", "approval")
APPROVER_KINDS = ("person", "simulated", "agent")
OUTCOMES = ("delivered", "stopped", "infra")
_HEX40, _HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def number(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def whole(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def hex40(x: object) -> bool:
    return isinstance(x, str) and bool(_HEX40.fullmatch(x))


def hex64(x: object) -> bool:
    return isinstance(x, str) and bool(_HEX64.fullmatch(x))


def _zoned(value: object) -> bool:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


def problems(rec: dict) -> list[str]:
    """What the mission gate would refuse in this line (gates/mission_gate.py log and _shape, and check 8's
    rules for agent and human lines); [] for a line it reads."""
    kind = rec.get("kind")
    if kind not in KIND_FIELDS:
        return [f"kind must be one of {', '.join(KIND_FIELDS)}, not {kind!r}"]
    missing = [k for k in ("ts", "item", "sha", "ontofactory_commit", *KIND_FIELDS[kind]) if k not in rec]
    if missing:
        return [f"a {kind} line needs {', '.join(missing)}"]
    found = [(hex40(rec["sha"]) and hex40(rec["ontofactory_commit"]), "sha and ontofactory_commit must be 40-hex"),
             (isinstance(rec["item"], str) and rec["item"] != "", "item must be a work item id"),
             (_zoned(rec["ts"]), "ts must be an ISO 8601 time with a zone")]
    if kind == "stage":
        found.append((rec["stage"] in (OBSERVE, *STAGES)
                      and rec["status"] in ("passed", "failed", "waiting", "skipped"),
                      "stage must be a lifecycle stage and status passed, failed, waiting or skipped"))
    elif kind == "decision":
        found.append((isinstance(rec["acted"], bool), "acted must be true or false"))
        if rec["rule"] == "route":
            found.append((rec["verdict"] in LANES and whole(rec.get("issue")) and hex40(rec.get("base"))
                          and isinstance(rec.get("backend"), str) and rec["backend"] != ""
                          and rec.get("lane_source") in LANE_SOURCES and isinstance(rec.get("issue_text"), str)
                          and rec.get("issue_sha256") == sha256(rec["issue_text"]),
                          "a route line needs a lane verdict, issue, base, backend, lane_source, issue_text and the "
                          "issue_sha256 of that text"))
        elif rec["rule"] in CHECK_RULES:
            found.append((rec["verdict"] in ("pass", "fail") and hex40(rec.get("base")) and hex40(rec.get("head")),
                          f"a {rec['rule']} line needs verdict pass or fail, base and head"))
    elif kind == "agent":
        found.append((hex64(rec["prompts_sha256"]) and hex64(rec["brief_sha256"]),
                      "an agent line needs prompts_sha256 and brief_sha256"))
        if rec.get("error"):
            found.append((isinstance(rec["error"], str)
                          and all(rec[k] is None for k in ("tokens", "premium_requests", "model", "copilot_cli"))
                          and ((rec["events"] is None and rec["events_sha256"] is None)
                               or (isinstance(rec["events"], str) and hex64(rec["events_sha256"]))),
                          "a failed call has an error, null tokens, premium_requests, model and copilot_cli, and "
                          "both or neither of events and events_sha256"))
        else:
            tokens = rec["tokens"]
            found.append((isinstance(rec["events"], str) and hex64(rec["events_sha256"]),
                          "an agent line needs events and events_sha256, or an error"))
            found.append((isinstance(tokens, dict) and all(whole(tokens.get(t)) for t in TOKENS)
                          and number(rec["premium_requests"]),
                          f"a counted call needs integer {', '.join(TOKENS)} tokens and premium_requests"))
        if rec["role"] == "fix":
            found.append(("commit" in rec and (rec["commit"] is None or hex40(rec["commit"])),
                          "a fix line needs commit, the fix-attempt commit or null"))
    elif kind == "human":
        found.append((rec["action"] in ACTIONS and rec["approver_kind"] in APPROVER_KINDS
                      and number(rec["active_minutes"]) and rec["active_minutes"] >= 0,
                      "a human line needs action card, lane, override or approval, approver_kind person, simulated "
                      "or agent, and active_minutes of 0 or more"))
    elif kind == "push":
        found.append((hex40(rec["head"]) and whole(rec["pr"]), "a push line needs head and pr"))
    elif kind == "ci":
        found.append((hex40(rec["head"]) and isinstance(rec["passed"], bool), "a ci line needs head and passed"))
    elif kind == "end":
        found.append((rec["outcome"] in OUTCOMES, "an end line needs outcome delivered, stopped or infra"))
    return [message for ok, message in found if not ok]


def read(path: str | Path) -> list[tuple[dict, str]]:
    """(line, sha256 of its stored bytes) for every line, oldest first; [] when there is no log yet.
    Raises ValueError when the chain is broken, so nothing is appended to a log that was changed."""
    path = Path(path)
    raw = path.read_bytes() if path.is_file() else b""
    if raw and not raw.endswith(b"\n"):
        raise ValueError(f"{path} does not end with a newline: a write was cut off or the file was edited")
    lines, prev = [], GENESIS
    for n, data in enumerate(raw.split(b"\n")[:-1], 1):
        try:
            rec = json.loads(data)
        except ValueError:
            rec = None
        if not isinstance(rec, dict) or rec.get("seq") != n or rec.get("prev") != prev:
            raise ValueError(f"{path} line {n}: the hash chain is broken, so the log changed outside the runner")
        prev = sha256(data)
        lines.append((rec, prev))
    return lines


def append(path: str | Path, fields: dict, lines: list[tuple[dict, str]] | None = None) -> tuple[dict, str]:
    """Append one line after the chain `lines` (read here when not given) and return it with its sha256.
    Raises ValueError, writing nothing, for a line the mission gate would refuse (problems()).

    ponytail: no file lock; two runners appending to one log at the same moment break the chain, and
    read() then refuses the log. Add a lock file if items ever run in parallel processes.
    """
    path = Path(path)
    lines = read(path) if lines is None else lines
    rec = {"seq": len(lines) + 1, "prev": lines[-1][1] if lines else GENESIS, **fields}
    found = problems(rec)
    if found:
        raise ValueError(f"refusing to write line {rec['seq']} to {path}: {'; '.join(found)}")
    data = json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as f:
        f.write(data + b"\n")
        f.flush()
        os.fsync(f.fileno())  # the line is on disk before its status can reach GitHub
    return rec, sha256(data)


def dir_digest(path: str | Path) -> str:
    """sha256 of one '<sha256 of the file>  <path relative to the directory>' line, LF-terminated, per
    file under path, sorted by that path: the mission gate's directory digest (prompts_sha256)."""
    path = Path(path)
    files = sorted((f.relative_to(path).as_posix(), f) for f in path.rglob("*") if f.is_file())
    return sha256("".join(f"{sha256(f.read_bytes())}  {name}\n" for name, f in files))


def _git(root: str | Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, encoding="utf-8",
                              errors="replace")
    except OSError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def head(root: str | Path) -> str | None:
    """HEAD of the git checkout at root, or None (not a checkout, no commit, no git)."""
    return _git(root, "rev-parse", "HEAD")


def factory_commit(root: str | Path) -> str:
    """HEAD of the ontofactory checkout at root, which writes the log. Refuses a tree with uncommitted
    changes (untracked files included) and code that does not run from the top of a git checkout,
    because replay recomputes every decision from the commit its line names."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != Path(root).resolve():
        raise ValueError(f"ontofactory at {root} is not a git checkout, so no log line can name its commit")
    changed = _git(root, "status", "--porcelain")
    if changed is None or changed:
        raise ValueError(f"ontofactory at {root} has uncommitted changes, and replay recomputes from the commit a "
                         f"log line names: commit them first ({(changed or 'git status failed')[:200]})")
    commit = head(root)
    if commit is None:
        raise ValueError(f"ontofactory at {root} has no commit yet")
    return commit
