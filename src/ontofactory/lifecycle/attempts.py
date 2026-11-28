"""The factory log, factory-runs/attempts.jsonl: one JSON line per stage attempt, decision, agent
call, human action, push, CI round and end of a work item (gates/MISSION.md, "Factory log").

Lines are UTF-8 with LF endings and a final LF. A line's sha256 is the sha256 of its stored bytes
without the LF, and the next line's `prev` holds it (64 zeros on line 1), so changing, dropping or
reordering any line breaks the chain. The runner posts each line's sha256 as an
ontofactory/log/<item> commit status, which GitHub keeps and nobody can delete. lifecycle.json is
rewritten in place and loses records on a restart; this file only grows.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

GENESIS = "0" * 64  # prev of line 1
TOKENS = ("input", "cache_read", "cache_write", "output")  # Copilot's token kinds, kept on agent lines


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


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

    ponytail: no file lock; two runners appending to one log at the same moment break the chain, and
    read() then refuses the log. Add a lock file if items ever run in parallel processes.
    """
    path = Path(path)
    lines = read(path) if lines is None else lines
    rec = {"seq": len(lines) + 1, "prev": lines[-1][1] if lines else GENESIS, **fields}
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


def factory_commit(root: str | Path) -> str:
    """HEAD of the ontofactory checkout at root, which writes the log. Refuses a tree with uncommitted
    changes (untracked files included) and code that does not run from the top of a git checkout,
    because replay recomputes every decision from the commit its line names."""
    def git(*args: str) -> str | None:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, encoding="utf-8",
                              errors="replace")
        return proc.stdout.strip() if proc.returncode == 0 else None

    top = git("rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != Path(root).resolve():
        raise ValueError(f"ontofactory at {root} is not a git checkout, so no log line can name its commit")
    changed = git("status", "--porcelain")
    if changed is None or changed:
        raise ValueError(f"ontofactory at {root} has uncommitted changes, and replay recomputes from the commit a "
                         f"log line names: commit them first ({(changed or 'git status failed')[:200]})")
    head = git("rev-parse", "HEAD")
    if head is None:
        raise ValueError(f"ontofactory at {root} has no commit yet")
    return head
