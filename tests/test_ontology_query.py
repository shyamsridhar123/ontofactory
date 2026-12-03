"""concepts_for_text, impact, trace, brief and summary over the fixture app, its specs and a code graph."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ontofactory.ontology import (
    Ontology, brief, build_ontology, concepts_for_text, estimate_tokens, impact, neighbors, record_evidence,
    summary, trace,
)
from ontofactory.adapters.frappe import ADAPTER
from ontofactory.ontology import NEUTRAL_WORDS
from ontofactory.ontology.query import fold, terms

FRAPPE = {**NEUTRAL_WORDS, **ADAPTER.words}
APP = Path(__file__).parent / "fixtures" / "frappe_app"
H = "Symbol:frappe_app.handlers."
POLICY = H + "required_approval"
TEXT = "Field orders with discounts above 10% need approval"


@pytest.fixture
def onto() -> Ontology:
    graph = Ontology()  # what the code index would add: the handler calls the policy function
    graph.add_edge(H + "check_discount", "calls", POLICY, prov={"source": "pyast", "ref": "frappe_app/handlers.py:14"})
    graph.add_node(H + "check_discount", props={"kind": "function"})
    graph.add_node(POLICY, props={"kind": "function"})
    return build_ontology(doctype_sources=[APP], specs_dir=APP / "specs", code_graph=graph)


def test_fold_and_terms():
    assert [fold(w) for w in ["orders", "entries", "taxes", "addresses", "batches", "warehouses"]] == [
        "order", "entry", "tax", "address", "batch", "warehouse"]
    assert [fold(w) for w in ["status", "analysis", "class", "qty", "is"]] == ["status", "analysis", "class", "qty", "is"]
    assert terms("Sales_Orders and the Taxes, 10%") == {"sale", "order", "tax", "10"}


def test_concepts_rank_what_the_text_names(onto):
    hits = concepts_for_text(onto, TEXT)
    ids = [nid for nid, _ in hits]
    assert ids[:2] == ["Requirement:FO-1.R2", "Requirement:FO-1.R1"]  # the text paraphrases R2
    assert [i for i in ids if i.startswith("Entity:")][0] == "Entity:Field Order"
    assert "Field:Field Order.discount_percent" in ids[:6]
    assert all(0 < score <= 1 for _, score in hits)
    assert [s for _, s in hits] == sorted((s for _, s in hits), reverse=True)
    assert concepts_for_text(onto, TEXT) == hits  # cached index, same answer


def test_field_on_the_named_doctype_outranks_the_same_field_elsewhere():
    onto = Ontology()
    for dt in ("Sales Order", "Delivery Note"):
        onto.add_node(f"Entity:{dt}")
        onto.add_node(f"Field:{dt}.customer", label="Customer",
                      props={"entity": dt, "fieldname": "customer", "fieldtype": "Link"})
    ids = [nid for nid, _ in concepts_for_text(onto, "change the customer on sales orders")]
    assert ids.index("Field:Sales Order.customer") < ids.index("Field:Delivery Note.customer")


def test_fieldnames_synonyms_and_requirements_match(onto):
    assert concepts_for_text(onto, "credit_hold", limit=1)[0][0] == "Field:Customer.credit_hold"
    onto.add_node("Field:Customer.credit_hold", props={"synonyms": ["account freeze"]})
    assert concepts_for_text(onto, "account freeze", limit=1)[0][0] == "Field:Customer.credit_hold"
    ids = [nid for nid, _ in concepts_for_text(onto, "credit hold blocks submission")]
    assert "Requirement:FO-1.R3" in ids


def test_concepts_for_empty_or_stopword_text(onto):
    assert concepts_for_text(onto, "") == []
    assert concepts_for_text(onto, "the of and with") == []
    assert concepts_for_text(onto, "zebra quantum") == []
    assert len(concepts_for_text(onto, TEXT, limit=1)) == 1


def test_links_in_issue_text_match_no_concept():
    """A link names no concept: an http or https URL, up to a space, quote or angle bracket, the target of a markdown
    link or image, and a whole HTML image tag. In 300 real ERPNext issues (experiments/decision-eval/real) the
    screenshot markup, mostly GitHub attachment links (github.com/user-attachments/assets/...), added Entity:User
    to the facts of 87 issues and Entity:Asset to 125. The brief and the runner's impact list read these matches,
    so they name no linked concept either. The words of a link's text still count."""
    onto = Ontology()
    for doctype in ("Payment Entry", "User", "Asset", "Sales Invoice", "Purchase Invoice"):
        onto.add_node(f"Entity:{doctype}")
    onto.add_node("Field:Payment Entry.user_remark", label="User Remark",
                  props={"entity": "Payment Entry", "fieldname": "user_remark", "fieldtype": "Small Text"})
    onto.add_edge("Entity:Payment Entry", "hasField", "Field:Payment Entry.user_remark")
    onto.add_node("Field:Report Column.width", label="Width",
                  props={"entity": "Report Column", "fieldname": "width", "fieldtype": "Int"})
    onto.add_node("Role:Asset User")
    text = ("Payment Entry shows the wrong exchange rate\n\n"
            "![image](https://github.com/user-attachments/assets/0b6c5f1e-2f7b-4c1e-9d3a-6a7e5f1b2c3d)\n"
            "As in [the old report](../issues/12/user/asset), HTTP://example.test/user/asset?x=1 and "
            "<https://example.test/remarks/asset>.")
    assert [nid for nid, _ in concepts_for_text(onto, text, limit=50)] == ["Entity:Payment Entry"]
    shown = brief(onto, text).lower()
    assert "payment entry" in shown and "user" not in shown and "asset" not in shown
    linked = "[the asset list](https://example.test/x) for each user"
    assert {"Entity:Asset", "Entity:User"} <= {nid for nid, _ in concepts_for_text(onto, linked)}
    shot = ('Payment Entry rounds the rate\n\n<img width="1440" alt="Image" '
            'src="https://github.com/user-attachments/assets/0b6c5f1e-2f7b-4c1e-9d3a-6a7e5f1b2c3d" />')
    assert [nid for nid, _ in concepts_for_text(onto, shot, limit=50)] == ["Entity:Payment Entry"]
    anchor = 'Open <a href="https://erp.example.test/app/x">Sales Invoice</a> and look at the total.'
    assert "sale" in terms(anchor) and concepts_for_text(onto, anchor, limit=1)[0][0] == "Entity:Sales Invoice"


