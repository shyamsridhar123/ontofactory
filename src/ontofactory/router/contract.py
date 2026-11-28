"""Routing contract: typed questions, answers with probabilities, thresholds, abstention.

A choice question is decided when its top probability reaches the choice threshold. A noul
(yes/no) question is decided "yes" at p_yes >= yes, "no" at p_yes <= no, and is undecided
in between. Undecided answers keep their probabilities so the policy can explain itself.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

CHOICE = "choice"
NOUL = "noul"
NOUL_LABELS = ("no", "yes")


@dataclass(frozen=True)
class Question:
    name: str
    type: str
    instructions: str
    criteria: dict[str, str]

    def __post_init__(self) -> None:
        if self.type not in (CHOICE, NOUL):
            raise ValueError(f"question {self.name!r}: type must be 'choice' or 'noul', got {self.type!r}")

    @property
    def labels(self) -> list[str]:
        return list(self.criteria) if self.type == CHOICE else list(NOUL_LABELS)


@dataclass(frozen=True)
class Thresholds:
    choice: float = 0.70
    yes: float = 0.80
    no: float = 0.20


@dataclass
class Answer:
    name: str
    choice: str | None
    probabilities: dict[str, float]
    p_yes: float | None
    decided: bool
    backend: str


def decide_choice(probs: dict[str, float], threshold: float = 0.70) -> str | None:
    """Top label when its probability reaches the threshold, else None (undecided)."""
    if not probs:
        return None
    top = max(probs, key=probs.__getitem__)
    return top if probs[top] >= threshold else None


def decide_noul(p_yes: float, yes: float = 0.80, no: float = 0.20) -> str | None:
    """'yes' when p_yes >= yes, 'no' when p_yes <= no, else None (undecided)."""
    if p_yes >= yes:
        return "yes"
    if p_yes <= no:
        return "no"
    return None


def make_answer(question: Question, probabilities: dict[str, float], backend: str,
                thresholds: Thresholds = Thresholds()) -> Answer:
    """Apply the thresholds to one question's probabilities."""
    if question.type == NOUL:
        p_yes = float(probabilities["yes"])
        choice = decide_noul(p_yes, thresholds.yes, thresholds.no)
        return Answer(question.name, choice, {"yes": p_yes, "no": 1.0 - p_yes}, p_yes,
                      choice is not None, backend)
    probs = {label: float(probabilities.get(label, 0.0)) for label in question.labels}
    choice = decide_choice(probs, thresholds.choice)
    return Answer(question.name, choice, probs, None, choice is not None, backend)


def top_label(probs: dict[str, float]) -> str:
    return max(probs, key=probs.__getitem__)


@dataclass
class RoutingDecision:
    work_item_id: str
    answers: dict[str, Answer]
    lane: str
    work_type: str
    load_graph: bool
    abstained: bool
    reasons: list[str] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)  # what replay needs to recompute it (policy.route fills it)
    lane_source: str | None = None  # the part of the lane policy that set the lane (policy.lane_source)
    router_lane: str | None = None  # the router's own lane, before the keyword rule (policy.decide)
    keyword_lane: str | None = None  # the keyword rule's lane (policy.keyword_lane), when the policy read it

    @property
    def backend(self) -> str:
        """'local', 'md1' or 'rule' when every answer came from one backend, else 'mixed'."""
        used = {a.backend for a in self.answers.values()}
        return next(iter(used)) if len(used) == 1 else "mixed"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> RoutingDecision:
        answers = {name: Answer(**a) for name, a in data["answers"].items()}
        return cls(**{**data, "answers": answers, "reasons": list(data.get("reasons", []))})

    def route_record(self) -> dict:
        """The `route` object of a lifecycle.json item (field names fixed by DESIGN.md)."""
        return {
            "lane": self.lane,
            "work_type": self.work_type,
            "load_graph": self.load_graph,
            "abstained": self.abstained,
            "backend": self.backend,
            "probabilities": {name: {label: round(p, 4) for label, p in a.probabilities.items()}
                              for name, a in self.answers.items()},
        }
