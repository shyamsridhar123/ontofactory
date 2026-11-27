"""Spec landscape: one row per requirement with the evidence behind it.

A requirement's status is its weakest evidence item: refuted < uncovered < trusted <
checked < proved. Items come from the intent map plus each clause's own requirement.
A clause or trusted id without a result counts as uncovered, so partial evidence never
reads as more than it is.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass

from .intent import Intent
from .verify import ClauseResult, SpecResult, TrustedResult

STATUSES = ("proved", "checked", "trusted", "uncovered", "refuted")
ITEM_STATUSES = STATUSES[:4]  # per clause and trusted entry (lifecycle.json "receipt")
_RANK = {"refuted": 0, "uncovered": 1, "trusted": 2, "checked": 3, "proved": 4}
_CLAUSE_STATUS = {"proved": "proved", "checked": "checked", "refuted": "refuted", "error": "refuted"}
_TRUSTED_STATUS = {"passed": "trusted", "listed": "trusted", "failed": "refuted"}


@dataclass
class LandscapeRow:
    requirement: str
    wording: str
    clauses: list[str]
    status: str  # proved | checked | trusted | uncovered | refuted
    evidence: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def describe_clause(r: ClauseResult) -> str:
    """One-line evidence for a clause result, e.g. 'C1 proved (exhaustive, 10001 inputs)'."""
    if r.status in ("refuted", "error"):
        where = f" at {format_input(r.counterexample)}" if r.counterexample else ""
        why = f": {r.detail}" if r.detail else ""
        return f"{r.clause} {r.status}{where}{why}"
    if r.status == "unavailable":
        return f"{r.clause} unavailable: {r.detail}"
    how = [r.method]
    if r.inputs_checked:
        how.append(f"{r.inputs_checked} inputs")
    if r.detail:
        how.append(r.detail)
    if r.status == "checked":
        how.append("not a proof")
    return f"{r.clause} {r.status} ({', '.join(how)})"


def format_input(inputs: dict[str, object]) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in inputs.items())


def _evidence(
    item: str, results: dict[str, ClauseResult], trusted: dict[str, TrustedResult]
) -> tuple[str, str]:
    if item in results:
        r = results[item]
        return _CLAUSE_STATUS.get(r.status, "uncovered"), describe_clause(r)
    if item in trusted:
        t = trusted[item]
        text = f"{t.id} assumes {t.guards} {t.assumes}; test {t.test} {t.status}"
        return _TRUSTED_STATUS.get(t.status, "uncovered"), text
    return "uncovered", f"{item} has no result"


def build_landscape(
    intent: Intent, spec_result: SpecResult | None, trusted_results: Iterable[TrustedResult] = ()
) -> list[LandscapeRow]:
    results = {r.clause: r for r in (spec_result.clause_results if spec_result else [])}
    trusted = {t.id: t for t in trusted_results}
    items: dict[str, list[str]] = {req: list(ids) for req, ids in intent.intent_map.items()}
    for r in results.values():
        if r.requirement and r.clause not in items.setdefault(r.requirement, []):
            items[r.requirement].append(r.clause)
    wording = dict(intent.requirements)
    for req in items:
        wording.setdefault(req, "(not stated in intent.md)")
    rows = []
    for req, text in wording.items():
        ids = items.get(req, [])
        found = [_evidence(i, results, trusted) for i in ids]
        status = min((s for s, _ in found), key=_RANK.__getitem__, default="uncovered")
        evidence = "; ".join(e for _, e in found) or "no clause or trusted boundary"
        rows.append(LandscapeRow(req, text, ids, status, evidence))
    return rows


def counts(rows: Iterable[LandscapeRow]) -> dict[str, int]:
    rows = list(rows)
    return {s: sum(r.status == s for r in rows) for s in STATUSES}


def item_counts(
    intent: Intent, spec_result: SpecResult | None, trusted_results: Iterable[TrustedResult] = ()
) -> dict[str, int]:
    """Counts per ensures clause and trusted entry, the lifecycle.json "receipt" (docs/DESIGN.md):
    proved, checked, trusted, uncovered. Every clause and trusted id with a result or named in the
    intent map counts once; a refuted, erroring, unavailable or missing one supports nothing, so it
    counts as uncovered."""
    results = {r.clause: r for r in (spec_result.clause_results if spec_result else [])}
    trusted = {t.id: t for t in trusted_results}
    ids = dict.fromkeys([*results, *trusted, *(i for mapped in intent.intent_map.values() for i in mapped)])
    tally = dict.fromkeys(ITEM_STATUSES, 0)
    for item in ids:
        status = _evidence(item, results, trusted)[0]
        tally[status if status in tally else "uncovered"] += 1
    return tally
