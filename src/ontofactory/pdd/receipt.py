"""PR-body receipt (markdown) and the counts lifecycle.json stores under "receipt"."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from .intent import Intent
from .landscape import ITEM_STATUSES, STATUSES, LandscapeRow, build_landscape, counts, item_counts
from .mutate import MutationReport
from .verify import SpecResult, TrustedResult

MAX_SURVIVORS_SHOWN = 10
ASSUMPTIONS = ("Assumptions: proved and checked hold only if the target is a deterministic, pure function "
               "(no environment, settings, clock or other hidden state), and only if the code under test does "
               "not tamper with the verifier, which imports and runs it in its own process.")


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|") or "-"


def render_receipt(
    spec_result: SpecResult | None,
    mutation_report: MutationReport | None,
    trusted_results: Iterable[TrustedResult],
    intent: Intent,
    *,
    notes: Sequence[str] = (),
    rewritten: Sequence[tuple[str, int, str, str]] = (),
) -> tuple[str, dict]:
    """Return (markdown, counts). Counts are per ensures clause and trusted entry, under the keys
    docs/DESIGN.md gives lifecycle.json: proved, checked, trusted, uncovered; "requirements" holds
    the per-requirement tally (proved, checked, trusted, uncovered, refuted). ``notes`` are printed
    under the heading (for example that sandbox approvals are simulated). ``rewritten`` lists the
    requirements a decision card may have rewritten (pdd.intent.rewrites), flagged for the issue author."""
    trusted_results = list(trusted_results)
    rows = build_landscape(intent, spec_result, trusted_results)
    tally = counts(rows)
    items = item_counts(intent, spec_result, trusted_results)
    out = ["## Receipt", ""]
    if notes:
        out += [*notes, ""]
    out += ["| Requirement | Wording | Clauses | Status | Evidence |", "| --- | --- | --- | --- | --- |"]
    out += [
        f"| {r.requirement} | {_cell(r.wording)} | {_cell(', '.join(r.clauses))} | {r.status} "
        f"| {_cell(r.evidence)} |"
        for r in rows
    ]
    out += ["", "Spec landscape: " + ", ".join(f"{tally[s]} {s}" for s in STATUSES) + "."]
    out.append("Clauses and trusted entries: " + ", ".join(f"{items[s]} {s}" for s in ITEM_STATUSES) + ".")
    if spec_result is not None:
        out.append(_verification_line(spec_result))
    out += _rewritten_section(rewritten, intent)
    out += ["", "### Trusted boundaries", "", *_trusted_section(trusted_results)]
    out += ["", "### Mutation check", "", *_mutation_section(mutation_report)]
    out += ["", _not_proved(rows, spec_result), "", ASSUMPTIONS]
    return "\n".join(out) + "\n", {**items, "requirements": tally}


def _rewritten_section(rewritten: Sequence[tuple[str, int, str, str]], intent: Intent) -> list[str]:
    if not rewritten:
        return []
    out = ["", "### Requirements a decision card changed", "",
           "The issue author accepts each change below, or asks for the requirement as written: the approver of "
           "record answered these cards, not the person who asked for the work. A card counts when its answer is not "
           "the option the planner recommended as its reading of the request.", "",
           "| Requirement | Wording | Card | Answer | Why |", "| --- | --- | --- | --- | --- |"]
    return out + [f"| {rid} | {_cell(intent.requirements.get(rid, '(not stated in intent.md)'))} | D{number} "
                  f"| {_cell(answer)} | {_cell(why)} |" for rid, number, answer, why in rewritten]


def _verification_line(r: SpecResult) -> str:
    line = f"Verification: {r.method_used}"
    if r.inputs_checked or r.inputs_skipped:
        line += f", {r.inputs_checked} inputs checked, {r.inputs_skipped} skipped by requires()"
    if r.domain:
        line += f", domain {r.domain}"
    return line + f", {r.duration_s:.2f} s."


def _trusted_section(results: list[TrustedResult]) -> list[str]:
    if not results:
        return ["No trusted boundary results."]
    out = ["| Id | Guards | Assumes | Test | Result |", "| --- | --- | --- | --- | --- |"]
    out += [
        f"| {t.id} | {_cell(t.guards)} | {_cell(t.assumes)} | {_cell(t.test)} | {t.status} |" for t in results
    ]
    return out


def _mutation_section(m: MutationReport | None) -> list[str]:
    if m is None:
        return ["Not run."]
    score = "n/a" if m.score is None else f"{m.score:.2f}"
    out = [
        f"{len(m.mutants)} mutants of `{m.target}` ({m.method}): {m.killed} killed, "
        f"{m.equivalent} equivalent, {m.survived} survived. Score {score} (killed / non-equivalent).",
        "Kills per clause: " + (", ".join(f"{c} {n}" for c, n in m.per_clause_kills.items()) or "none") + ".",
        "Vacuous clauses (kill no mutant): " + (", ".join(m.vacuous_clauses) or "none") + ".",
    ]
    if m.untested_clauses:
        out.append("Not tested by mutation, because no mutant changed the target's behaviour: "
                   + ", ".join(m.untested_clauses) + ".")
    if m.baseline_failures:
        out.append("Clauses failing on the original, left out of kills: " + ", ".join(m.baseline_failures) + ".")
    if m.note:
        out.append(f"Note: {m.note}.")
    for mutant in m.survivors[:MAX_SURVIVORS_SHOWN]:
        out += ["", f"Survivor {mutant.id}, line {mutant.line}, {mutant.operator} {mutant.description}:"]
        out += ["```diff", mutant.diff, "```"]
    hidden = len(m.survivors) - MAX_SURVIVORS_SHOWN
    if hidden > 0:
        out += ["", f"{hidden} more surviving mutants not shown."]
    return out


def _not_proved(rows: list[LandscapeRow], spec_result: SpecResult | None) -> str:
    gaps = [
        f"{r.requirement} is {r.status} ({', '.join(r.clauses) or 'no evidence'})"
        for r in rows
        if r.status != "proved"
    ]
    line = "Not proved: " + ("; ".join(gaps) if gaps else "none of the stated requirements") + "."
    if spec_result is not None and any(r.status == "proved" for r in rows):
        line += f" Proofs cover only the declared domain ({spec_result.domain}) where requires() holds."
    return line


receipt = render_receipt  # name used in docs/DESIGN.md
