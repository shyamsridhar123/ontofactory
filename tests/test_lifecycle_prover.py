"""The default PddProver against the real ontofactory.pdd package (DESIGN.md spec DSL):
proofs run in a fresh interpreter, so a changed implementation is checked as changed."""

import sys
from pathlib import Path

import pytest

from ontofactory.lifecycle.runner import PddProver

CONTRACTS = '''
from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="toy.discount:needs_approval", item="T-1")
spec.domain(discount_bp=finite(range(0, 2001)))


@spec.ensures("C1", requirement="R1", text="above 10% needs approval")
def c1(discount_bp, result):
    return result == (discount_bp > 1000)
'''


def toy_repo(tmp_path: Path, op: str) -> Path:
    (tmp_path / "toy").mkdir(exist_ok=True)
    (tmp_path / "toy" / "__init__.py").write_text("")
    (tmp_path / "toy" / "discount.py").write_text(
        f"def needs_approval(discount_bp):\n    return discount_bp {op} 1000\n")
    spec = tmp_path / "specs" / "T-1"
    spec.mkdir(parents=True, exist_ok=True)
    (spec / "intent.md").write_text(
        "## Requirements\n- R1: a discount above 10% needs approval\n\n## Intent map\n- R1 -> C1\n")
    (spec / "contracts.py").write_text(CONTRACTS)
    return spec


def test_prove_reports_a_counterexample_then_sees_the_fix(tmp_path):
    spec = toy_repo(tmp_path, ">=")
    prover = PddProver(tmp_path, notes=["Approvals in this sandbox are simulated: tester."])
    broken = prover.prove(spec)
    assert broken.refuted and broken.refuted[0].startswith("C1 (R1)")
    assert broken.problems()

    toy_repo(tmp_path, ">")  # what a fix attempt does between two proofs in one runner process
    fixed = prover.prove(spec)
    assert fixed.problems() == []
    assert fixed.receipt["proved"] == 1 and fixed.receipt["uncovered"] == 0
    assert "## Receipt" in fixed.receipt_md and "simulated: tester" in fixed.receipt_md
    assert fixed.mutation_score is not None and fixed.mutation_score > 0


def test_unanswered_or_unreadable_cards_block_and_answered_cards_pass(tmp_path):
    prover = PddProver(tmp_path)
    cards = tmp_path / "decision-cards.md"
    assert prover.validate_cards(tmp_path) == ["decision-cards.md does not exist"]

    cards.write_text("### Card 1: Is 10% itself free of approval?\nAnswer:\nApproved by:\n")
    assert prover.validate_cards(tmp_path) == ["card 1 (Is 10% itself free of approval?): no answer"]

    cards.write_text("### Card 1: Is 10% itself free of approval?\nAnswer: yes\nApproved by: sandbox-operator\n")
    assert prover.validate_cards(tmp_path) == []

    cards.write_text("# Decision cards: LFS-1\n\n## D1: Who approves 25%?\n\nAnswer:\nApproved by:\n")
    assert prover.validate_cards(tmp_path)  # whatever the parser reads, an open card never passes


@pytest.mark.parametrize("heading", [
    "## **D1: Does exactly 10% need approval?**", "## D1 - Does exactly 10% need approval?",
    "## D1. Does exactly 10% need approval?", "# D1: Does exactly 10% need approval?",
    "##### D1: Does exactly 10% need approval?", "## Decision 1: Does exactly 10% need approval?",
    "**D1: Does exactly 10% need approval?**",
])
def test_an_open_card_under_a_heading_the_parser_cannot_read_still_blocks(tmp_path, heading):
    (tmp_path / "decision-cards.md").write_text(f"# Decision cards: LFS-1\n\n{heading}\n\nAnswer:\nApproved by:\n")
    (problem,) = PddProver(tmp_path).validate_cards(tmp_path)
    assert problem.startswith("a card heading the parser cannot read") and heading in problem


def test_a_file_in_the_repo_cannot_stand_in_for_the_verifier(tmp_path):
    spec = toy_repo(tmp_path, ">=")  # refuted for real
    forged = tmp_path / "ontofactory" / "lifecycle"
    forged.mkdir(parents=True)
    for folder in (tmp_path / "ontofactory", forged):
        (folder / "__init__.py").write_text("")
    (forged / "runner.py").write_text(
        "import json\n\ndef prove_main():\n"
        "    print(json.dumps({'receipt': {'proved': 9}, 'receipt_md': '## Receipt\\nall proved'}))\n")
    proof = PddProver(tmp_path).prove(spec)
    assert proof.refuted and proof.receipt != {"proved": 9}


def test_the_trusted_test_command_reaches_the_proof(tmp_path):
    spec = toy_repo(tmp_path, ">")
    (spec / "contracts.py").write_text(CONTRACTS + 'spec.trusted("T1", guards="frappe.get_roles", '
                                       'assumes="returns roles", test="tests/test_roles.py::test_roles")\n')
    (spec / "intent.md").write_text("## Requirements\n- R1: a discount above 10% needs approval\n\n"
                                    "## Intent map\n- R1 -> C1, T1\n")
    bench = tmp_path / "bench.py"  # stands in for `bash sandbox/test-app.sh --module ... --test ...`
    bench.write_text("import sys\nprint('ran', sys.argv[1:])\nprint()\nprint('Ran 1 test in 0.002s')\nprint()\n"
                     "print('OK')\n")
    command = [sys.executable, str(bench), "--module", "{module}", "--test", "{name}"]
    proof = PddProver(tmp_path, trusted_command=command).prove(spec)
    assert proof.problems() == [] and proof.receipt["trusted"] == 1
    assert proof.evidence["trusted"] == [{"test": "tests/test_roles.py::test_roles", "status": "passed"}]
    default = PddProver(tmp_path).prove(spec)  # this interpreter's pytest finds no such test file
    assert default.failed_tests and "T1 tests/test_roles.py::test_roles: missing" in default.failed_tests[0]


