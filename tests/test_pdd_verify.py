import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.pdd.spec import Spec, finite, ints, load_spec, subsets
from ontofactory.pdd.verify import (
    PYTEST_FLAGS,
    SRC_DIR,
    crosshair_module,
    outcome,
    parse_crosshair,
    run_trusted_tests,
    verify,
)

FIX = Path(__file__).parent / "fixtures" / "pdd"
V = importlib.import_module("ontofactory.pdd.verify")  # the package attribute is the verify() function


def full_spec():
    return load_spec(FIX / "contracts.py", root=FIX)


def statuses(result):
    return {r.clause: r.status for r in result.clause_results}


def off_by_one(discount_bp):
    if discount_bp <= 1000:
        return "none"
    if discount_bp < 2000:  # the policy says up to and including 20.00%
        return "manager"
    if discount_bp <= 3500:
        return "director"
    return "forbidden"


def manager_for_everything(discount_bp):
    return "none" if discount_bp <= 1000 else "manager"


def test_exhaustive_proves_full_spec_and_counts_skipped_inputs():
    result = verify(full_spec())
    assert result.method_used == "exhaustive"
    assert statuses(result) == dict.fromkeys(["C1", "C2", "C3", "C4", "C5"], "proved")
    assert result.inputs_checked == 10001
    assert result.inputs_skipped == 200  # -100..-1 and 10001..10100 fail requires()
    assert all(r.inputs_checked == 10001 for r in result.clause_results)
    assert result.domain == "discount_bp in range(-100, 10101)"


def test_exhaustive_reports_the_boundary_counterexample():
    result = verify(full_spec(), fn=off_by_one)
    assert statuses(result) == {"C1": "proved", "C2": "refuted", "C3": "proved", "C4": "proved", "C5": "proved"}
    refuted = result.clause_results[1]
    assert refuted.counterexample == {"discount_bp": 2000}
    assert refuted.requirement == "R2"


def test_clause_that_raises_is_error_with_its_input():
    spec = Spec("toy_policy:required_approval")
    spec.domain(x=finite(range(-2, 3)))
    spec.ensures("C1", requirement="R1", text="1/x is bounded")(lambda x, result: 1 / x > -10)
    (res,) = verify(spec, fn=lambda x: x).clause_results
    assert (res.status, res.counterexample, res.target_raised) == ("error", {"x": 0}, False)
    assert res.detail.startswith("ZeroDivisionError")


def test_target_raising_on_a_valid_input_is_error_marked_as_the_target():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=finite(range(-3, 3)))
    spec.ensures("C1", requirement="R1", text="small discounts need no approval")(lambda result: result == "none")
    (res,) = verify(spec).clause_results
    assert (res.status, res.counterexample, res.target_raised) == ("error", {"discount_bp": -3}, True)
    assert "ValueError: discount cannot be negative" in res.detail


def test_requires_that_admits_nothing_is_an_error_not_a_proof():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=finite(range(0, 10)))
    spec.requires("P1")(lambda discount_bp: discount_bp > 100)
    spec.ensures("C1", requirement="R1", text="anything")(lambda result: True)
    result = verify(spec)
    assert (result.inputs_checked, result.inputs_skipped) == (0, 10)
    assert result.clause_results[0].status == "error"
    assert "no input satisfied requires()" in result.clause_results[0].detail


def test_property_results_are_checked_never_proved():
    result = verify(full_spec(), method="property", examples=300)
    assert result.method_used == "property"
    assert set(statuses(result).values()) == {"checked"}
    assert 0 < result.inputs_checked + result.inputs_skipped <= 300


def test_sampled_is_checked_deterministic_and_finds_coarse_bugs():
    first = verify(full_spec(), method="sampled", examples=500, seed=7, fn=manager_for_everything)
    again = verify(full_spec(), method="sampled", examples=500, seed=7, fn=manager_for_everything)
    assert first.method_used == "sampled"
    assert statuses(first) == {"C1": "checked", "C2": "checked", "C3": "refuted", "C4": "refuted", "C5": "checked"}
    assert first.clause_results[2].counterexample == again.clause_results[2].counterexample
    assert 2000 < first.clause_results[2].counterexample["discount_bp"] <= 3500
    assert (first.inputs_checked, first.inputs_skipped) == (again.inputs_checked, again.inputs_skipped)


