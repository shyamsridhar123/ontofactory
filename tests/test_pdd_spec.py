import sys
from pathlib import Path

import pytest

from ontofactory.pdd.spec import Clause, Spec, finite, floats, ints, load_spec, sampled_from, subsets

FIX = Path(__file__).parent / "fixtures" / "pdd"


def test_subsets_lists_every_subset_smallest_first_in_given_order():
    assert subsets(["a", "b", "c"]) == [
        (), ("a",), ("b",), ("c",), ("a", "b"), ("a", "c"), ("b", "c"), ("a", "b", "c"),
    ]


@pytest.mark.parametrize(
    "make",
    [lambda: finite([]), lambda: sampled_from([]), lambda: ints(5, 1), lambda: floats(0, float("inf"))],
)
def test_domain_constructors_reject_empty_or_bad_bounds(make):
    with pytest.raises(ValueError):
        make()


def test_domain_takes_only_declared_domain_objects():
    with pytest.raises(TypeError):
        Spec("toy_policy:required_approval").domain(discount_bp=range(3))


def test_finite_size_counts_only_declared_finite_domains():
    spec = Spec("toy_policy:may_approve")
    spec.domain(discount_bp=finite(range(10)), roles=finite(subsets(["Sales Manager", "Sales Director"])))
    assert spec.finite_size == 40
    assert len(list(spec.inputs())) == 40
    assert next(iter(spec.inputs())) == {"discount_bp": 0, "roles": ()}
    spec.domain(is_creator=sampled_from([False, True]))
    assert spec.finite_size is None  # sampled_from is a strategy, never enumerated as a proof
    spec.domain(is_creator=finite([False, True]))
    assert spec.finite_size == 80
    spec.domain(extra=ints(0, 3))
    assert spec.finite_size is None


def test_ids_are_unique_across_clauses_and_trusted_entries():
    spec = Spec("toy_policy:required_approval")
    spec.ensures("C1", requirement="R1", text="x")(lambda result: True)
    with pytest.raises(ValueError):
        spec.ensures("C1", requirement="R2", text="y")(lambda result: True)
    with pytest.raises(ValueError, match="duplicate"):
        spec.trusted("C1", guards="g", assumes="a", test="tests/t.py::x")


@pytest.mark.parametrize("test", ["", "tests", "tests/test_x.py", "tests/test_x.py::", "::test_x",
                                  "tests/test_x.py::test a"])
def test_trusted_entry_must_name_one_test(test):
    spec = Spec("toy_policy:required_approval")
    with pytest.raises(ValueError, match="must name one test"):
        spec.trusted("T1", guards="g", assumes="a", test=test)
    spec.trusted("T1", guards="g", assumes="a", test="larkspur/tests/test_x.py::TestX::test_y")
    assert spec.trusted_entries[0].test == "larkspur/tests/test_x.py::TestX::test_y"


def test_target_must_name_module_and_function():
    with pytest.raises(ValueError):
        Spec("toy_policy")


def test_clause_receives_only_the_inputs_it_declares():
    seen = {}

    def needs_result_only(result):
        seen["args"] = result
        return result == 3

    clause = Clause("C1", needs_result_only)
    assert clause.holds({"a": 1, "b": 2}, result=3)
    assert seen["args"] == 3

    relational = Clause("C2", lambda call, a: call(a) == a + 1, relational=True)
    assert relational.holds({"a": 1, "b": 2}, call=lambda x: x + 1)
    takes_all = Clause("C3", lambda **kw: kw == {"a": 1, "result": 5})
    assert takes_all.holds({"a": 1}, result=5)


def test_load_spec_reads_contracts_and_resolves_target_from_root():
    before = list(sys.path)
    spec = load_spec(FIX / "contracts.py", root=FIX)
    assert sys.path == before  # root is only on sys.path during the import
    assert spec.item == "TOY-1"
    assert spec.path == (FIX / "contracts.py").resolve()
    assert [c.id for c in spec.requires_clauses] == ["P1"]
    assert [(c.id, c.requirement) for c in spec.ensures_clauses] == [
        ("C1", "R1"), ("C2", "R2"), ("C3", "R3"), ("C4", "R4"), ("C5", "R5"),
    ]
    assert spec.ensures_clauses[4].relational
    assert [t.id for t in spec.trusted_entries] == ["T1"]
    fn = spec.resolve()
    assert fn(1500) == "manager"
    assert spec.describe_domain() == "discount_bp in range(-100, 10101)"


def test_load_spec_needs_a_module_level_spec(tmp_path):
    path = tmp_path / "contracts.py"
    path.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no module-level Spec"):
        load_spec(path)
