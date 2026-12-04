"""Auto Ontology's facts (SPEC sections 3.3 to 3.5): `infer normalize` turns a harvest into a snapshot, `infer certify`
and `infer reject` record a person's decisions, and the build applies them, with lapse when a fact's record changes.
The harvest here is made up over the committed Cedar Ridge catalog; no model or database runs."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.cli import main
from ontofactory.config import load_config
from ontofactory.lifecycle.runner import repo_ontology
from ontofactory.ontology import inferred, rdf
from ontofactory.ontology.query import concepts_for_text

CEDAR = Path(__file__).parent / "fixtures" / "cedar_ridge" / "repo"
SRC = Path(__file__).resolve().parents[1] / "src"
TERM = "term|Entity:ORD_HDR|Sales Order"
PII = "pii|Field:CUST_MSTR.EMAIL_ADDR|email_address"
WEAK_JOIN = "join|Field:ORD_HDR.APPR_BY|Field:EMP.EMP_ID"
GOOD_JOIN = "join|Field:ORD_HDR.CUST_REF|Field:CUST_MSTR.CUST_ID"


def measured(source, target, containment, joined, distinct):
    (st, sc), (tt, tc) = source.split("."), target.split(".")
    return {"source_table": st, "source_column": sc, "target_table": tt, "target_column": tc,
            "containment": containment, "joined_rows": joined, "source_distinct": distinct[0],
            "target_distinct": distinct[1], "source_values_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "target_values_sha256": hashlib.sha256(target.encode()).hexdigest()}


def harvest(repo: Path) -> None:
    """A made-up harvest in Auto Ontology's export form: ids are AO's own, and normalize must drop them."""
    catalog = json.loads((repo / ".ontofactory/catalog/cedar_ridge.json").read_text(encoding="utf-8"))
    described = {"CUST_MSTR": "Customer master records.", "CUST_MSTR.EMAIL_ADDR": "Where the customer gets mail."}
    tables = [{"id": f"t:{t['name']}", "name": t["name"], "description": described.get(t["name"], ""), "pk": [],
               "type": "BASE TABLE",
               "columns": [{"id": f"c:{t['name']}.{c['name']}", "name": c["name"], "type": c["type"],
                            "description": described.get(f"{t['name']}.{c['name']}", ""), "is_nullable": True,
                            "is_unique": False} for c in t["columns"]]}
              for t in catalog["schemas"][0]["tables"]]
    tables.append({"id": "t:GONE", "name": "GONE", "description": "A table the catalog does not have.", "columns": []})

    def attribute(aid, name, column, description=""):
        return {"id": aid, "name": name, "description": description, "column_id": f"c:{column}"}

    terms = [
        {"id": "u1", "name": "Sales Order", "description": "A customer's order for goods.", "represents": ["t:ORD_HDR"],
         "synonyms": ["Purchase  Order"], "generation_status": "generated",
         "columns_attributes": [attribute("a1", "Order Number", "ORD_HDR.ORD_NO", "The number of the order.")]},
        {"id": "u2", "name": "Customer", "represents": ["t:CUST_MSTR", "t:CUST_X"],
         "columns_attributes": [attribute("a2", "Customer ID", "CUST_MSTR.CUST_ID")]},
        {"id": "u3", "name": "Employee", "represents": ["t:EMP"],
         "columns_attributes": [attribute("a3", "Employee ID", "EMP.EMP_ID")]},
        {"id": "u4", "name": "ORD PROMO", "generation_status": "fallback", "represents": ["t:ORD_PROMO"],
         "columns_attributes": [attribute("a4", "Promotion ID", "PROMO.PROMO_ID")]},
    ]
    fks = [("a2", "ORD_HDR.CUST_REF"), ("a3", "ORD_HDR.APPR_BY"), ("a1", "ORD_LN.ORD_NO"), ("a4", "ORD_PROMO.PROMO_ID"),
           ("a2", "ITEM.ITEM_DESC")]
    document = {
        "data_layer": {"databases": [{"id": "d1", "dialect": "sqlite", "schemas": [
            {"id": "s1", "name": "main", "database_name": "cedar_ridge", "tables": tables}]}],
            "foreign_keys": [], "joins": []},
        "semantic_layer": {"terms": terms, "custom_analyses": [], "sql_attributes": {},
                           "semantic_fks": [{"column_attribute_id": a, "column_id": f"c:{c}", "use_in_join_paths": True}
                                            for a, c in fks]},
        "zones": [],
        "pii": {"scanned": 32, "decisions": [
            {"table_name": "CUST_MSTR", "column_name": "EMAIL_ADDR", "status": "pii", "category": "email_address",
             "confidence": 0.97, "source": "llm"},
            {"table_name": "CUST_MSTR", "column_name": "PHONE_NO", "status": "review", "category": "phone_number",
             "confidence": 0.7, "source": "llm"},
            {"table_name": "CUST_MSTR", "column_name": "TAX_ID", "status": "pii", "category": "government_id",
             "confidence": 0.99, "source": "rules"},
            {"table_name": "ITEM", "column_name": "ITEM_DESC", "status": "not_pii", "category": None,
             "confidence": 0.9, "source": "llm"},
            {"table_name": "EMP", "column_name": "EMP_NM", "status": "pii", "category": "not_a_category",
             "confidence": 0.9, "source": "llm"}]},
    }
    evidence = {"format": 1, "provenance": {
        "ao_commit": "d5217e0dc3326d1e8cb816068284c2fc561a5d88", "image_digest": "sha256:" + "0" * 64,
        "deployments": ["gpt-4.1", "text-embedding-3-small"], "egress_probe": "blocked", "data": "fictitious",
        "harvested_on": "2026-12-03"}, "joins": [
        measured("ORD_HDR.CUST_REF", "CUST_MSTR.CUST_ID", 1.0, 400, (60, 60)),
        measured("ORD_HDR.APPR_BY", "EMP.EMP_ID", 1.0, 368, (3, 8)),
        measured("ORD_LN.ORD_NO", "ORD_HDR.ORD_NO", 1.0, 1200, (400, 400)),
        measured("ORD_PROMO.PROMO_ID", "PROMO.PROMO_ID", 1.0, 90, (4, 10)),
        measured("ITEM.ITEM_DESC", "CUST_MSTR.CUST_ID", 1.0, 25, (25, 60))]}
    log = [{"deployment": "gpt-4.1", "path": "/openai/v1/chat/completions", "status": 200,
            "usage": {"prompt_tokens": 1200, "completion_tokens": 80}},
           {"deployment": "text-embedding-3-small", "path": "/openai/v1/embeddings", "status": 200,
            "usage": {"prompt_tokens": 300, "total_tokens": 300}}]
    folder = repo / inferred.FOLDER
    (folder / "autoontology.export.json").write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
    (folder / "autoontology.evidence.json").write_text(json.dumps(evidence, sort_keys=True), encoding="utf-8")
    (folder / "autoontology.gateway.jsonl").write_text("".join(json.dumps(x) + "\n" for x in log), encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(CEDAR, repo)
    harvest(repo)
    assert main(["infer", "normalize", "--repo", str(repo), "--name", "cedar_ridge"]) == 0
    return repo


def facts(repo):
    return {f["key"]: f for f in inferred.load((repo / inferred.SNAPSHOT).read_text(encoding="utf-8"))}


def build(repo):
    return repo_ontology(repo, load_config(repo))[0]


def test_normalize_maps_names_to_ids_and_writes_one_sorted_fact_per_line(repo):
    text = (repo / inferred.SNAPSHOT).read_text(encoding="utf-8")
    lines = text.split("\n")
    assert lines[0] == '{"format": 1,' and lines[1].startswith('"provenance": {') and lines[2] == '"facts": ['
    found = facts(repo)
    assert list(found) == sorted(found) and [json.loads(line.rstrip(","))["key"] for line in lines[3:-2]] == list(found)
    assert found[TERM] == {"key": TERM, "kind": "term", "target": "Entity:ORD_HDR", "value": "Sales Order",
                           "status": "proposed", "description": "A customer's order for goods.",
                           "synonyms": ["Purchase Order"]}
    assert found["term|Field:ORD_HDR.ORD_NO|Order Number"]["description"] == "The number of the order."
    assert {"term|Entity:CUST_MSTR|Customer", "term|Entity:CUST_X|Customer"} <= set(found)
    assert not [k for k in found if "ORD PROMO" in k or k.startswith("term|Field:PROMO")]  # a fallback term
    assert found["description|Entity:CUST_MSTR|Customer master records."]["status"] == "proposed"
    assert "description|Field:CUST_MSTR.EMAIL_ADDR|Where the customer gets mail." in found
    good, weak = found[GOOD_JOIN], found[WEAK_JOIN]
    assert good["status"] == "confirmed" and good["evidence"]["joined_rows"] == 400 and good["evidence"]["compatible"]
    assert weak["status"] == "proposed" and weak["evidence"]["source_distinct"] == 3
    assert found["join|Field:ORD_PROMO.PROMO_ID|Field:PROMO.PROMO_ID"]["status"] == "proposed"
    mismatched = found["join|Field:ITEM.ITEM_DESC|Field:CUST_MSTR.CUST_ID"]  # passes on values, but text to integer
    assert mismatched["status"] == "proposed" and mismatched["evidence"]["compatible"] is False
    assert found["pii|Field:CUST_MSTR.TAX_ID|government_id"] | {"confidence": 0} == {
        "key": "pii|Field:CUST_MSTR.TAX_ID|government_id", "kind": "pii", "target": "Field:CUST_MSTR.TAX_ID",
        "value": "government_id", "status": "confirmed", "confidence": 0, "source": "rules"}
    assert found[PII]["status"] == "proposed" and found[PII]["source"] == "llm"
    assert found["pii|Field:CUST_MSTR.PHONE_NO|phone_number"]["status"] == "proposed"  # review goes to a person too
    assert not [k for k in found if k.startswith(("pii|Field:ITEM", "pii|Field:EMP"))]
    assert "t:ORD_HDR" not in text and "c:ORD_HDR" not in text and "GONE" not in text  # no Auto Ontology id
    prov = json.loads(text)["provenance"]
    folder = repo / inferred.FOLDER
    assert (prov["calls"], prov["tokens_in"], prov["tokens_out"]) == (2, 1500, 80)
    assert prov["gateway_log_sha256"] == hashlib.sha256((folder / "autoontology.gateway.jsonl").read_bytes()
                                                        .replace(b"\r\n", b"\n")).hexdigest()
    assert prov["data"] == "fictitious" and prov["egress_probe"] == "blocked"


def test_normalize_writes_the_same_bytes_under_two_hash_seeds(repo):
    want = (repo / inferred.SNAPSHOT).read_bytes()
    (repo / inferred.SNAPSHOT).unlink()
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONHASHSEED": "12345"}
    subprocess.run([sys.executable, "-c", "import sys; from ontofactory.cli import main; sys.exit(main())", "infer",
                    "normalize", "--repo", str(repo), "--name", "cedar_ridge"], check=True, env=env,
                   capture_output=True)
    assert (repo / inferred.SNAPSHOT).read_bytes() == want


def test_normalize_refuses_an_unmeasured_join_a_count_that_is_no_number_and_a_harvest_with_no_record(repo, capsys):
    path = repo / inferred.EVIDENCE
    original = path.read_text(encoding="utf-8")

    def evidence_with(change):
        evidence = json.loads(original)
        change(evidence)
        path.write_text(json.dumps(evidence), encoding="utf-8")

    evidence_with(lambda e: e.update(joins=e["joins"][1:]))
    assert main(["infer", "normalize", "--repo", str(repo), "--name", "cedar_ridge"]) == 2
    assert "no measurement for the join ORD_HDR.CUST_REF -> CUST_MSTR.CUST_ID" in capsys.readouterr().err
    evidence_with(lambda e: e["joins"][0].update(joined_rows="400"))
    with pytest.raises(ValueError, match="joined_rows of the join ORD_HDR.CUST_REF -> CUST_MSTR.CUST_ID is not a"):
        inferred.normalize(repo, "cedar_ridge")
    evidence_with(lambda e: e["provenance"].pop("egress_probe"))
    with pytest.raises(ValueError, match="provenance has no egress_probe"):
        inferred.normalize(repo, "cedar_ridge")
    assert main(["infer", "normalize", "--repo", str(repo)]) == 2


def test_no_proposed_fact_reaches_the_build_before_a_decision(repo):
    onto = build(repo)
    assert onto.validate() == []
    assert not onto.nodes_of("Term") and not onto.report["dropped"]
    assert "synonyms" not in onto.get("Entity:ORD_HDR")["props"]
    assert "description" not in onto.get("Entity:CUST_MSTR")["props"]
    assert "pii" not in onto.get("Field:CUST_MSTR.EMAIL_ADDR")["props"]
    assert ("Field:ORD_HDR.APPR_BY", "linksTo", "Entity:EMP") not in onto.edges
    good = onto.edges[("Field:ORD_HDR.CUST_REF", "linksTo", "Entity:CUST_MSTR")]  # a confirmed join
    assert good["status"] == "confirmed" and good["prov"]["evidence"]["containment"] == 1.0
    assert good["prov"]["ref"] == GOOD_JOIN and good["prov"]["source"] == "autoontology"
    declared = onto.edges[("Field:ORD_LN.ORD_NO", "linksTo", "Entity:ORD_HDR")]
    assert declared["prov"]["source"] == "sql.catalog"  # a declared key keeps its own record
    assert onto.get("Field:CUST_MSTR.TAX_ID")["props"]["pii_from"] == "autoontology.rules"
    inputs = onto.meta["inputs"]
    assert sorted(inputs) == [".ontofactory/catalog/cedar_ridge.json", ".ontofactory/inferred/autoontology.json",
                              ".ontofactory/inferred/decisions.jsonl"]
    assert inputs[".ontofactory/inferred/autoontology.json"] == hashlib.sha256(
        (repo / inferred.SNAPSHOT).read_bytes()).hexdigest()


def test_decisions_take_effect_and_lapse_when_their_fact_changes(repo):
    before = build(repo)
    for args in (["certify", TERM, "--note", "the order header"], ["certify", PII],
                 ["reject", WEAK_JOIN, "--reason", "three approvers are too few to tell"]):
        assert main(["infer", *args, "--by", "Pat Lee", "--repo", str(repo)]) == 0
    lines = [json.loads(line) for line in (repo / inferred.DECISIONS).read_text(encoding="utf-8").splitlines()]
    assert [(d["key"], d["verdict"], d["by"], d["v"]) for d in lines] == [
        (TERM, "certified", "Pat Lee", 1), (PII, "certified", "Pat Lee", 1), (WEAK_JOIN, "rejected", "Pat Lee", 1)]
    assert lines[0]["note"] == "the order header" and lines[2]["reason"].startswith("three approvers")
    assert lines[0]["evidence_sha256"] == inferred.record_sha256(facts(repo)[TERM])
    onto = build(repo)
    assert onto.validate() == []
    [term] = onto.nodes_of("Term")
    assert (term["id"], term["status"], term["prov"]["approver"]) == ("Term:Sales Order", "certified", "Pat Lee")
    assert term["props"] == {"name": "Sales Order", "description": "A customer's order for goods.",
                             "synonyms": ["Purchase Order"]}
    assert onto.edges[("Term:Sales Order", "denotes", "Entity:ORD_HDR")]["status"] == "certified"
    assert onto.get("Entity:ORD_HDR")["props"]["synonyms"] == ["Sales Order"]
    assert "Entity:ORD_HDR" in [n for n, _ in concepts_for_text(onto, "Sales Order", limit=3)]
    assert "Entity:ORD_HDR" not in [n for n, _ in concepts_for_text(before, "Sales Order", limit=3)]
    props = onto.get("Field:CUST_MSTR.EMAIL_ADDR")["props"]
    assert (props["pii"], props["pii_from"]) == ("email_address", "autoontology.certified")
    assert ("Field:ORD_HDR.APPR_BY", "linksTo", "Entity:EMP") not in onto.edges
    [dropped] = onto.report["dropped"]
    assert (dropped["src"], dropped["rel"], dropped["dst"]) == ("Field:ORD_HDR.APPR_BY", "linksTo", "Entity:EMP")
    assert dropped["reason"].startswith("rejected by Pat Lee on ") and dropped["reason"].endswith("too few to tell")
    assert not [w for w in onto.report["warnings"] if "lapsed" in w]
    back = rdf.from_ntriples(rdf.to_ntriples(onto))  # a Term and its certified records survive the RDF round trip
    assert back.nodes["Term:Sales Order"] == onto.nodes["Term:Sales Order"]

    path = repo / inferred.SNAPSHOT  # a new harvest changes the term's description, as the gate's P6 edit does
    path.write_text(path.read_text(encoding="utf-8").replace("A customer's order for goods.", "An order."),
                    encoding="utf-8")
    after = build(repo)
    assert [w for w in after.report["warnings"] if "lapsed" in w] == [f"certification lapsed: {TERM}"]
    assert not after.nodes_of("Term") and "synonyms" not in after.get("Entity:ORD_HDR")["props"]
    assert after.get("Field:CUST_MSTR.EMAIL_ADDR")["props"]["pii_from"] == "autoontology.certified"
    assert [d["rel"] for d in after.report["dropped"]] == ["linksTo"]
    assert after.validate() == []


def test_a_decision_needs_a_known_key_a_person_a_reason_and_an_approver(repo, capsys):
    def run(*args):
        code = main(["infer", *args, "--repo", str(repo)])
        return code, capsys.readouterr().err

    assert run("certify", "term|Entity:ORD_HDR|Nope", "--by", "Pat")[0] == 2
    assert run("certify", TERM)[0] == 2
    assert run("reject", WEAK_JOIN, "--by", "Pat")[0] == 2
    assert run("certify", TERM, "--by", "Pat", "--reason", "x")[0] == 2
    config = repo / ".ontofactory" / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + '\n[approval]\ncard_approvers = ["Pat Lee"]\n',
                      encoding="utf-8")
    code, err = run("certify", TERM, "--by", "Sam")
    assert code == 2 and "not one of the [approval] card_approvers" in err
    assert not (repo / inferred.DECISIONS).read_text(encoding="utf-8").strip()
    assert run("certify", TERM, "--by", "Pat Lee")[0] == 0


def test_a_broken_decision_line_is_skipped_with_a_warning(repo):
    (repo / inferred.DECISIONS).write_text('{"v": 1, "key": "x"}\nnot json\n', encoding="utf-8")
    onto = build(repo)
    assert [w for w in onto.report["warnings"] if "decisions.jsonl" in w] == [
        ".ontofactory/inferred/decisions.jsonl line 1 is not a decision; skipped",
        ".ontofactory/inferred/decisions.jsonl line 2 is not a decision; skipped"]
