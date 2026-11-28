"""Cross-component contracts: what one component writes, the next one must read.

The prompts teach agents a file format; pdd.intent parses it. The code graph feeds the
ontology; the ontology feeds impact analysis and the runner's prompts. Each test fails when
one side changes shape without the other.
"""

import re
import shutil
from pathlib import Path

import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle.model import WorkItem
from ontofactory.lifecycle.runner import CODE_GRAPH_FILE, PddProver, _default_ontology, repo_ontology
from ontofactory.ontology import impact
from ontofactory.pdd.intent import parse_cards, parse_intent, rewrites

PROMPTS = Path(__file__).resolve().parents[1] / "src" / "ontofactory" / "engine" / "prompts"
APP = Path(__file__).parent / "fixtures" / "frappe_app"
CARD_PROMPTS = ("plan", "review_intent", "review_overpromise", "fix")


def markdown_blocks(prompt: str) -> list[str]:
    text = (PROMPTS / f"{prompt}.md").read_text(encoding="utf-8")
    return [b.replace("{item_id}", "LFS-1") for b in re.findall(r"````markdown\n(.*?)\n````", text, re.S)]


def card_shape(prompt: str) -> str:
    return next(b for b in markdown_blocks(prompt) if re.search(r"^## D\d+:", b, re.M))


@pytest.mark.parametrize("prompt", CARD_PROMPTS)
def test_each_card_shape_the_prompts_teach_parses_as_one_open_card(prompt, tmp_path):
    shape = card_shape(prompt)
    assert "```python" in shape  # the quoted excerpt starts with a "# path:lines" comment line
    cards = parse_cards(shape)
    assert len(cards) == 1 and not cards[0].answered and not cards[0].approved
    (tmp_path / "decision-cards.md").write_text(f"# Decision cards: LFS-1\n\n{shape}\n", encoding="utf-8")
    assert PddProver(tmp_path).validate_cards(tmp_path) == [f"card {cards[0].number} ({cards[0].question}): no answer"]


@pytest.mark.parametrize("prompt", CARD_PROMPTS)
def test_a_card_filled_in_the_taught_shape_unblocks_decide(prompt, tmp_path):
    filled = card_shape(prompt).replace("Answer:\n", "Answer: A. as recommended\n").replace(
        "Approved by:", "Approved by: sandbox-operator (simulated Larkspur approver)")
    (tmp_path / "decision-cards.md").write_text(f"# Decision cards: LFS-1\n\n{filled}\n", encoding="utf-8")
    assert PddProver(tmp_path).validate_cards(tmp_path) == []


def test_two_cards_with_code_excerpts_are_read_separately():
    shape = card_shape("plan")
    second = shape.replace("## D1:", "## D2:").replace("Answer:\n", "Answer: B\n").replace(
        "Approved by:", "Approved by: Dana Whitfield (fictitious)")
    cards = parse_cards(f"# Decision cards: LFS-1\n\n{shape}\n\n{second}\n")
    assert [(c.number, c.answered, c.approved) for c in cards] == [(1, False, False), (2, True, True)]


@pytest.mark.parametrize("prompt", CARD_PROMPTS)
def test_the_card_shape_the_prompts_teach_names_the_requirement_and_the_recommended_option_rewrites_reads(prompt):
    """The receipt flags a requirement a card rewrote (pdd.intent.rewrites), from the card's Requirement line and the
    option the planner marked recommended, so every taught shape must carry both."""
    def answered(answer):
        return parse_cards(card_shape(prompt).replace("Answer:\n", f"Answer: {answer}\n").replace(
            "Approved by:", "Approved by: sandbox-operator (simulated Larkspur approver)"))

    assert rewrites(answered("A. as recommended")) == []
    ((requirement, _, answer, why),) = rewrites(answered("B. the other option"))
    assert (requirement, answer) == ("R2", "B. the other option")
    assert why == "the answer picks option B, not the recommended option A"


def test_intent_map_the_plan_prompt_teaches_names_an_id_for_every_requirement():
    block = next(b for b in markdown_blocks("plan") if "## Intent map" in b)
    intent = parse_intent(block)
    assert intent.intent_map and all(intent.intent_map.values()), intent.intent_map


@pytest.fixture
def app_repo(tmp_path):
    shutil.copytree(APP, tmp_path / "frappe_app")
    config = from_dict({
        "ontology": {"doctype_sources": ["frappe_app"], "code_paths": ["frappe_app"], "graph_paths": ["frappe_app"]},
        "pdd": {"specs_dir": "frappe_app/specs"},
        "tools": {"graphify": str(tmp_path / "missing" / "graphify.exe")},  # pyast backend, no real graphify
    })
    return tmp_path, config


def test_code_graph_calls_reach_the_ontology_and_its_impact_analysis(app_repo):
    repo, config = app_repo
    onto, graph = repo_ontology(repo, config)
    assert graph.backend == "pyast" and "missing" in graph.notes[0]
    assert (repo / CODE_GRAPH_FILE).is_file()
    policy = "Symbol:frappe_app.handlers.required_approval"
    assert ("Symbol:frappe_app.handlers.check_discount", "calls", policy) in onto.edges
    assert onto.validate() == []
    reach = impact(onto, policy)
    assert "Symbol:frappe_app.handlers.check_discount" in reach["callers"]
    assert "DocType:Field Order" in reach["doctypes"]  # through the caller's validate handler


def test_runner_default_ontology_puts_brief_and_code_impact_into_prompts(app_repo):
    repo, config = app_repo
    onto, brief, impact_text = _default_ontology(repo, config)(
        WorkItem("FO-2", "Field order discount approval", "A discount above 10% needs a Field Sales Manager."))
    assert ("Symbol:frappe_app.handlers.check_discount", "calls",
            "Symbol:frappe_app.handlers.required_approval") in onto.edges
    assert "Field Order" in brief
    assert impact_text.startswith("- ") and "frappe_app.handlers" in impact_text