def test_impact_of_the_policy_function_reaches_callers_doctypes_and_specs(onto):
    result = impact(onto, POLICY)
    assert result["callers"] == [H + "check_discount"]
    assert result["entities"] == ["Entity:Field Order", "Entity:Field Order Item"]  # the caller loops over items
    assert "Field:Field Order.discount_percent" in result["fields"]
    assert result["contracts"] == ["Contract:FO-1.C1", "Contract:FO-1.C2", "Contract:FO-1.C9", "Contract:FO-1.P1"]
    assert result["requirements"] == ["Requirement:FO-1.R1", "Requirement:FO-1.R2"]
    assert impact(onto, POLICY, depth=0)["callers"] == []


def test_impact_never_follows_an_unchecked_calls_edge(onto):
    onto.add_edge(H + "audit_trash", "calls", POLICY, prov={"source": "code_graph.graphify", "ref": "calls"},
                  status="proposed", confidence=0.5)
    assert impact(onto, POLICY)["callers"] == [H + "check_discount"]


def test_impact_lists_the_nearest_first_by_hop_count_not_by_name():
    """The runner cuts impact text to a token budget, so each list must start with what a change reaches first:
    an alphabetical sort kept a.far and dropped z.near (gates/MISSION.md, phase 2)."""
    onto = Ontology()
    for nid in ("Symbol:m.seed", "Symbol:z.near", "Symbol:a.far", "Field:A.alpha", "Field:Z.zeta", "Entity:A",
                "Entity:Z"):
        onto.add_node(nid)
    onto.add_edge("Symbol:z.near", "calls", "Symbol:m.seed")
    onto.add_edge("Symbol:a.far", "calls", "Symbol:z.near")
    onto.add_edge("Symbol:a.far", "readsField", "Field:A.alpha")
    onto.add_edge("Symbol:z.near", "writesField", "Field:Z.zeta")
    onto.add_edge("Entity:A", "hasField", "Field:A.alpha")
    onto.add_edge("Entity:Z", "hasField", "Field:Z.zeta")
    result = impact(onto, "Symbol:m.seed")
    assert result["callers"] == ["Symbol:z.near", "Symbol:a.far"]
    assert result["symbols"] == ["Symbol:m.seed", "Symbol:z.near", "Symbol:a.far"]
    assert result["fields"] == ["Field:Z.zeta", "Field:A.alpha"]
    assert result["entities"] == ["Entity:Z", "Entity:A"]


