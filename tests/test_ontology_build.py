"""build_ontology on the fixture app, specs and three real ERPNext DocTypes: confirm-or-drop rule."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ontofactory.ast_index import build_code_graph
from ontofactory.ontology import Ontology, build_ontology, concepts_for_text, impact, record_evidence
from ontofactory.ontology.build import from_code_graph

APP = Path(__file__).parent / "fixtures" / "frappe_app"
SRC = Path(__file__).resolve().parents[1] / "src"
# ERPNext v16.61.0 source (GPL, never vendored here): the sibling larkspur-erp extract, or the
# sparse checkout CI makes (.github/workflows/ci.yml sets ONTOFACTORY_ERPNEXT_SRC).
ERPNEXT = Path(os.environ.get("ONTOFACTORY_ERPNEXT_SRC")
               or Path(__file__).resolve().parents[2] / "larkspur-erp" / ".ontofactory" / "upstream" / "erpnext")
H = "Symbol:frappe_app.handlers."
POLICY = H + "required_approval"

SPECS = APP / "specs"  # specs/FO-1/intent.md and contracts.py, as the plan stage writes them


@pytest.fixture
def onto() -> Ontology:
    return build_ontology({"doctype_sources": [APP], "specs_dir": SPECS})


def edge(onto: Ontology, src: str, rel: str, dst: str) -> dict:
    return onto.edges[(src, rel, dst)]


def dropped(onto: Ontology) -> dict[tuple[str, str, str], str]:
    return {(d["src"], d["rel"], d["dst"]): d["reason"] for d in onto.report["dropped"]}


def test_metadata_facts_are_confirmed_and_valid(onto):
    assert onto.validate() == []
    assert onto.get("DocType:Field Order")["props"] == {"module": "Field Sales", "istable": False, "is_submittable": True}
    assert onto.get("DocType:Field Order Item")["props"]["istable"] is True
    fields = {e["dst"] for e in onto.out("DocType:Field Order", "hasField")}
    assert "Field:Field Order.discount_percent" in fields and "Field:Field Order.items_section" not in fields
    assert edge(onto, "DocType:Field Order", "hasChild", "DocType:Field Order Item")["status"] == "confirmed"
    links = {e["src"]: e["dst"] for e in onto.edges.values() if e["rel"] == "linksTo"}
    assert links["Field:Field Order.customer"] == "DocType:Customer"
    assert links["Field:Field Order.amended_from"] == "DocType:Field Order"
    assert "Field:Field Order.party" not in links  # Dynamic Link names a field, not a DocType
    assert onto.get("DocType:Customer")["props"]["stub"] is True
    roles = sorted((e["src"], e["rel"]) for e in onto.inn("DocType:Field Order") if e["src"].startswith("Role:"))
    assert roles == [("Role:Auditor", "canRead"), ("Role:Field Sales Manager", "canRead"),
                     ("Role:Field Sales Manager", "canSubmit"), ("Role:Field Sales Manager", "canWrite"),
                     ("Role:Field Sales User", "canRead"), ("Role:Field Sales User", "canWrite")]
    assert onto.get("Role:Guest") is None
    assert all(e["status"] == "confirmed" for e in onto.edges.values() if e["prov"]["source"].startswith("frappe."))


def test_custom_fields_attach_to_their_doctype(onto):
    status = onto.get("Field:Field Order.approval_status")
    assert status["props"]["custom"] is True and status["label"] == "Approval Status"
    assert ("DocType:Customer", "hasField", "Field:Customer.credit_hold") in onto.edges
    assert onto.get("Field:Field Order.approval_section") is None


def test_handlers_resolve_in_source_or_are_dropped_with_reasons(onto):
    for handler, event in [("check_discount", "Field Order.validate"), ("record_submit", "Field Order.on_submit"),
                           ("check_item", "Field Order Item.validate"), ("audit_trash", "*.on_trash")]:
        assert edge(onto, H + handler, "handles", f"DocEvent:{event}")["status"] == "confirmed"
    assert onto.get(H + "check_discount")["prov"] == {"source": "ast", "ref": "frappe_app/handlers.py:6"}
    assert onto.out("DocEvent:*.on_trash", "on") == []
    gone = dropped(onto)
    assert gone[(H + "missing_handler", "handles", "DocEvent:Field Order.on_submit")] == \
        "frappe_app.handlers defines no function 'missing_handler'"
    assert gone[("DocEvent:Ghost DocType.on_update", "on", "DocType:Ghost DocType")] == \
        "DocType 'Ghost DocType' is not in the loaded metadata"
    assert (H + "record_submit", "handles", "DocEvent:Ghost DocType.on_update") in gone
    assert onto.get(H + "missing_handler") is None and onto.get("DocEvent:Ghost DocType.on_update") is None
    assert onto.report["warnings"] == [
        "frappe_app/hooks.py: line 25: doc_events key tuple(period_doctypes) is not a literal; skipped"]


def test_field_access_is_kept_only_for_fields_the_doctype_has(onto):
    def names(sym: str, rel: str) -> list[str]:
        return [e["dst"].split(":", 1)[1] for e in onto.out(sym, rel)]

    assert names(H + "check_discount", "readsField") == [
        "Field Order Item.qty", "Field Order Item.rate",  # the rows of doc.items it loops over
        "Field Order.approved_by", "Field Order.discount_percent", "Field Order.items"]
    assert names(H + "check_discount", "writesField") == ["Field Order Item.amount", "Field Order.approval_status"]
    assert names(H + "record_submit", "writesField") == ["Field Order.approval_status"]  # doc.set(...); a custom field
    assert names(H + "check_item", "readsField") == ["Field Order Item.qty"]
    assert dropped(onto)[(H + "check_discount", "readsField", "Field:Field Order.legacy_discount_flag")] == \
        "'Field Order' has no field 'legacy_discount_flag'"
    assert not any(d["dst"].endswith((".flags", ".name", ".save")) for d in onto.report["dropped"])


def test_field_nodes_keep_the_flags_their_metadata_states(onto):
    """R-COPY, R-MONEY and R-ACCESS read copy, submit-edit and field-level access semantics from Field nodes
    (gates/MISSION.md, phase 2)."""
    assert onto.get("Field:Field Order.approved_by")["props"] == {
        "doctype": "Field Order", "fieldname": "approved_by", "fieldtype": "Link", "options": "User", "permlevel": 1,
        "read_only": 1, "no_copy": 1, "allow_on_submit": 1}
    assert onto.get("Field:Field Order.grand_total")["props"]["no_copy"] == 0  # stated, so kept
    assert onto.get("Field:Field Order.order_date")["props"]["default"] == "Today"
    assert "no_copy" not in onto.get("Field:Field Order.discount_percent")["props"]


def test_custom_fields_made_in_code_end_the_false_drops_on_the_fields_a_handler_uses():
    """Larkspur makes Sales Order.custom_order_source in after_install code, so the build dropped both true edges
    of the handler that sets it (gates/MISSION.md, phase 2). Custom fields now also come from literal
    create_custom_fields calls under the code paths."""
    gone = dropped(build_ontology(doctype_sources=[APP]))
    for rel in ("readsField", "writesField"):
        assert gone[(H + "record_submit", rel, "Field:Field Order.order_source")] == \
            "'Field Order' has no field 'order_source'"
    onto = build_ontology(doctype_sources=[APP], code_paths=[APP])
    assert onto.validate() == []
    source = onto.get("Field:Field Order.order_source")
    assert source["props"] == {"doctype": "Field Order", "fieldname": "order_source", "fieldtype": "Select",
                               "options": "\nPhone\nEmail", "custom": True, "no_copy": 1, "allow_on_submit": 0,
                               "reqd": 0, "default": None}
    assert (source["status"], source["prov"]) == (
        "confirmed", {"source": "frappe.create_custom_fields", "ref": "frappe_app/install.py:7#order_source"})
    for rel in ("readsField", "writesField"):
        assert edge(onto, H + "record_submit", rel, "Field:Field Order.order_source")["status"] == "confirmed"
    assert not any(d["dst"] == "Field:Field Order.order_source" for d in onto.report["dropped"])
    assert onto.get("Field:Field Order.source_section") is None  # layout only
    assert ("DocType:Customer", "hasField", "Field:Customer.region") in onto.edges  # a tuple of DocTypes
    assert onto.get("Field:Field Order.region")["props"]["fieldtype"] == "Data"
    assert "frappe_app/install.py: line 32: create_custom_fields entry 'Field Order' is not a literal; skipped" \
        in onto.report["warnings"]


def test_field_access_follows_doc_into_helpers_and_child_row_loops():
    """Larkspur's discount handler passes doc to helpers and loops over its rows, so impact() of a Sales Order
    Item field reached no symbol (gates/MISSION.md, phase 2)."""
    onto = build_ontology(doctype_sources=[APP], code_graph=build_code_graph([APP], backend="pyast"))
    assert onto.validate() == []

    def fields(sym: str, rel: str) -> list[str]:
        return [e["dst"] for e in onto.out(H + sym, rel)]

    assert fields("total_rows", "writesField") == ["Field:Field Order.grand_total"]  # doc passed to a helper
    assert fields("line_amount", "readsField") == [  # a row of doc.items passed on with doc
        "Field:Field Order Item.qty", "Field:Field Order Item.rate", "Field:Field Order.discount_percent"]
    assert edge(onto, H + "line_amount", "readsField", "Field:Field Order Item.rate")["prov"] == {
        "source": "ast", "ref": "frappe_app/handlers.py:48"}
    assert onto.get(H + "line_amount")["prov"] == {"source": "ast", "ref": "frappe_app/handlers.py:48"}
    assert impact(onto, "Field:Field Order Item.rate")["symbols"] == [
        H + "check_discount", H + "line_amount", H + "total_rows", H + "record_submit"]
    assert fields("required_approval", "readsField") == []  # it gets doc.discount_percent, not doc


def test_controller_convention_confirms_or_drops(onto):
    ok = "Symbol:frappe_app.field_sales.doctype.field_order.field_order.FieldOrder"
    assert edge(onto, ok, "implements", "DocType:Field Order")["status"] == "confirmed"
    assert onto.get(ok)["props"] == {"kind": "class", "module": "frappe_app.field_sales.doctype.field_order.field_order"}
    bad = "Symbol:frappe_app.field_stock.doctype.field_order_item.field_order_item.FieldOrderItem"
    assert dropped(onto)[(bad, "implements", "DocType:Field Order Item")] ==         "field_order_item.py defines no class 'FieldOrderItem'"


def test_module_filter_turns_other_modules_into_stubs():
    onto = build_ontology(doctype_sources=[APP], modules=["field sales"])
    assert onto.get("DocType:Field Order Item")["props"] == {"stub": True}
    assert ("DocType:Field Order", "hasChild", "DocType:Field Order Item") in onto.edges
    assert edge(onto, H + "check_item", "handles", "DocEvent:Field Order Item.validate")["status"] == "confirmed"
    assert dropped(onto)[(H + "check_item", "readsField", "Field:Field Order Item.qty")] == \
        "metadata for 'Field Order Item' is not loaded; cannot check field 'qty'"

    custom_only = build_ontology(doctype_sources=[APP], modules=["Nothing"])
    assert [n["id"] for n in custom_only.nodes_of("Field")] == [
        "Field:Customer.credit_hold", "Field:Field Order.approval_status"]
    assert custom_only.get("DocType:Field Order")["props"] == {"stub": True}
    assert (H + "check_item", "handles", "DocEvent:Field Order Item.validate") in dropped(custom_only)


def test_specs_enter_as_proposed_and_bad_requirement_refs_drop(onto):
    r2 = onto.get("Requirement:FO-1.R2")
    assert r2["status"] == "proposed"
    assert r2["props"] == {"item": "FO-1", "requirement": "R2",
                           "text": "A discount above 10% needs Field Sales Manager approval, recorded on the order."}
    assert [n["id"] for n in onto.nodes_of("Contract")] == [
        "Contract:FO-1.C1", "Contract:FO-1.C2", "Contract:FO-1.C9", "Contract:FO-1.P1"]
    assert onto.get("Contract:FO-1.P1")["props"]["kind"] == "requires"
    assert onto.get("Contract:FO-1.C2")["props"]["text"] == "above 10% needs an approver"
    assert edge(onto, "Requirement:FO-1.R1", "refinedBy", "Contract:FO-1.C1")["status"] == "proposed"
    assert edge(onto, "Requirement:FO-1.R2", "refinedBy", "Contract:FO-1.C2")["status"] == "proposed"
    assert dropped(onto)[("Requirement:FO-1.R9", "refinedBy", "Contract:FO-1.C9")] == \
        "intent.md of FO-1 has no requirement R9"
    assert {e["src"] for e in onto.inn(POLICY, "constrains")} == {
        "Contract:FO-1.C1", "Contract:FO-1.C2", "Contract:FO-1.C9", "Contract:FO-1.P1"}
    assert onto.get(POLICY)["status"] == "confirmed"  # the target exists in source
    assert edge(onto, "Trusted:FO-1.T1", "guards", "Symbol:frappe.get_roles")["status"] == "proposed"
    assert onto.get("Symbol:frappe.get_roles")["status"] == "proposed"  # no source for frappe here
    test = "Test:tests/test_roles.py::test_get_roles_contract"
    assert edge(onto, test, "verifies", "Trusted:FO-1.T1")["status"] == "proposed"
    assert onto.validate() == []


def test_evidence_promotes_and_a_refutation_demotes(onto):
    proved = SimpleNamespace(clause="C1", status="proved", method="exhaustive", inputs_checked=202)
    checked = SimpleNamespace(clause="C2", status="checked", method="hypothesis")
    passed = SimpleNamespace(id="T1", test="tests/test_roles.py::test_get_roles_contract", status="passed")
    record_evidence(onto, "FO-1", [proved, checked, SimpleNamespace(clause="C77", status="proved", method="x")], [passed])
    status = {n: onto.get(n)["status"] for n in ["Contract:FO-1.C1", "Contract:FO-1.C2", "Contract:FO-1.P1",
                                                 "Requirement:FO-1.R1", "Requirement:FO-1.R2", "Requirement:FO-1.R3",
                                                 "Trusted:FO-1.T1", "Test:tests/test_roles.py::test_get_roles_contract"]}
    assert status == {"Contract:FO-1.C1": "confirmed", "Contract:FO-1.C2": "confirmed", "Contract:FO-1.P1": "proposed",
                      "Requirement:FO-1.R1": "confirmed", "Requirement:FO-1.R2": "confirmed",
                      "Requirement:FO-1.R3": "proposed", "Trusted:FO-1.T1": "confirmed",
                      "Test:tests/test_roles.py::test_get_roles_contract": "confirmed"}
    assert edge(onto, "Contract:FO-1.C1", "constrains", POLICY)["status"] == "confirmed"
    assert edge(onto, "Requirement:FO-1.R1", "refinedBy", "Contract:FO-1.C1")["status"] == "confirmed"
    assert onto.get("Verification:FO-1.C1")["props"] == {"status": "proved", "method": "exhaustive", "inputs_checked": 202}
    assert onto.get("Verification:FO-1.C77") is None
    assert onto.validate() == []

    record_evidence(onto, "FO-1", [SimpleNamespace(clause="C1", status="refuted", method="exhaustive")])
    assert onto.get("Contract:FO-1.C1")["status"] == "proposed"
    assert onto.get("Requirement:FO-1.R1")["status"] == "proposed"
    assert edge(onto, "Requirement:FO-1.R1", "refinedBy", "Contract:FO-1.C1")["status"] == "proposed"


def test_claimed_evidence_on_a_proposed_edge_does_not_count(onto):
    onto.add_node("Verification:FO-1.C1", props={"status": "proved"}, prov={"source": "llm", "ref": "chat"})
    onto.add_edge("Verification:FO-1.C1", "evidences", "Contract:FO-1.C1", status="proposed")
    record_evidence(onto, "FO-1")
    assert onto.get("Contract:FO-1.C1")["status"] == "proposed"


def test_code_graph_symbol_resolves_a_handler_with_no_source():
    graph = Ontology()
    graph.add_node(H + "missing_handler", props={"kind": "function"}, prov={"source": "graphify", "ref": "EXTRACTED"})
    onto = build_ontology(doctype_sources=[APP], code_graph=graph)
    assert edge(onto, H + "missing_handler", "handles", "DocEvent:Field Order.on_submit")["status"] == "confirmed"
    assert onto.out(H + "missing_handler", "readsField") == []


def test_from_code_graph_maps_kinds_relations_and_graphify_labels():
    graph = SimpleNamespace(backend="graphify", nodes=[
        {"id": "lfs.policy", "kind": "module", "label": "policy", "file": "/src/lfs/policy.py", "line": 1},
        {"id": "lfs.policy.Base", "kind": "class", "label": "Base", "file": "/src/lfs/policy.py", "line": 3},
        {"id": "lfs.policy.Base.check", "kind": "method", "label": "check", "file": "/src/lfs/policy.py", "line": 4},
        {"id": "lfs.policy.decide", "kind": "function", "label": "decide", "file": "/src/lfs/policy.py", "line": 9},
        {"id": "frappe.get_roles", "kind": "external", "label": "frappe.get_roles", "file": None, "line": None},
        {"id": "lfs.policy.decide.__doc__", "kind": "rationale", "label": "doc", "file": None, "line": None},
    ], edges=[
        {"src": "lfs.policy", "rel": "contains", "dst": "lfs.policy.Base", "confidence_label": "EXTRACTED"},
        {"src": "lfs.policy", "rel": "contains", "dst": "lfs.policy.decide", "confidence_label": "EXTRACTED"},
        {"src": "lfs.policy.Base", "rel": "method", "dst": "lfs.policy.Base.check", "confidence_label": "EXTRACTED"},
        {"src": "lfs.policy.decide", "rel": "calls", "dst": "frappe.get_roles", "confidence_label": "EXTRACTED"},
        {"src": "lfs.policy.decide", "rel": "calls", "dst": "lfs.policy.Base.check", "confidence_label": "INFERRED"},
        {"src": "lfs.policy.Base.check", "rel": "calls", "dst": "lfs.policy.decide", "confidence_label": "AMBIGUOUS"},
        {"src": "lfs.policy.Base", "rel": "inherits", "dst": "frappe.get_roles", "confidence_label": "EXTRACTED"},
    ])
    onto = from_code_graph(graph)
    assert onto.validate() == []
    assert [n["id"] for n in onto.nodes_of("Module")] == ["Module:lfs.policy"]
    assert onto.get("Symbol:frappe.get_roles")["status"] == "proposed"
    assert onto.get("Symbol:lfs.policy.decide")["prov"] == {"source": "code_graph.graphify", "ref": "/src/lfs/policy.py:9"}
    assert {e["dst"] for e in onto.out("Module:lfs.policy", "defines")} == {
        "Symbol:lfs.policy.Base", "Symbol:lfs.policy.Base.check", "Symbol:lfs.policy.decide"}
    calls = {(e["src"], e["dst"]): e["status"] for e in onto.edges.values() if e["rel"] == "calls"}
    assert calls == {("Symbol:lfs.policy.decide", "Symbol:frappe.get_roles"): "confirmed",
                     ("Symbol:lfs.policy.decide", "Symbol:lfs.policy.Base.check"): "proposed",
                     ("Symbol:lfs.policy.Base.check", "Symbol:lfs.policy.decide"): "ambiguous"}
    assert onto.stats()["relations"] == {"calls": 3, "defines": 3}


def test_real_code_graph_links_the_handler_to_the_policy_it_calls():
    graph = build_code_graph([APP], backend="pyast")
    onto = build_ontology(doctype_sources=[APP], specs_dir=SPECS, code_graph=graph)
    assert onto.validate() == []
    assert edge(onto, H + "check_discount", "calls", POLICY)["status"] == "confirmed"
    assert ("Module:frappe_app.handlers", "defines", H + "check_discount") in onto.edges
    assert edge(onto, H + "check_discount", "handles", "DocEvent:Field Order.validate")["status"] == "confirmed"
    assert {e["src"] for e in onto.inn(POLICY, "constrains")} == {
        "Contract:FO-1.C1", "Contract:FO-1.C2", "Contract:FO-1.C9", "Contract:FO-1.P1"}


def test_code_graph_refs_do_not_name_the_checkout_so_one_commit_builds_the_same_bytes_anywhere(tmp_path):
    """Replay rebuilds an ontology in a temporary checkout and in its own process, and route lines record its
    sha256: a ref that named the checkout's own path, or an order that followed the process's string hash seed,
    would differ in every copy."""
    build = ("import sys; from pathlib import Path; from ontofactory.ast_index import build_code_graph; "
             "from ontofactory.ontology import build_ontology; app = Path(sys.argv[1]); "
             "build_ontology(doctype_sources=[app], code_paths=[app], specs_dir=app / 'specs', "
             "code_graph=build_code_graph([app], 'pyast')).save(sys.argv[2])")
    saved = []
    for where, seed in (("one", "1"), ("two", "2")):
        app = shutil.copytree(APP, tmp_path / where / "frappe_app")
        subprocess.run([sys.executable, "-c", build, str(app), str(tmp_path / f"{where}.json")], check=True,
                       env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(SRC)})
        saved.append((tmp_path / f"{where}.json").read_bytes())
    assert saved[0] == saved[1] and tmp_path.as_posix().encode() not in saved[0]
    onto = Ontology.load(tmp_path / "one.json")
    assert onto.get("Module:frappe_app.handlers")["prov"]["ref"] == "frappe_app/handlers.py:1"
    assert onto.get("Field:Field Order.order_source") and onto.out(H + "line_amount", "readsField")


def test_inferred_code_graph_edges_are_confirmed_against_source_or_dropped():
    graph = SimpleNamespace(backend="graphify", nodes=[
        {"id": "frappe_app.handlers", "kind": "module", "file": "handlers.py", "line": 1},
        *({"id": f"frappe_app.handlers.{n}", "kind": "function", "file": "handlers.py", "line": 1}
          for n in ("check_discount", "record_submit", "required_approval")),
    ], edges=[
        {"src": "frappe_app.handlers.check_discount", "rel": "calls",
         "dst": "frappe_app.handlers.required_approval", "confidence_label": "INFERRED"},
        {"src": "frappe_app.handlers.record_submit", "rel": "calls",
         "dst": "frappe_app.handlers.required_approval", "confidence_label": "AMBIGUOUS"},
    ])
    onto = build_ontology(doctype_sources=[APP], code_graph=graph)
    assert edge(onto, H + "check_discount", "calls", POLICY)["status"] == "confirmed"  # the source has the call
    assert (H + "record_submit", "calls", POLICY) not in onto.edges
    assert dropped(onto)[(H + "record_submit", "calls", POLICY)] == (
        "frappe_app.handlers.record_submit has no call to frappe_app.handlers.required_approval in its source")


def test_verification_evidence_comes_from_a_receipt_json_written_for_this_spec(tmp_path):
    import json
    import shutil

    from ontofactory.lifecycle.runner import spec_hash

    specs = tmp_path / "specs"
    shutil.copytree(SPECS, specs)
    receipt = specs / "FO-1" / "receipt.json"
    evidence = {"clauses": [{"clause": "C1", "status": "proved", "method": "exhaustive", "inputs_checked": 101}],
                "trusted": [{"test": "tests/test_roles.py::test_get_roles_contract", "status": "passed"}]}
    receipt.write_text(json.dumps({"spec_hash": spec_hash(specs / "FO-1"), **evidence}), encoding="utf-8")
    onto = build_ontology(doctype_sources=[APP], specs_dir=specs)
    assert onto.get("Contract:FO-1.C1")["status"] == "confirmed"
    assert onto.get("Trusted:FO-1.T1")["status"] == "confirmed"
    assert onto.get("Contract:FO-1.C2")["status"] == "proposed"  # no evidence for C2

    receipt.write_text(json.dumps({"spec_hash": "0" * 64, **evidence}), encoding="utf-8")  # an older spec's proof
    onto = build_ontology(doctype_sources=[APP], specs_dir=specs)
    assert onto.get("Contract:FO-1.C1")["status"] == "proposed"
    assert any("written for another version of the spec" in w for w in onto.report["warnings"])


def test_config_shaped_like_ontofactory_config_and_saved_bytes_are_stable(tmp_path):
    config = SimpleNamespace(ontology=SimpleNamespace(doctype_sources=["frappe_app"], modules=[], code_paths=[]),
                             pdd=SimpleNamespace(specs_dir="frappe_app/specs"))
    first = build_ontology(config, root=APP.parent)
    second = build_ontology({"doctype_sources": [APP], "specs_dir": SPECS})
    first.save(tmp_path / "a.json")
    second.save(tmp_path / "b.json")
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()
    assert Ontology.load(tmp_path / "a.json").nodes == first.nodes
    assert first.get("Requirement:FO-1.R1")["prov"] == {"source": "spec.intent", "ref": "specs/FO-1/intent.md"}


def test_code_paths_resolve_spec_targets_without_doctype_sources():
    bare = build_ontology(specs_dir=SPECS)
    assert bare.get(POLICY)["status"] == "proposed" and "DocType" not in bare.stats()["classes"]
    with_code = build_ontology(specs_dir=SPECS, code_paths=[APP])
    assert with_code.get(POLICY)["props"] == {"kind": "function", "module": "frappe_app.handlers"}
    assert with_code.get(POLICY)["status"] == "confirmed"
    renamed = build_ontology(specs_dir=SPECS, code_paths=[(APP, "frappe_app")])
    assert renamed.get(POLICY)["status"] == "confirmed"


def test_three_real_erpnext_doctypes_by_path():
    paths = [ERPNEXT / "selling" / "doctype" / name / f"{name}.json"
             for name in ("sales_order", "sales_order_item", "customer")]
    onto = build_ontology(doctype_sources=paths)
    assert onto.validate() == [] and onto.report["dropped"] == []
    so = onto.get("DocType:Sales Order")["props"]
    assert (so["module"], so["is_submittable"]) == ("Selling", True)
    assert onto.get("DocType:Sales Order Item")["props"]["istable"] is True
    assert ("DocType:Sales Order", "hasChild", "DocType:Sales Order Item") in onto.edges
    assert ("Field:Sales Order.customer", "linksTo", "DocType:Customer") in onto.edges
    assert onto.get("Field:Sales Order.additional_discount_percentage")["props"]["fieldtype"] == "Float"
    assert ("Role:Sales Manager", "canSubmit", "DocType:Sales Order") in onto.edges
    assert ("Role:Stock User", "canRead", "DocType:Sales Order") in onto.edges
    assert ("Role:Stock User", "canWrite", "DocType:Sales Order") not in onto.edges
    assert onto.get("DocType:Company")["props"] == {"stub": True}
    for module, cls, doctype in [("sales_order", "SalesOrder", "Sales Order"),
                                 ("sales_order_item", "SalesOrderItem", "Sales Order Item"),
                                 ("customer", "Customer", "Customer")]:
        sym = f"Symbol:erpnext.selling.doctype.{module}.{module}.{cls}"
        assert edge(onto, sym, "implements", f"DocType:{doctype}")["status"] == "confirmed"
    hits = [nid for nid, _ in concepts_for_text(onto, "sales order discount approval", limit=5)]
    assert hits[0] == "DocType:Sales Order"
    assert any(h.startswith("Field:Sales Order.") and "discount" in h for h in hits)


def test_missing_sources_and_broken_files_are_warnings_not_crashes(tmp_path):
    app = tmp_path / "broken_app"
    (app / "fixtures").mkdir(parents=True)
    (app / "__init__.py").write_text("", encoding="utf-8")
    (app / "hooks.py").write_text("doc_events = {\n", encoding="utf-8")
    (app / "fixtures" / "custom_field.json").write_text("[{", encoding="utf-8")
    onto = build_ontology(doctype_sources=["broken_app", "no_such_dir"], specs_dir="specs", root=tmp_path)
    warnings = onto.report["warnings"]
    assert len(warnings) == 4
    assert warnings[0] == f"doctype source {(tmp_path / 'no_such_dir').as_posix()} does not exist"
    assert warnings[1].startswith("broken_app/fixtures/custom_field.json: unreadable custom_field fixture")
    assert warnings[2].startswith("broken_app/hooks.py: cannot parse")
    assert warnings[3] == f"specs dir {(tmp_path / 'specs').as_posix()} does not exist"
    assert onto.stats()["nodes"] == 0