def test_auto_prefers_exhaustive_then_property_then_sampled(monkeypatch):
    assert verify(full_spec(), max_exhaustive=100, examples=50).method_used == "property"
    monkeypatch.setattr(V, "has_hypothesis", lambda: False)
    assert verify(full_spec(), max_exhaustive=100, examples=50).method_used == "sampled"
    assert verify(full_spec()).method_used == "exhaustive"


def test_property_is_unavailable_without_hypothesis(monkeypatch):
    monkeypatch.setattr(V, "has_hypothesis", lambda: False)
    result = verify(full_spec(), method="property")
    assert set(statuses(result).values()) == {"unavailable"}
    assert "hypothesis" in result.clause_results[0].detail


def test_exhaustive_refuses_a_non_finite_domain():
    spec = Spec("toy_policy:required_approval", root=FIX)
    spec.domain(discount_bp=ints(0, 10000))
    with pytest.raises(ValueError, match="exhaustive"):
        verify(spec, method="exhaustive")


# ---------------------------------------------------------------- symbolic

ROLE_CONTRACTS = '''
from ontofactory.pdd.spec import Spec, finite, subsets

spec = Spec(target="toy_policy:may_approve", item="TOY-2")
spec.domain(
    discount_bp=finite([500, 1500, 3000, 4000]),
    roles=finite(subsets(["Sales Manager", "Sales Director"])),
    is_creator=finite([False, True]),
)


@spec.ensures("C1", requirement="R7", text="a creator never approves a discount that needs approval")
def c1(discount_bp, is_creator, result):
    return not (is_creator and discount_bp > 1000) or not result
'''


def role_spec(tmp_path):
    path = tmp_path / "contracts.py"
    path.write_text(ROLE_CONTRACTS, encoding="utf-8")
    return load_spec(path, root=FIX)


def test_symbolic_is_unavailable_without_crosshair(monkeypatch):
    monkeypatch.setattr(V.shutil, "which", lambda *_: None)
    result = verify(full_spec(), method="symbolic")
    assert set(statuses(result).values()) == {"unavailable"}
    assert "crosshair not found" in result.clause_results[0].detail


