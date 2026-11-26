from pathlib import Path

from ontofactory.pdd.intent import Intent, parse_intent
from ontofactory.pdd.landscape import STATUSES, build_landscape, counts, item_counts
from ontofactory.pdd.mutate import Mutant, MutationReport
from ontofactory.pdd.receipt import render_receipt
from ontofactory.pdd.spec import load_spec
from ontofactory.pdd.verify import ClauseResult, SpecResult, TrustedResult, verify

FIX = Path(__file__).parent / "fixtures" / "pdd"

INTENT = Intent(
    requirements={
        "R1": "Small discounts need no approval.",
        "R2": "Manager band | checked only.",
        "R3": "Director band.",
        "R4": "Forbidden band.",
        "R5": "Monotone, with a trusted role lookup.",
        "R6": "Roles come from Frappe.",
        "R7": "Finance sees who approved.",
    },
    intent_map={"R1": ["C1"], "R2": ["C2"], "R3": ["C3"], "R4": ["C4"], "R5": ["C5", "T1"], "R6": ["T2"]},
)
SPEC_RESULT = SpecResult(
    [
        ClauseResult("C1", "proved", "exhaustive", 10001, requirement="R1"),
        ClauseResult("C2", "checked", "sampled", 2000, requirement="R2"),
        ClauseResult("C3", "refuted", "exhaustive", 2001, {"discount_bp": 2000}, requirement="R3"),
        ClauseResult("C4", "unavailable", "symbolic", requirement="R4", detail="crosshair not found"),
        ClauseResult("C5", "proved", "exhaustive", 10001, requirement="R5"),
        ClauseResult("C9", "proved", "exhaustive", 10001, requirement="R9"),
    ],
    "exhaustive",
    10001,
    0.5,
    200,
    "discount_bp in range(-100, 10101)",
)
TRUSTED = [
    TrustedResult("T1", "frappe.get_roles", "returns the session user's roles", "tests/a.py::t1", "passed"),
    TrustedResult("T2", "frappe.session.user", "is the logged-in user", "tests/a.py::t2", "failed"),
]


def test_landscape_status_is_the_weakest_evidence():
    rows = {r.requirement: r for r in build_landscape(INTENT, SPEC_RESULT, TRUSTED)}
    assert {k: r.status for k, r in rows.items()} == {
        "R1": "proved",
        "R2": "checked",
        "R3": "refuted",
        "R4": "uncovered",  # the only clause had no tool to check it
        "R5": "trusted",  # proved clause plus an assumed boundary
        "R6": "refuted",  # the trusted boundary's test failed
        "R7": "uncovered",  # nothing maps to it
        "R9": "proved",  # named by a clause, missing from intent.md
    }
    assert rows["R9"].wording == "(not stated in intent.md)"
    assert rows["R5"].clauses == ["C5", "T1"]
    assert rows["R1"].evidence == "C1 proved (exhaustive, 10001 inputs)"
    assert rows["R2"].evidence == "C2 checked (sampled, 2000 inputs, not a proof)"
    assert rows["R3"].evidence == "C3 refuted at discount_bp=2000"
    assert rows["R7"].evidence == "no clause or trusted boundary"


def test_mapped_id_without_a_result_is_uncovered():
    rows = build_landscape(Intent({"R1": "x"}, {"R1": ["C1", "T9"]}), SPEC_RESULT, [])
    assert rows[0].status == "uncovered"
    assert "T9 has no result" in rows[0].evidence