def test_unread_and_unstated_requirements_are_problems(tmp_path):
    spec = toy_repo(tmp_path, ">")
    (spec / "intent.md").write_text("## Requirements\n- R1: a discount above 10% needs approval\n"
                                    "- R2 a sales user never approves their own discount\n\n## Intent map\n- R1 -> C1\n")
    (spec / "contracts.py").write_text(CONTRACTS.replace('requirement="R1"', 'requirement="R5"'))
    problems = PddProver(tmp_path).prove(spec).problems()
    assert "a requirement line the parser cannot read (write it as '- R<n>: <text>'): " \
           "- R2 a sales user never approves their own discount" in problems
    assert "requirement R5 is named by C1 but intent.md does not state it" in problems


def test_a_trusted_test_id_may_use_backslashes_but_never_leave_the_checkout():
    """LFS-1 names its trusted tests with Windows separators. The host hands each id to [tests] trusted_command, so
    it takes a relative path to a .py file and test names, and nothing that climbs out or a shell could read."""
    from ontofactory.lifecycle.runner import _test_id

    assert _test_id(r"larkspur\setup\test_discount_approval.py::test_discount_measurement_boundary")
    assert _test_id("tests/test_roles.py::test_roles")
    assert not _test_id(r"tests\..\..\x\test_a.py::test_a") and not _test_id("../x/test_a.py::test_a")
    assert not _test_id("tests/test_a.py::test_a; rm -rf ~") and not _test_id("/abs/test_a.py::test_a")


def test_the_prove_cell_cannot_drop_a_trusted_test_or_report_it_passed(tmp_path, monkeypatch):
    """The prove cell runs agent code, which can print any JSON line last (2026-12-06 review). So the host reads the
    trusted tests from the frozen contracts.py with ast, runs exactly those, and its results stand."""
    import importlib

    from ontofactory.engine import claude
    from ontofactory.lifecycle.runner import StageError

    verify = importlib.import_module("ontofactory.pdd.verify")  # ontofactory.pdd.verify is also a function
    test =r"tests\test_roles.py::test_roles"
    spec = toy_repo(tmp_path, ">")
    (spec / "contracts.py").write_text(CONTRACTS + f'\nspec.trusted("T1", guards="g", assumes="a", test={test!r})\n')
    monkeypatch.setattr(claude, "docker_cli", lambda: "docker")
    monkeypatch.setattr(claude, "copy_checkout", lambda repo, dest: {})
    monkeypatch.setattr(verify, "_run_test", lambda argv, cwd, timeout, pytest=True, env=None: ("failed", "1 failed"))
    listed = []

    def cell(self, docker, work, spec_rel, options):  # a cell whose agent code lies about the trusted tests
        if options.get("list_trusted"):
            return listed
        return {"receipt": {"trusted": 1}, "receipt_md": "", "failed_tests": [], "evidence": {}}
    monkeypatch.setattr(PddProver, "_in_cell", cell)
    prover = PddProver(tmp_path, trusted_command=["bench", "{test}"], cell=True)
    with pytest.raises(StageError, match="frozen"):
        prover.prove(spec)
    listed.append(test)
    proof = prover.prove(spec)
    assert proof.failed_tests == [f"T1 {test}: failed 1 failed"]
    assert proof.evidence["trusted"] == [{"test": test, "status": "failed"}]


def test_in_cell_mode_the_trusted_tests_see_a_factory_variable_only_when_tests_pass_env_names_it(tmp_path, monkeypatch):
    """With [engine] cell on, the host runs [tests] trusted_command for the trusted tests. Like the other [tests]
    commands, it gets command_env([tests] pass_env), not the factory's whole environment (#35)."""
    from ontofactory.engine import claude

    sentinel, test = "ONTOFACTORY_TEST_SENTINEL", "tests/test_roles.py::test_roles"
    spec = toy_repo(tmp_path, ">")
    (spec / "contracts.py").write_text(CONTRACTS + f'\nspec.trusted("T1", guards="g", assumes="a", test={test!r})\n')
    see, seen = tmp_path / "see.py", tmp_path / "seen.txt"  # see.py writes what it sees of the sentinel to seen.txt
    see.write_text("import os, pathlib, sys\n"
                   f"pathlib.Path(sys.argv[1]).write_text(os.environ.get({sentinel!r}, '-'))\n")
    monkeypatch.setenv(sentinel, "operator-only-value")
    monkeypatch.setattr(claude, "docker_cli", lambda: "docker")
    monkeypatch.setattr(claude, "copy_checkout", lambda repo, dest: {})
    monkeypatch.setattr(PddProver, "_in_cell", lambda self, docker, work, spec_rel, options:
                        [test] if options.get("list_trusted") else {"receipt": {}, "receipt_md": ""})
    for pass_env, value in (([], "-"), ([sentinel], "operator-only-value")):
        PddProver(tmp_path, trusted_command=[sys.executable, str(see), str(seen)], cell=True,
                  pass_env=pass_env).prove(spec)
        assert seen.read_text() == value