def test_generated_crosshair_module_matches_in_process_semantics(tmp_path):
    spec = role_spec(tmp_path)
    source, post_lines, params = crosshair_module(spec)
    assert params == ["discount_bp__i", "roles__i", "is_creator__i"]
    assert "pre: 0 <= discount_bp__i < 4 and 0 <= roles__i < 4 and 0 <= is_creator__i < 2" in source
    assert source.splitlines()[min(post_lines) - 1].strip() == "post: __return__"
    module_path = tmp_path / "pdd_crosshair_check.py"
    module_path.write_text(source, encoding="utf-8")
    loader = importlib.util.spec_from_file_location("pdd_crosshair_check_test", module_path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    fn, clause = spec.resolve(), spec.ensures_clauses[0]
    for i in range(4):
        for j in range(4):
            for k in range(2):
                inputs = {
                    "discount_bp": [500, 1500, 3000, 4000][i],
                    "roles": subsets(["Sales Manager", "Sales Director"])[j],
                    "is_creator": [False, True][k],
                }
                assert module.pdd_check_0(i, j, k) == clause.holds(inputs, result=fn(**inputs))


def test_symbolic_maps_crosshair_report_back_to_clauses(monkeypatch, tmp_path):
    tool = tmp_path / "crosshair.exe"
    tool.write_text("", encoding="utf-8")
    spec = full_spec()
    _, post_lines, _ = crosshair_module(spec)
    line = {cid: n for n, cid in post_lines.items()}
    calls = []

    def fake_run(argv, **kwargs):
        module = Path(argv[-1])
        calls.append((argv, kwargs, module.read_text(encoding="utf-8")))
        out = "\n".join([
            f"{module}:{line['C1']}: info: Confirmed over all paths.",
            f"{module}:{line['C2']}: info: Not confirmed.",
            f"{module}:{line['C3']}: error: false when calling pdd_check_2(2000) (which returns False)",
            f"{FIX / 'toy_policy.py'}:12: error: ValueError: boom when calling pdd_check_3(5)",
        ])
        return subprocess.CompletedProcess(argv, 1, stdout=out, stderr="")

    monkeypatch.setattr(V.subprocess, "run", fake_run)
    result = verify(spec, method="symbolic", crosshair=str(tool), timeout=5)
    # "Confirmed over all paths" is still checked: DESIGN.md never counts symbolic search as a proof
    assert statuses(result) == {"C1": "checked", "C2": "checked", "C3": "refuted", "C4": "error", "C5": "error"}
    by_id = {r.clause: r for r in result.clause_results}
    assert by_id["C1"].detail == "all paths explored" and by_id["C2"].detail == "paths not exhausted"
    assert by_id["C3"].counterexample == {"discount_bp": 2000}
    assert by_id["C4"].counterexample == {"discount_bp": 5}
    assert "reported nothing" in by_id["C5"].detail
    (argv, kwargs, source), = calls
    assert argv[0] == str(tool.resolve())
    assert argv[1:5] == ["check", "--analysis_kind", "PEP316", "--report_all"]
    assert SRC_DIR in kwargs["env"]["PYTHONPATH"]
    assert "load_spec(" in source and source.count("post: __return__") == 5


def test_crosshair_counterexample_maps_indices_back_to_domain_values(tmp_path):
    spec = role_spec(tmp_path)
    _, post_lines, params = crosshair_module(spec)
    out = "x.py:9: error: false when calling pdd_check_0(1, 2, 1) (which returns False)"
    (res,) = parse_crosshair(spec, out, "", post_lines, params).clause_results
    assert res.status == "refuted"
    assert res.counterexample == {"discount_bp": 1500, "roles": ("Sales Director",), "is_creator": True}


# ---------------------------------------------------------------- determinism

def test_a_target_that_answers_differently_on_a_second_call_is_an_error():
    calls = []

    def flaky(x):
        calls.append(x)
        return len(calls) % 2 == 0  # reads hidden state: the call count

    spec = Spec("toy_policy:required_approval")
    spec.domain(x=finite(range(0, 3)))
    spec.ensures("C1", requirement="R1", text="any boolean")(lambda result: result in (True, False))
    (res,) = verify(spec, fn=flaky).clause_results
    assert (res.status, res.counterexample) == ("error", {"x": 0})
    assert res.detail == "the target is not deterministic: two calls with the same input gave False, then True"
    (res,) = verify(spec, method="sampled", examples=5, fn=flaky).clause_results
    assert res.status == "checked"  # only exhaustive claims proved, so only it pays for the second call


# ---------------------------------------------------------------- verus

def test_verus_never_proves_a_python_target_even_when_the_crate_names_the_clause(monkeypatch, tmp_path):
    (tmp_path / "crate" / "src").mkdir(parents=True)
    (tmp_path / "crate" / "src" / "main.rs").write_text("fn main() {}\n// TODO: prove C1 later\n", encoding="utf-8")
    spec = Spec("toy_policy:required_approval", verus_crate=str(tmp_path / "crate"))
    spec.ensures("C1", requirement="R1", text="x")(lambda result: True)
    monkeypatch.setattr(V.subprocess, "run", lambda *a, **k: pytest.fail("verus must not run for a Python target"))
    (res,) = verify(spec, method="verus").clause_results
    assert res.status == "unavailable"
    assert "Verus proves Rust code" in res.detail and "toy_policy:required_approval is a Python function" in res.detail


# ---------------------------------------------------------------- trusted boundaries

def summary(line, code):
    return subprocess.CompletedProcess([], code, stdout=f"tests/t.py .\n{line}\n", stderr="")


def test_run_trusted_tests_reads_the_outcome_not_only_the_exit_code(monkeypatch, tmp_path):
    outcomes = {
        "ok": summary("1 passed in 0.01s", 0), "params": summary("3 passed, 1 warning in 0.1s", 0),
        "bad": summary("1 failed in 0.01s", 1), "skip": summary("1 skipped in 0.01s", 0),
        "xfail": summary("1 xfailed in 0.01s", 0), "gone": summary("no tests ran in 0.01s", 5),
        "importerror": summary("1 error in 0.20s", 2),
        "nopytest": subprocess.CompletedProcess([], 1, "", "C:/py/python.exe: No module named pytest"),
    }
    spec = Spec("toy_policy:required_approval")
    for i, name in enumerate([*outcomes, "broken"], start=1):
        spec.trusted(f"T{i}", guards="frappe.get_roles", assumes="returns roles", test=f"tests/t.py::{name}")

    def fake_run(argv, **kwargs):
        name = argv[-1].rsplit("::", 1)[1]
        if name == "broken":
            raise FileNotFoundError("python missing")
        return outcomes[name]

    monkeypatch.setattr(V.subprocess, "run", fake_run)
    results = run_trusted_tests(spec, cwd=tmp_path)
    assert [(r.test.rsplit("::", 1)[1], r.status) for r in results] == [
        ("ok", "passed"), ("params", "passed"), ("bad", "failed"), ("skip", "not run"), ("xfail", "failed"),
        ("gone", "missing"), ("importerror", "not run"), ("nopytest", "not run"), ("broken", "not run"),
    ]
    assert results[0].detail == "1 passed in 0.01s"
    assert "No module named pytest" in results[7].detail and "python missing" in results[8].detail


def test_trusted_tests_under_real_pytest_pass_only_when_the_test_ran_and_passed(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_b.py").write_text(
        "import pytest\n\n"
        "def test_ok():\n    assert 1 + 1 == 2\n\n"
        "@pytest.mark.skip(reason='no Frappe site here')\ndef test_skipped():\n    assert False\n\n"
        "def test_import_or_skip():\n    pytest.importorskip('frappe_not_installed_here')\n\n"
        "@pytest.mark.xfail\ndef test_xfail():\n    assert False\n\n"
        "@pytest.mark.xfail\ndef test_xpass():\n    assert True\n", encoding="utf-8")
    spec = Spec("toy_policy:required_approval")
    for i, name in enumerate(["test_ok", "test_skipped", "test_import_or_skip", "test_xfail", "test_xpass",
                              "test_absent"], start=1):
        spec.trusted(f"T{i}", guards="g", assumes="a", test=f"tests/test_b.py::{name}")
    results = run_trusted_tests(spec, cwd=tmp_path)
    # The details name the cause if this ever fails again (2026-11-27: one gate run got "not run" for all six).
    assert [r.status for r in results] == ["passed", "not run", "not run", "failed", "failed", "missing"], [
        (r.status, r.detail) for r in results]


def test_trusted_test_runs_never_inherit_stdin(monkeypatch, tmp_path):
    """Hardening (2026-11-27): a goal-gate run got "not run" for every real-pytest trusted test while
    the MCP connection that owned the gate's stdin dropped. The cause is not established. Trusted runs
    read nothing from stdin, so they no longer inherit it."""
    spec = Spec("toy_policy:required_approval")
    spec.trusted("T1", guards="g", assumes="a", test="tests/t.py::x")
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0, "1 passed in 0.01s\n", "")

    monkeypatch.setattr(V.subprocess, "run", fake_run)
    assert run_trusted_tests(spec, cwd=tmp_path)[0].status == "passed"
    assert seen.get("stdin") is subprocess.DEVNULL