def test_receipt_markdown_and_counts():
    survivor = Mutant("M3", "boundary shift", 15, "`2000` -> `2001`", "--- original\n+++ mutant\n-a\n+b")
    report = MutationReport(
        "toy_policy:required_approval", "exhaustive", [survivor, Mutant("M1", "return swap", 14, "d", "", "killed", ["C1"])],
        killed=1, equivalent=0, survived=1, per_clause_kills={"C1": 1, "C5": 0}, vacuous_clauses=["C5"],
    )
    markdown, tally = render_receipt(
        SPEC_RESULT, report, TRUSTED, INTENT, notes=["Approvals in this sandbox are simulated."]
    )
    assert markdown.startswith("## Receipt\n\nApprovals in this sandbox are simulated.\n")
    # per clause and trusted entry, DESIGN.md's keys: refuted C3, unavailable C4 and failed T2 support nothing
    assert tally == {"proved": 3, "checked": 1, "trusted": 1, "uncovered": 3,
                     "requirements": {"proved": 2, "checked": 1, "trusted": 1, "uncovered": 2, "refuted": 2}}
    assert tuple(tally["requirements"]) == STATUSES
    assert "Clauses and trusted entries: 3 proved, 1 checked, 1 trusted, 3 uncovered." in markdown
    assert "| R2 | Manager band \\| checked only. | C2 | checked |" in markdown
    assert "Spec landscape: 2 proved, 1 checked, 1 trusted, 2 uncovered, 2 refuted." in markdown
    assert "| T2 | frappe.session.user | is the logged-in user | tests/a.py::t2 | failed |" in markdown
    assert "2 mutants of `toy_policy:required_approval` (exhaustive): 1 killed, 0 equivalent, 1 survived." in markdown
    assert "Vacuous clauses (kill no mutant): C5." in markdown
    assert "Survivor M3, line 15, boundary shift `2000` -> `2001`:\n```diff\n--- original" in markdown
    *_, last, _, assumptions = markdown.strip().splitlines()
    assert assumptions.startswith("Assumptions: proved and checked hold only if the target is a deterministic, pure")
    assert last.startswith("Not proved: R2 is checked (C2); R3 is refuted (C3); R4 is uncovered (C4);")
    assert "R7 is uncovered (no evidence)" in last
    assert last.endswith("Proofs cover only the declared domain (discount_bp in range(-100, 10101)) where requires() holds.")
    assert "—" not in markdown


def test_receipt_without_runs_says_so():
    markdown, tally = render_receipt(None, None, [], Intent({"R1": "x"}, {}))
    assert "No trusted boundary results." in markdown
    assert "### Mutation check\n\nNot run." in markdown
    assert "\nNot proved: R1 is uncovered (no evidence).\n" in markdown
    assert tally["requirements"] == counts(build_landscape(Intent({"R1": "x"}, {}), None)) == {
        "proved": 0, "checked": 0, "trusted": 0, "uncovered": 1, "refuted": 0,
    }
    assert {k: v for k, v in tally.items() if k != "requirements"} == {
        "proved": 0, "checked": 0, "trusted": 0, "uncovered": 0}


def test_receipt_for_the_fixture_spec_end_to_end():
    spec = load_spec(FIX / "contracts.py", root=FIX)
    intent = parse_intent((FIX / "intent.md").read_text(encoding="utf-8"))
    trusted = [TrustedResult(t.id, t.guards, t.assumes, t.test, "passed") for t in spec.trusted_entries]
    markdown, tally = render_receipt(verify(spec), None, trusted, intent)
    assert tally == {"proved": 5, "checked": 0, "trusted": 1, "uncovered": 0,
                     "requirements": {"proved": 5, "checked": 0, "trusted": 1, "uncovered": 0, "refuted": 0}}
    assert "| R6 | Approver roles come from Frappe for the session user. | T1 | trusted |" in markdown
    assert "Not proved: R6 is trusted (T1)." in markdown


def test_clause_level_counts_count_a_mapped_id_without_a_result_as_uncovered():
    intent = Intent({"R1": "x", "R2": "y"}, {"R1": ["C1", "C2"], "R2": ["T9"]})
    result = SpecResult([ClauseResult("C1", "proved", "exhaustive", requirement="R1"),
                         ClauseResult("C2", "proved", "exhaustive", requirement="R1")], "exhaustive", 1)
    assert item_counts(intent, result, []) == {"proved": 2, "checked": 0, "trusted": 0, "uncovered": 1}


def test_untested_clauses_are_named_and_never_reported_as_none_vacuous():
    report = MutationReport("toy:passthrough", "exhaustive", [], killed=0, equivalent=0, survived=0,
                            per_clause_kills={"C1": 0}, vacuous_clauses=[], note="no mutation sites in the target",
                            untested_clauses=["C1"])
    markdown, _ = render_receipt(None, report, [], Intent({"R1": "x"}, {"R1": ["C1"]}))
    assert "Kills per clause: C1 0." in markdown
    assert "Not tested by mutation, because no mutant changed the target's behaviour: C1." in markdown
