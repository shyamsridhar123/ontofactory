import hashlib
from pathlib import Path

import pytest

from ontofactory.pdd.intent import (
    clear_answers,
    parse_cards,
    parse_intent,
    rewrites,
    spec_hash,
    unread_requirements,
    unreadable_cards,
    validate_cards,
)

FIX = Path(__file__).parent / "fixtures" / "pdd"


def test_parse_intent_reads_requirements_continuations_and_map():
    intent = parse_intent((FIX / "intent.md").read_text(encoding="utf-8"))
    assert list(intent.requirements) == ["R1", "R2", "R3", "R4", "R5", "R6"]
    assert intent.requirements["R3"] == "A discount above 20.00% and up to 35.00% needs the Sales Director."
    assert intent.intent_map == {
        "R1": ["C1"], "R2": ["C2"], "R3": ["C3"], "R4": ["C4"], "R5": ["C5"], "R6": ["T1"],
    }


def test_intent_map_accepts_several_ids_and_unicode_arrow():
    intent = parse_intent("- R1: x\n- R1 -> C1, C2 and `T1`\n- R2 → C3\n")
    assert intent.intent_map == {"R1": ["C1", "C2", "T1"], "R2": ["C3"]}
    assert intent.requirements == {"R1": "x"}


def test_parse_cards_reads_fields_and_multiline_options():
    cards = parse_cards((FIX / "decision-cards.md").read_text(encoding="utf-8"))
    assert [(c.number, c.question) for c in cards] == [
        (1, "Is the discount measured in integer basis points of the price-list value?"),
        (2, "May a Sales Director approve an order a Sales Manager could approve?"),
        (3, "What happens when an approved order is changed afterwards?"),
    ]
    first = cards[0]
    assert first.options == "- (a) integer basis points, 1000 = 10.00%\n- (b) a float percentage"
    assert first.answer == "(a) integer basis points"
    assert first.approved_by == "sandbox-operator (simulated Larkspur approver)"
    assert cards[1].answer == "(a) yes"  # bold labels are accepted
    assert cards[2].answer == ""  # the Answer line under "## Notes" belongs to no card


def test_validate_cards_returns_unanswered_or_unapproved_cards():
    cards = parse_cards((FIX / "decision-cards.md").read_text(encoding="utf-8"))
    blocked = validate_cards(cards)
    assert [c.number for c in blocked] == [2, 3]
    assert (blocked[0].answered, blocked[0].approved) == (True, False)
    assert (blocked[1].answered, blocked[1].approved) == (False, True)


def test_spec_hash_ignores_line_endings_bom_and_trailing_space(tmp_path):
    lf = tmp_path / "lf.py"
    lf.write_bytes(b"x = 1\ny = 2\n")
    crlf = tmp_path / "crlf.py"
    crlf.write_bytes(b"\xef\xbb\xbfx = 1  \r\ny = 2\r\n\r\n")
    changed = tmp_path / "changed.py"
    changed.write_bytes(b"x = 1\ny = 3\n")
    assert spec_hash(lf) == spec_hash(crlf) == hashlib.sha256(b"x = 1\ny = 2\n").hexdigest()
    assert spec_hash(changed) != spec_hash(lf)


def test_bold_and_numbered_requirements_parse_and_the_rest_is_reported():
    text = ("# Intent: LFS-1\n\n## Requirements\n- R1: Above 10% needs a Sales Manager.\n"
            "- **R2**: A sales user never approves their own discount.\n1. R3: Discounts above 35% are refused.\n"
            "- **R4:** Bold colon.\n- R5 has no colon\n\n## Intent map\n- **R1** -> C1\n2. R2 -> C2\n\n"
            "## Not promised\n- R9 behaviour outside the domain\n")
    intent = parse_intent(text)
    assert list(intent.requirements) == ["R1", "R2", "R3", "R4"]
    assert intent.requirements["R2"] == "A sales user never approves their own discount."
    assert intent.requirements["R4"] == "Bold colon."
    assert intent.intent_map == {"R1": ["C1"], "R2": ["C2"]}
    assert unread_requirements(text) == ["- R5 has no colon"]  # Not promised is not a requirement list
    assert unread_requirements("- R1: x\n- R2 x\n") == ["- R2 x"]  # no Requirements heading: every line


@pytest.mark.parametrize("heading", [
    "## **D1: Does exactly 10% need approval?**", "## D1 - Does exactly 10% need approval?",
    "## D1. Does exactly 10% need approval?", "# D1: Does exactly 10% need approval?",
    "##### D1: Does exactly 10% need approval?", "## Decision 1: Does exactly 10% need approval?",
    "**D1: Does exactly 10% need approval?**",
])
def test_a_card_heading_the_parser_cannot_read_is_reported(heading):
    text = f"# Decision cards: LFS-1\n\n{heading}\n\nAnswer:\nApproved by:\n"
    assert parse_cards(text) == []
    assert unreadable_cards(text) == [heading]


