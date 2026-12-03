"""Ontology schema and store: the DESIGN.md triples, validate(), merge rules, deterministic save/load."""

import json
import re
from pathlib import Path

import pytest

from ontofactory.ontology import ALLOWED, CLASSES, REQUIRED_PROPS, Ontology, validate_triple

DESIGN = Path(__file__).resolve().parents[1] / "docs" / "DESIGN.md"


def small() -> Ontology:
    onto = Ontology()
    onto.add_node("Entity:Sales Order", props={"module": "Selling"})
    onto.add_node("Field:Sales Order.customer", label="Customer",
                  props={"entity": "Sales Order", "fieldname": "customer", "fieldtype": "Link", "semtype": "reference"})
    onto.add_node("Entity:Customer")
    onto.add_edge("Entity:Sales Order", "hasField", "Field:Sales Order.customer")
    onto.add_edge("Field:Sales Order.customer", "linksTo", "Entity:Customer")
    return onto


def test_schema_is_exactly_the_design_doc():
    text = DESIGN.read_text(encoding="utf-8")
    block = text.split("Allowed triples", 1)[1].split("```", 2)[1]
    words = block.split()
    assert set(zip(*[iter(words)] * 3)) == ALLOWED
    assert len(ALLOWED) == 34
    classes = re.search(r"Classes: `([^`]+)`", text)[1]
    assert tuple(c.strip() for c in classes.split(",")) == CLASSES
    assert set(REQUIRED_PROPS) == set(CLASSES)
    assert validate_triple("Test", "verifies", "Trusted")
    assert not validate_triple("Contract", "refinedBy", "Requirement")


def test_validate_reports_each_kind_of_problem():
    onto = small()
    assert onto.validate() == []
    onto.add_edge("Entity:Customer", "linksTo", "Entity:Sales Order")
    onto.add_edge("Field:Sales Order.customer", "linksTo", "Entity:Ghost")
    onto.add_node("Field:Sales Order.bad", props={"entity": "Sales Order"})
    onto.add_node("Widget:x")
    onto.add_node("Entity:Item", status="certified")
    onto.add_node("Field:Customer.code", props={"entity": "Customer", "fieldname": "code", "fieldtype": "Data",
                                                "semtype": "price"})
    onto.add_edge("Entity:Customer", "hasField", "Field:Customer.code")
    onto.add_edge("Entity:Sales Order", "hasField", "Field:Customer.code")
    problems = onto.validate()
    assert len(problems) == 8
    assert any("(Entity, linksTo, Entity) is not an allowed triple" in p for p in problems)
    assert any("Entity:Ghost" in p and "endpoint node missing" in p for p in problems)
    assert any("Field:Sales Order.bad" in p and "'fieldname', 'fieldtype', 'semtype'" in p for p in problems)
    assert "node 'Field:Sales Order.bad': 0 hasField owners, not 1" in problems
    assert any("unknown class 'Widget'" in p for p in problems)
    assert any("Entity:Item" in p and "without a recorded approver" in p for p in problems)
    assert "node 'Field:Customer.code': semtype 'price' is not one of SEMTYPES" in problems
    assert "node 'Field:Customer.code': 2 hasField owners, not 1" in problems

    onto.add_node("Entity:Item", status="certified",
                  prov={"source": "review", "ref": "PR 3", "approver": "sandbox-operator (simulated)"})
    assert len(onto.validate()) == 7


def test_add_rejects_unknown_status_and_mismatched_class():
    onto = Ontology()
    with pytest.raises(ValueError, match="unknown status"):
        onto.add_node("Entity:X", status="done")
    with pytest.raises(ValueError, match="does not start with class"):
        onto.add_node("Entity:X", cls="Field")
    with pytest.raises(ValueError, match="unknown status"):
        onto.add_edge("A:a", "calls", "B:b", status="maybe")


def test_readding_merges_props_and_status_only_rises():
    onto = Ontology()
    onto.add_node("Symbol:a.f", props={"kind": "function"}, status="proposed", confidence=0.4,
                  prov={"source": "llm", "ref": "x"})
    node = onto.add_node("Symbol:a.f", props={"module": "a"}, prov={"source": "ast", "ref": "a.py:1"})
    assert node is onto.get("Symbol:a.f")
    assert node["props"] == {"kind": "function", "module": "a"}
    assert (node["status"], node["prov"]["source"], node["confidence"]) == ("confirmed", "ast", 1.0)
    onto.add_node("Symbol:a.f", status="proposed", prov={"source": "llm", "ref": "y"})
    assert (node["status"], node["prov"]["source"]) == ("confirmed", "ast")
    assert node["label"] == "a.f"


