import sys
from pathlib import Path

import pytest

from ontofactory.pdd.mutate import function_ast, mutation_check
from ontofactory.pdd.spec import Spec, finite, ints, load_spec, subsets

FIX = Path(__file__).parent / "fixtures" / "pdd"
OPERATORS = {"comparison swap", "boundary shift", "and/or swap", "not removal", "return swap", "branch deletion"}


@pytest.fixture(scope="module")
def full():
    return mutation_check(load_spec(FIX / "contracts.py", root=FIX))


@pytest.fixture(scope="module")
def weak():
    return mutation_check(load_spec(FIX / "weak_contracts.py", root=FIX))


def reference_may_approve(discount_bp, roles, is_creator):
    if discount_bp > 3500:
        return False
    if discount_bp <= 1000:
        return True
    if is_creator:
        return False
    needed = "Sales Manager" if discount_bp <= 2000 else "Sales Director"
    return needed in roles or "Sales Director" in roles


def may_approve_spec():
    spec = Spec("toy_policy:may_approve", item="TOY-2", root=FIX)
    spec.domain(
        discount_bp=finite([0, 1000, 1001, 2000, 2001, 3500, 3501]),
        roles=finite(subsets(["Sales Manager", "Sales Director"])),
        is_creator=finite([False, True]),
    )
    spec.ensures("C1", requirement="R7", text="matches the approval table")(
        lambda discount_bp, roles, is_creator, result: result == reference_may_approve(discount_bp, roles, is_creator)
    )
    return spec


def test_full_spec_kills_every_non_equivalent_mutant(full):
    assert full.method == "exhaustive"
    assert (len(full.mutants), full.killed, full.equivalent, full.survived) == (32, 30, 2, 0)
    assert full.score == 1.0
    assert full.vacuous_clauses == []
    assert full.baseline_failures == []
    assert set(full.per_clause_kills) == {"C1", "C2", "C3", "C4", "C5"}
    assert all(n > 0 for n in full.per_clause_kills.values())


def test_equivalent_mutants_are_the_unreachable_guard_changes(full):
    equivalent = [m for m in full.mutants if m.status == "equivalent"]
    assert {m.line for m in equivalent} == {11}  # `if discount_bp < 0:` never fires where requires() holds
    assert {m.description for m in equivalent} == {"`0` -> `-1`", "if-body deleted (pass)"}


def test_a_crashing_mutant_is_killed_without_crediting_a_clause(full):
    (mutant,) = [m for m in full.mutants if m.line == 11 and m.description == "`<` -> `<=`"]
    assert (mutant.status, mutant.crashed, mutant.killed_by) == ("killed", True, [])


def test_boundary_mutant_is_killed_by_the_clause_for_that_band(full):
    (mutant,) = [m for m in full.mutants if m.description == "`2000` -> `2001`"]
    assert mutant.killed_by == ["C3"]
    assert "-    if discount_bp <= 2000:" in mutant.diff
    assert "+    if discount_bp <= 2001:" in mutant.diff


def test_weak_spec_shows_its_vacuous_clause_and_survivors(weak):
    assert weak.vacuous_clauses == ["C9"]
    assert weak.per_clause_kills == {"C1": 7, "C9": 0}
    assert weak.survived == 20 and weak.equivalent == 2
    assert weak.score == pytest.approx(10 / 30)
    (survivor,) = [m for m in weak.survivors if m.description == "`2000` -> `2001`"]
    assert survivor.diff.startswith("--- original\n+++ mutant\n@@")
    assert "+    if discount_bp <= 2001:" in survivor.diff
    assert all(m.status == "survived" and m.diff for m in weak.survivors)


def test_mutants_never_touch_the_target_module(full):
    module = sys.modules["toy_policy"]
    spec = load_spec(FIX / "contracts.py", root=FIX)
    original = spec.resolve()
    assert original is module.required_approval
    mutation_check(spec, method="sampled", examples=50)
    assert module.required_approval is original
    assert original(1500) == "manager"


