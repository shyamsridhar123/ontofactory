"""lifecycle.json records: Run -> Item -> Stage, and the WorkItem handed to the router.

Field names are a fixed contract (docs/DESIGN.md; an external acceptance gate reads them).
A stage name appears at most once per item: a re-run updates the record in place. Saves are
atomic (temp file in the same directory, then os.replace) and merge by item id, so several
runs append their items and resume without dropping anyone else's.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

VERSION = 1
STAGES = ("intake", "route", "plan", "decide", "implement", "verify", "pr", "ci", "approve", "merge", "deploy", "smoke")
OBSERVE = "observe"  # incidents only, before intake
STATUSES = ("passed", "failed", "skipped", "waiting", "running")
DONE = ("passed", "skipped")


@dataclass
class Stage:
    name: str
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    evidence: str = ""

    def __post_init__(self) -> None:
        if self.name not in (OBSERVE, *STAGES):
            raise ValueError(f"unknown stage {self.name!r}")
        if self.status not in STATUSES:
            raise ValueError(f"stage {self.name}: status must be one of {', '.join(STATUSES)}, got {self.status!r}")


@dataclass
class Item:
    id: str
    type: str = ""
    title: str = ""
    issue_url: str = ""
    route: dict | None = None
    stages: list[Stage] = field(default_factory=list)
    pr_url: str | None = None
    receipt: dict | None = None
    metrics: dict = field(default_factory=dict)
    suspects: list[str] = field(default_factory=list)  # PR URLs an incident points to

    def stage(self, name: str) -> Stage | None:
        return next((s for s in self.stages if s.name == name), None)

    def done(self, name: str) -> bool:
        stage = self.stage(name)
        return stage is not None and stage.status in DONE

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Item:
        try:
            return cls(**{**data, "stages": [Stage(**s) for s in data.get("stages", [])]})
        except TypeError as exc:
            raise ValueError(f"lifecycle item {data.get('id')!r}: {exc}") from exc


@dataclass
class Run:
    version: int = VERSION
    repo: str = ""
    items: list[Item] = field(default_factory=list)

    def item(self, item_id: str) -> Item | None:
        return next((i for i in self.items if i.id == item_id), None)

    def upsert(self, item: Item) -> None:
        for n, old in enumerate(self.items):
            if old.id == item.id:
                self.items[n] = item
                return
        self.items.append(item)

    def to_dict(self) -> dict:
        return {"version": self.version, "repo": self.repo, "items": [i.to_dict() for i in self.items]}

    @classmethod
    def from_dict(cls, data: dict) -> Run:
        if data.get("version") != VERSION:
            raise ValueError(f"lifecycle.json version {data.get('version')!r} is not {VERSION}")
        return cls(VERSION, data.get("repo", ""), [Item.from_dict(i) for i in data.get("items", [])])


@dataclass
class WorkItem:
    """A GitHub issue as the router, the brief and the prompts see it."""

    id: str
    title: str
    body: str = ""
    labels: list[str] = field(default_factory=list)
    issue_url: str = ""

    @property
    def text(self) -> str:
        return f"{self.title}\n\n{self.body}".strip()

    def to_dict(self) -> dict:
        return asdict(self)


def route_record(decision: object) -> dict:
    """The item's `route` object from a RoutingDecision (DESIGN.md fields only)."""
    backends = {a.backend for a in decision.answers.values()}
    return {
        "lane": decision.lane,
        "work_type": decision.work_type,
        "load_graph": bool(decision.load_graph),
        "abstained": bool(decision.abstained),
        "backend": backends.pop() if len(backends) == 1 else "mixed",
        "probabilities": {name: {label: round(p, 4) for label, p in a.probabilities.items()}
                          for name, a in decision.answers.items()},
    }


def load(path: str | Path) -> Run:
    """The run recorded at path; an empty Run when the file does not exist yet."""
    path = Path(path)
    if not path.exists():
        return Run()
    return Run.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save(run: Run, path: str | Path) -> None:
    """Write the whole run atomically: readers see the old file or the new one, never half."""
    path = Path(path)
    text = json.dumps(run.to_dict(), indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_items(path: str | Path, items: list[Item], repo: str = "") -> Run:
    """Load, upsert items by id, save. Returns the merged run.

    ponytail: no file lock; two runners saving the same file at the same instant can lose
    one update. Add a lock file if items ever run in parallel processes.
    """
    run = load(path)
    if repo:
        run.repo = repo
    for item in items:
        run.upsert(item)
    save(run, path)
    return run