def test_a_pytest_module_at_the_repo_root_is_never_run_as_pytest(monkeypatch, tmp_path):
    (tmp_path / "pytest.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    spec = Spec("toy_policy:required_approval")
    spec.trusted("T1", guards="g", assumes="a", test="tests/t.py::x")
    monkeypatch.setattr(V.subprocess, "run", lambda *a, **k: pytest.fail("pytest must not run"))
    (res,) = run_trusted_tests(spec, cwd=tmp_path)
    assert res.status == "not run" and "pytest.py at the repository root" in res.detail


def test_run_trusted_tests_fills_the_command_template(monkeypatch, tmp_path):
    spec = Spec("toy_policy:required_approval")
    spec.trusted("T1", guards="g", assumes="a", test="larkspur/tests/test_x.py::TestX::test_y")
    seen = []

    def fake_run(argv, **kw):
        seen.append((argv, kw["cwd"]))
        return subprocess.CompletedProcess(argv, 0, "Ran 1 test in 0.003s\n\nOK\n", "")

    monkeypatch.setattr(V.subprocess, "run", fake_run)
    assert run_trusted_tests(spec, cwd=tmp_path)[0].status == "passed"
    template = ["bash", "sandbox/test-app.sh", "--module", "{module}", "--test", "{name}"]
    assert run_trusted_tests(spec, cwd=tmp_path, command=template)[0].status == "passed"
    run_trusted_tests(spec, cwd=tmp_path, command=["bench", "run-tests"])
    assert seen == [
        ([sys.executable, "-m", "pytest", *PYTEST_FLAGS, "larkspur/tests/test_x.py::TestX::test_y"], tmp_path),
        (["bash", "sandbox/test-app.sh", "--module", "larkspur.tests.test_x", "--test", "test_y"], tmp_path),
        (["bench", "run-tests", "larkspur/tests/test_x.py::TestX::test_y"], tmp_path),
    ]


@pytest.mark.parametrize("output, code, status", [
    ("Ran 1 test in 0.003s\n\nOK\n", 0, "passed"),
    ("Ran 1 test in 0.003s\n\nOK (skipped=1)\n", 0, "not run"),
    ("Ran 1 test in 0.003s\n\nOK (expected failures=1)\n", 0, "failed"),
    ("Ran 2 tests in 0.1s\n\nFAILED (errors=1)\n", 1, "failed"),
    ("Ran 0 tests in 0.000s\n\nOK\n", 0, "missing"),
    ("Ran 1 test in 0.003s\n\nOK\n", 1, "not run"),  # a passing summary with a failing exit code
    ("site test-app: done\n", 0, "passed"),  # no summary: a custom command's exit code decides
    ("site test-app: done\n", 2, "failed"),
])
def test_custom_command_outcomes(output, code, status):
    assert outcome(output, code, pytest=False) == status




def test_list_trusted_tests_checks_each_test_exists_without_running_it(monkeypatch, tmp_path):
    from ontofactory.pdd.verify import list_trusted_tests

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_b.py").write_text(
        "def test_ok():\n    pass\n\n"
        "class TestX:\n    def test_in_class(self):\n        pass\n", encoding="utf-8")
    (tmp_path / "tests" / "test_broken.py").write_text("def test_ok(:\n", encoding="utf-8")
    spec = Spec("toy_policy:required_approval")
    for i, test in enumerate(["tests/test_b.py::test_ok", "tests\\test_b.py::TestX::test_in_class",
                              "tests/test_b.py::test_absent", "tests/nope.py::test_ok",
                              "tests/test_broken.py::test_ok"], start=1):
        spec.trusted(f"T{i}", guards="g", assumes="a", test=test)
    monkeypatch.setattr(V.subprocess, "run", lambda *a, **k: pytest.fail("a listed test must not run"))
    results = list_trusted_tests(spec, cwd=tmp_path)
    assert [r.status for r in results] == ["listed", "listed", "missing", "missing", "missing"]
    assert "not run here" in results[0].detail
    assert "test_absent" in results[2].detail and "nope.py" in results[3].detail
    assert "SyntaxError" in results[4].detail