def test_operators_cover_booleans_negation_and_module_globals(full):
    report = mutation_check(may_approve_spec())
    ops = {m.operator for m in report.mutants}
    assert {"and/or swap", "not removal", "comparison swap", "branch deletion"} <= ops
    assert ops | {m.operator for m in full.mutants} == OPERATORS
    # mutants call required_approval and TIER_ROLE from the copied module globals
    assert any(m.killed_by == ["C1"] and not m.crashed for m in report.mutants)
    assert report.survived == 0
    assert report.score == 1.0


def test_clause_failing_on_the_original_is_left_out_of_kills():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=finite(range(0, 4001, 250)))
    spec.ensures("C1", requirement="R1", text="10.00% or less needs no approval")(
        lambda discount_bp, result: discount_bp > 1000 or result == "none"
    )
    spec.ensures("C2", requirement="R2", text="wrong on purpose")(lambda result: result == "none")
    report = mutation_check(spec)
    assert report.baseline_failures == ["C2"]
    assert set(report.per_clause_kills) == {"C1"}
    assert "C2" not in report.vacuous_clauses


def test_symbolic_request_runs_mutants_with_auto():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=finite(range(0, 4001, 250)))
    spec.ensures("C1", requirement="R1", text="x")(lambda discount_bp, result: discount_bp > 1000 or result == "none")
    report = mutation_check(spec, method="symbolic")
    assert report.method == "exhaustive"
    assert "symbolic does not run per mutant" in report.note


def test_equivalence_is_judged_on_the_whole_declared_domain_even_when_kills_were_sampled():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=finite(range(0, 4001, 250)))
    spec.ensures("C1", requirement="R1", text="x")(lambda discount_bp, result: discount_bp > 1000 or result == "none")
    report = mutation_check(spec, method="sampled", examples=5)
    assert report.method == "sampled"
    equivalent = [m.description for m in report.mutants if m.status == "equivalent"]
    # a step-250 domain never contains 1001, 2001 or 3501, so those shifts are invisible to it
    assert sorted(equivalent) == sorted(
        ["`0` -> `-1`", "if-body deleted (pass)", "`1000` -> `1001`", "`2000` -> `2001`", "`3500` -> `3501`"]
    )


def test_non_finite_domain_never_marks_mutants_equivalent():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=ints(0, 10000))
    spec.ensures("C1", requirement="R1", text="x")(lambda discount_bp, result: discount_bp > 1000 or result == "none")
    report = mutation_check(spec, method="sampled", examples=200)
    assert report.method == "sampled"
    assert report.equivalent == 0
    assert any(m.description == "`0` -> `-1`" for m in report.survivors)


def test_mutation_needs_a_module_level_function():
    def outer():
        def inner(x):
            return x > 1

        return inner

    with pytest.raises(ValueError, match="module-level"):
        function_ast(outer())


def module_spec(tmp_path, source, target, domain):
    name = f"mut_{tmp_path.name}"  # unique: the target is imported into this process
    (tmp_path / f"{name}.py").write_text(source, encoding="utf-8")
    spec = Spec(f"{name}:{target}", root=tmp_path)
    spec.domain(**domain)
    return spec


def test_all_equivalent_mutants_leave_the_clause_untested_not_vacuous(tmp_path):
    spec = module_spec(tmp_path, "def passthrough(x):\n    scale = 10\n    scale = scale - 1\n    return x\n",
                       "passthrough", {"x": finite(range(0, 10))})
    spec.ensures("C1", requirement="R1", text="returns its input")(lambda x, result: result == x)
    report = mutation_check(spec)
    assert report.mutants and report.equivalent == len(report.mutants) and report.score is None
    assert report.vacuous_clauses == [] and report.untested_clauses == ["C1"]
    assert "every mutant is equivalent" in report.note


def test_a_target_with_no_mutation_site_leaves_every_clause_untested(tmp_path):
    source = "APPROVER = {'small': 'none', 'medium': 'manager', 'large': 'director'}\n\n\n" \
             "def required_approval(band):\n    return APPROVER[band]\n"
    spec = module_spec(tmp_path, source, "required_approval", {"band": finite(["small", "medium", "large"])})
    spec.ensures("C1", requirement="R1", text="always true")(lambda result: True)
    report = mutation_check(spec)
    assert report.mutants == [] and report.per_clause_kills == {"C1": 0}
    assert report.vacuous_clauses == [] and report.untested_clauses == ["C1"]
    assert "no mutation sites" in report.note