def test_impact_of_a_doctype_and_a_field(onto):
    result = impact(onto, "Entity:Field Order")
    assert result["symbols"] == [  # the controller, the handlers and the helpers record_submit passes doc to
        "Symbol:frappe_app.field_sales.doctype.field_order.field_order.FieldOrder",
        H + "check_discount", H + "line_amount", H + "record_submit", H + "total_rows"]
    assert result["contracts"] == []  # the handlers themselves carry no contract
    assert impact(onto, "Field:Field Order.approval_status")["symbols"] == [H + "check_discount", H + "record_submit"]
    with pytest.raises(KeyError):
        impact(onto, "Symbol:nope")


def test_trace_follows_requirement_to_contracts_symbols_and_evidence(onto):
    before = trace(onto, "Requirement:FO-1.R2")
    assert before["status"] == "proposed"
    assert before["text"].startswith("A discount above 10%")
    assert before["contracts"] == [{"id": "Contract:FO-1.C2", "status": "proposed", "text": "above 10% needs an approver",
                                    "symbols": [POLICY], "tests": [], "verifications": []}]
    record_evidence(onto, "FO-1", [SimpleNamespace(clause="C2", status="checked", method="hypothesis")])
    after = trace(onto, "Requirement:FO-1.R2")
    assert after["status"] == "confirmed"
    assert after["contracts"][0]["verifications"] == [{"id": "Verification:FO-1.C2", "status": "checked"}]


def test_neighbors_both_directions(onto):
    assert neighbors(onto, "Event:Field Order.validate") == ["Entity:Field Order", H + "check_discount"]
    assert neighbors(onto, "Entity:Field Order", "hasChild") == ["Entity:Field Order Item"]


def test_brief_lists_doctypes_fields_handlers_contracts_and_tests(onto):
    text = brief(onto, TEXT, max_tokens=400, words=FRAPPE)
    assert estimate_tokens(text) <= 400
    for expected in ["DocTypes:\n- Field Order (module Field Sales, submittable)",
                     "- Field Order.discount_percent: Percent",
                     "- Field Order.approval_status: Select (custom)",
                     "- Field Order.items: Table -> Field Order Item",
                     "- frappe_app.handlers.check_discount on Field Order.validate",
                     "- FO-1.C1 (R1) on frappe_app.handlers:required_approval: 10% or less needs no approval [proposed]",
                     "Tests:\n- tests/test_roles.py::test_get_roles_contract [proposed]",
                     "- FO-1.R1: A discount of 10% or less needs no approval. [proposed]"]:
        assert expected in text
    assert brief(onto, TEXT, max_tokens=400, words=FRAPPE) == text
    neutral = brief(onto, TEXT, max_tokens=400)  # the words a build with no adapter gives
    assert "Entities:\n- Field Order (module Field Sales, lockable)" in neutral
    assert neutral == text.replace("DocTypes:", "Entities:").replace(", submittable)", ", lockable)").replace(
        ", child table)", ", child)").replace("(controller of ", "(implementation of ")


def test_impact_text_names_entities_in_the_adapters_words(onto):
    """impact_text is concepts_for_text, then impact, as plain lines; ids of entities and events, and the entities
    list, carry the words of the first enabled adapter (SPEC section 5.2)."""
    from ontofactory.ontology import impact_text

    text = impact_text(onto, "field order discounts", words=FRAPPE)
    assert text.startswith("- DocType:Field Order: ") and "; doctypes DocType:Field Order" in text
    assert impact_text(onto, "field order discounts") == text.replace("DocType:", "Entity:").replace(
        "; doctypes ", "; entities ")
    assert impact_text(onto, "zebra quantum") == "No ontology concept matched this item."


def test_impact_text_keeps_the_nearest_ids_of_every_list_within_its_token_cap():
    """Each list is ordered by hop count (ontology.impact); the text keeps the first ids of every list, as many as
    the cap allows, and says how many it left out."""
    from ontofactory.ontology.brief import impact_lines

    near = [f"Symbol:app.near_{n:03}" for n in range(300)]
    report = {"node": "Entity:Sales Order", "callers": near, "symbols": near, "fields": ["Field:Sales Order.a"]}
    text = impact_lines([report], 400, FRAPPE)
    assert len(text) <= 400 * 4 and text.startswith("- DocType:Sales Order: callers Symbol:app.near_000, ")
    assert "Field:Sales Order.a" in text and " more" in text and "near_299" not in text
    lone = [{"node": "Field:X.y", "callers": ["Symbol:a"]}]
    assert impact_lines(lone, 400, FRAPPE) == "- Field:X.y: callers Symbol:a"
    assert impact_lines([], 400, FRAPPE) == "No ontology concept matched this item."