def test_readable_headings_and_fenced_lines_are_not_reported():
    text = ("# Decision cards: LFS-1\n\n## D1: Who approves?\n\n```python\n# D9: inside a fence\n```\n\n"
            "### Card 2: Units?\nAnswer:\n")
    assert [c.number for c in parse_cards(text)] == [1, 2] and unreadable_cards(text) == []


@pytest.mark.parametrize("answer, approver", [
    ("(TBD)", "(pending)"), ("TBD.", "pending."), ("To be decided", "Not yet approved"),
    ("(pending)", "(awaiting sign-off)"), ("A", "not approved yet"), ("A", "nobody yet"), ("<answer>", "me"),
])
def test_placeholder_spellings_never_count_as_answered_and_approved(answer, approver):
    (card,) = parse_cards(f"## D1: Who approves?\nAnswer: {answer}\nApproved by: {approver}\n")
    assert validate_cards([card]) == [card]


def test_real_answers_and_approvers_count():
    (card,) = parse_cards("## D1: Who approves?\nAnswer: (a) yes, none of the other options\n"
                          "Approved by: sandbox-operator (simulated Larkspur approver)\n")
    assert card.answered and card.approved


def test_clear_answers_empties_only_the_named_cards():
    text = ("## D1: First?\nAnswer: A (recommended)\nApproved by: planning agent\n  and its helper\n\n"
            "## D2: Second?\nAnswer: B\nApproved by: sandbox-operator\n")
    cleared = clear_answers(text, {0})
    assert cleared == ("## D1: First?\nAnswer:\nApproved by:\n\n## D2: Second?\nAnswer: B\n"
                       "Approved by: sandbox-operator\n")
    first, second = parse_cards(cleared)
    assert not first.answered and not first.approved and second.answered and second.approved


REWRITING_CARDS = """# Decision cards: LFS-1

## D3: How are fractional basis points rounded?

Requirement: R9
Why it matters: 10.005% rounds either way.

Options:
- A. Round half-up once, on the final ratio (recommended). Consequence: one rounding step.
- B. Truncate. Consequence: 10.009% needs no approval.

Answer: A. Round half-up once.
Approved by: sandbox-operator

## D7: How does the effective date apply to existing and newly submitted orders?

Requirement: R13
Why it matters: the policy says effective 2026-12-01.

```python
# larkspur/setup/firm.py:39-40
SETUP_ARGS = {
```

Options:
- A. Apply from midnight 2026-12-01 to every submission after it (recommended). Consequence: old drafts too.
- B. Apply only to orders created on or after that date. Consequence: old drafts stay exempt.
- C. Activate on deployment for all drafts. Consequence: the policy owner approves an exception to the written date.

Answer: C. Enforce from deployment for every submission after it, including old drafts.
Approved by: sandbox-operator

## D1: What happens when an approved order is changed afterwards?

Requirement: R10, R11
Why it matters: an edit can lower or raise the discount.

Options:
- A. Re-check every change (recommended). Consequence: more approvals.
- B. Freeze the order. Consequence: no edits.

Answer: A draft never carries an approval, because approval happens at submission (D2).
Approved by: sandbox-operator

## D8: Who in Finance must see the approval?

Requirement: R11
Options:
- A. Accounts User readers (recommended). Consequence: read-only fields.
- B. A new report. Consequence: more work.

Answer: B
Approved by:

## D0: Does this change alter money or access logic?

Source: router abstention

Options:
- A. Yes (recommended while unsure). Consequence: proof lane.
- B. No. Consequence: test lane.

Answer: B. No.
Approved by: sandbox-operator
"""


def test_a_card_keeps_the_requirement_it_names_and_rewrites_lists_answers_off_the_recommended_option():
    """gates/MISSION.md, phase 2: the receipt flags each requirement a card rewrote (LFS-1's D7 replaced R13's
    effective date with enforcement from deployment, and the receipt still called R13 trusted). A card that names a
    requirement rewrote it when a person's answer is not the option the planner recommended as its reading of the
    request, or picks no option at all; an answer that only opens with the article "A" picks none. A card nobody
    approved and a card that names no requirement (D0) rewrite nothing."""
    cards = parse_cards(REWRITING_CARDS)
    assert [(c.number, c.requirement) for c in cards] == [(3, "R9"), (7, "R13"), (1, "R10, R11"), (8, "R11"), (0, "")]
    assert "C. Activate on deployment" in cards[1].options
    seven, one = cards[1].answer, cards[2].answer
    assert rewrites(cards) == [
        ("R13", 7, seven, "the answer picks option C, not the recommended option A"),
        ("R10", 1, one, "the answer picks none of the options"),
        ("R11", 1, one, "the answer picks none of the options")]