def test_out_inn_and_nodes_of():
    onto = small()
    assert [e["dst"] for e in onto.out("Entity:Sales Order")] == ["Field:Sales Order.customer"]
    assert onto.out("Field:Sales Order.customer", "hasField") == []
    assert [e["src"] for e in onto.inn("Entity:Customer", "linksTo")] == ["Field:Sales Order.customer"]
    assert [n["id"] for n in onto.nodes_of("Entity")] == ["Entity:Customer", "Entity:Sales Order"]
    assert onto.get("Entity:Nope") is None
    for role, rel in [("Role:Z", "canRead"), ("Role:A", "canWrite"), ("Role:A", "canRead")]:
        onto.add_node(role)
        onto.add_edge(role, rel, "Entity:Customer")
    assert [(e["src"], e["rel"]) for e in onto.inn("Entity:Customer")] == [
        ("Field:Sales Order.customer", "linksTo"), ("Role:A", "canRead"), ("Role:A", "canWrite"), ("Role:Z", "canRead")]
    assert [e["rel"] for e in onto.out("Role:A")] == ["canRead", "canWrite"]


def test_merge_upserts_nodes_edges_and_report():
    a, b = small(), Ontology()
    b.add_node("Entity:Customer", props={"module": "Selling"})
    b.add_node("Role:Sales User")
    b.add_edge("Role:Sales User", "canRead", "Entity:Customer")
    b.report["dropped"].append({"src": "Symbol:x", "rel": "handles", "dst": "Event:Item.validate", "reason": "r"})
    assert a.merge(b) is a
    assert a.get("Entity:Customer")["props"] == {"module": "Selling"}
    assert [e["src"] for e in a.inn("Entity:Customer")] == ["Field:Sales Order.customer", "Role:Sales User"]
    a.merge(b)
    assert len(a.report["dropped"]) == 1
    assert (a.stats()["nodes"], a.stats()["edges"]) == (4, 3)


def test_stats_counts_by_class_relation_and_status():
    onto = small()
    onto.add_edge("Entity:Sales Order", "hasChild", "Entity:Customer", status="proposed")
    assert onto.stats() == {
        "nodes": 3, "edges": 3,
        "classes": {"Entity": 2, "Field": 1},
        "relations": {"hasChild": 1, "hasField": 1, "linksTo": 1},
        "node_status": {"confirmed": 3},
        "edge_status": {"confirmed": 2, "proposed": 1},
    }


def test_save_is_byte_identical_across_insertion_order_and_round_trips(tmp_path):
    a = small()
    a.report["warnings"] += ["w2", "w1"]
    b = Ontology()
    for n in reversed(list(a.nodes.values())):
        b.add_node(n["id"], n["cls"], n["label"], n["props"], n["prov"], n["status"], n["confidence"])
    for e in reversed(list(a.edges.values())):
        b.add_edge(e["src"], e["rel"], e["dst"], e["prov"], e["status"], e["confidence"])
    b.report["warnings"] += ["w1", "w2"]
    a.save(tmp_path / "a.json")
    b.save(tmp_path / "out" / "b.json")
    raw = (tmp_path / "a.json").read_bytes()
    assert raw == (tmp_path / "out" / "b.json").read_bytes()
    assert b"\r\n" not in raw
    data = json.loads(raw)
    assert [n["id"] for n in data["nodes"]] == sorted(a.nodes)
    assert data["report"]["warnings"] == ["w1", "w2"]

    loaded = Ontology.load(tmp_path / "a.json")
    assert loaded.nodes == a.nodes and loaded.edges == a.edges
    assert [e["dst"] for e in loaded.out("Entity:Sales Order")] == ["Field:Sales Order.customer"]


def test_save_writes_version_2_with_meta_and_load_reads_it_back(tmp_path):
    onto = small()
    onto.meta = {"adapters": {"frappe": 1}}
    onto.save(tmp_path / "o.json")
    raw = (tmp_path / "o.json").read_text(encoding="utf-8")
    assert raw.startswith('{"version": 2,\n"meta": {"adapters": {"frappe": 1}},\n"report": ')
    assert Ontology.load(tmp_path / "o.json").meta == {"adapters": {"frappe": 1}}
    assert Ontology().meta == {}