def test_a_list_the_cap_cuts_keeps_the_concepts_own_entity_and_fields_first():
    """A save override on a mixin handles the save event of every model that inherits it, and a mixin method seeded
    once per model reads each model's metadata: all of them sit at hop 0, before shop.Order in id order. When the cap
    cuts a list, the concept's entity, its child entities and their fields come first; a list the cap does not cut
    keeps its hop order."""
    from ontofactory.ontology import impact_text
    from ontofactory.ontology.brief import impact_lines

    onto, prov = Ontology(), {"source": "test"}
    for key in ("shop.Order", "shop.OrderLine", *(f"app.Model{n:02}" for n in range(60))):
        label = {"shop.Order": "Order", "shop.OrderLine": "Order Line"}.get(key, key)
        onto.add_node(f"Entity:{key}", label=label, prov=prov)
        onto.add_node(f"Field:{key}.metadata", label="Metadata", prov=prov,
                      props={"entity": key, "fieldname": "metadata", "fieldtype": "JSONField", "semtype": "other"})
        onto.add_edge(f"Entity:{key}", "hasField", f"Field:{key}.metadata", prov=prov)
        onto.add_node(f"Event:{key}.save", props={"entity": key, "event": "save"}, prov=prov)
        onto.add_edge(f"Event:{key}.save", "on", f"Entity:{key}", prov=prov)
        onto.add_edge("Symbol:core.MetadataMixin.save", "handles", f"Event:{key}.save", prov=prov)
        onto.add_edge("Symbol:core.MetadataMixin.get_metadata", "readsField", f"Field:{key}.metadata", prov=prov)
    onto.add_edge("Entity:shop.Order", "hasChild", "Entity:shop.OrderLine", prov=prov)
    line = impact_text(onto, "order").splitlines()[0]
    assert line.startswith("- Entity:shop.Order: symbols ") and " more" in line
    assert ("entities Entity:shop.Order, Entity:shop.OrderLine, Entity:app.Model00, " in line
            and "fields Field:shop.Order.metadata, Field:shop.OrderLine.metadata, Field:app.Model00.metadata, " in line)
    whole = [{"node": "Entity:crm.Lead", "entities": ["Entity:crm.Contact", "Entity:crm.Lead"]}]
    assert impact_lines(whole, 400, NEUTRAL_WORDS, [{"Entity:crm.Lead"}]) == \
        "- Entity:crm.Lead: entities Entity:crm.Contact, Entity:crm.Lead"


def test_brief_never_exceeds_the_budget_and_keeps_every_section_when_tight(onto):
    texts = [TEXT, "credit hold on customers", "who can submit field orders", "quantity on order items"]
    for text in texts:
        full = brief(onto, text, max_tokens=10_000)
        for budget in range(0, estimate_tokens(full) + 2):
            out = brief(onto, text, max_tokens=budget)
            assert len(out) <= budget * 4
            assert out == "" or out.startswith("Ontology brief")
    tight = brief(onto, TEXT, max_tokens=90, words=FRAPPE)
    assert all(f"{name}:" in tight for name in ("DocTypes", "Fields", "Handlers", "Contracts"))


def test_brief_is_empty_when_nothing_matches(onto):
    assert brief(onto, "zebra quantum", max_tokens=400) == ""


def test_summary_is_json_ready_and_counts_the_drop_report(onto):
    s = summary(onto)
    assert json.loads(json.dumps(s)) == s
    assert s["problems"] == 0 and s["problem_examples"] == []
    # record_submit sets a custom field made in install.py, which this build (no code paths) cannot see
    assert s["dropped_by_relation"] == {"handles": 2, "implements": 1, "on": 1, "readsField": 2, "refinedBy": 1,
                                        "writesField": 1}
    assert s["dropped"] == 8 and s["warnings"] == 1
    assert s["classes"]["Requirement"] == 3 and s["relations"]["calls"] == 1
    assert s["pii"] == {}  # the fixture app holds no personal data
    onto.add_node("Field:Customer.email_id", props={"pii": "email_address", "pii_from": "declared"})
    assert summary(onto)["pii"] == {"email_address": 1}
