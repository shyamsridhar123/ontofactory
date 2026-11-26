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
