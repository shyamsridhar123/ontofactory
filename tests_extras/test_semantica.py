"""The semantica extra (SPEC section 4.3): SHACL through Semantica's run_shacl_validation and pySHACL, Turtle and
JSON-LD through rdflib, and the RDFS check of the OWL through owlrl. CI runs these with `uv sync --extra semantica`
and `uv run pytest -q tests_extras`. conftest.py refuses every socket connection."""

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import rdflib

from ontofactory.ast_index import build_code_graph
from ontofactory.cli import main
from ontofactory.ontology import CLASSES, RELATIONS, Ontology, build_ontology, rdf, rdf_extra

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
FAULTS = ("Field:Beta.code", "Field:Alpha.signed_off", "Field:Gamma.price", "Role:Auditor")
EXTRAS = ("rdflib", "semantica", "pyshacl", "owlrl")


def planted(faulty: bool) -> Ontology:
    """Three entities with fields and one role. faulty adds four faults, on FAULTS in order: a second hasField owner,
    a certified field with no approver, semtype "price", and (Role, hasField, Field) to a field with no other
    owner. Without them the graph is valid."""
    onto, prov = Ontology(), {"source": "test.planted", "ref": "tests_extras/test_semantica.py"}
    for key in ("Alpha", "Beta", "Gamma"):
        onto.add_node(f"Entity:{key}", label=key, prov=prov, props={"module": "Test", "child": False,
                                                                   "table": key.lower()})
    onto.add_node("Role:Auditor", prov=prov)
    onto.add_edge("Role:Auditor", "canRead", "Entity:Alpha", prov=prov)
    rows = (("Alpha", "title", "text"), ("Alpha", "signed_off", "boolean"), ("Beta", "code", "identifier"),
            ("Beta", "alpha", "reference"), ("Gamma", "price", "price" if faulty else "money"),
            ("Gamma", "note", "text"))
    for entity, name, semtype in rows:
        fid, signed = f"Field:{entity}.{name}", name == "signed_off"
        onto.add_node(fid, props={"entity": entity, "fieldname": name, "fieldtype": "Data", "semtype": semtype,
                                  "ratio": 0.5, "default": None, "options": ["a", 1],
                                  "description": 'a "quoted" \\ back\nslash\ttab \x01 _: café'},
                      status="certified" if signed else "confirmed",
                      prov=prov | ({"approver": "test-person"} if signed and not faulty else {}))
        onto.add_edge("Role:Auditor" if faulty and name == "note" else f"Entity:{entity}", "hasField", fid, prov=prov)
    onto.add_edge("Field:Beta.alpha", "linksTo", "Entity:Alpha", prov=prov)
    if faulty:
        onto.add_edge("Entity:Gamma", "hasField", "Field:Beta.code", prov=prov)
    return onto


def fixture_apps() -> dict[str, Ontology]:
    frappe, django = FIXTURES / "frappe_app", FIXTURES / "django_app"
    cedar = build_ontology({"adapters": ["sql"]}, root=FIXTURES / "cedar_ridge" / "repo",
                           catalogs=[".ontofactory/catalog/cedar_ridge.json"])
    prov = {"source": "autoontology", "ref": "term|Entity:ORD_HDR|Sales Order", "approver": "test-person"}
    cedar.add_node("Term:Sales Order", props={"name": "Sales Order"}, prov=prov, status="certified")
    cedar.add_edge("Term:Sales Order", "denotes", "Entity:ORD_HDR", prov=prov, status="certified")
    cedar.nodes["Entity:ORD_HDR"]["props"]["synonyms"] = ["Sales Order"]  # as a certified term leaves it
    return {
        "frappe": build_ontology({"doctype_sources": [frappe], "specs_dir": frappe / "specs"},
                                 code_graph=build_code_graph([frappe], "pyast")),
        "django": build_ontology({"adapters": ["django"]}, root=django, code_paths=["."],
                                 role_maps=["shop.roles:role_tables"],
                                 transition_decorators=["shop.states.shop_transition"],
                                 code_graph=build_code_graph([django], "pyast")),
        "sql": cedar,
    }


def shacl(onto: Ontology):
    return rdf_extra.shacl(rdf.to_ntriples(onto), rdf.shapes(onto))


def nodes(results) -> set[str]:
    return {unquote(focus[len(rdf.NODE):]) if focus.startswith(rdf.NODE) else focus for focus, _, _ in results}


def named(problems: list[str]) -> set[str]:
    """The nodes validate() names; an edge problem counts as its source node."""
    return {p[5:].split(" -", 1)[0] if p.startswith("edge ") else p.split("'")[1] for p in problems}


def cli(capsys, *argv):
    code = main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_shacl_names_each_planted_fault_as_validate_does():
    assert shacl(planted(False)) == (True, [])
    faulty = planted(True)
    conforms, results = shacl(faulty)
    assert not conforms and nodes(results) == set(FAULTS)
    assert named(faulty.validate()) == set(FAULTS)
    assert all(path == "" or path.startswith("urn:") for _, path, _ in results)  # no blank node id leaks out
    assert ("urn:ontofactory:prop#semtype", "semtype is not one of SEMTYPES") in {(p, m) for _, p, m in results}


def test_shacl_conforms_on_the_fixture_apps():
    for name, onto in fixture_apps().items():
        assert onto.validate() == [], name
        assert shacl(onto) == (True, []), name


def test_shacl_rejects_what_validate_rejects_beyond_the_planted_faults():
    """One fault per graph on the clean planted graph: a class outside CLASSES, an id with no key, an edge from a node
    that does not exist, a required prop that is None, and a certified record whose approver is None or another
    false value. validate() and SHACL each name one node; for the edge, SHACL names its statement node."""
    prov = {"source": "test.planted", "ref": "tests_extras/test_semantica.py"}
    ghost = "urn:ontofactory:edge:" + hashlib.sha1(b"Symbol:ghost|implements|Entity:Alpha").hexdigest()
    faults = [(lambda o: o.add_node("Widget:w1", prov=prov), {"Widget:w1"}, {"Widget:w1"}),
              (lambda o: o.add_node("Role:", prov=prov), {"Role:"}, {"Role:"}),
              (lambda o: o.add_edge("Symbol:ghost", "implements", "Entity:Alpha", prov=prov), {"Symbol:ghost"},
               {ghost}),
              (lambda o: o.add_node("Field:Gamma.note", props={"fieldtype": None}), {"Field:Gamma.note"},
               {"Field:Gamma.note"})]
    faults += [(lambda o, a=approver: o.add_node("Role:Auditor", status="certified", prov=prov | {"approver": a}),
                {"Role:Auditor"}, {"Role:Auditor"}) for approver in (None, "", 0, 0.0, False, [], {})]
    for n, (plant, validated, focus) in enumerate(faults):
        onto = planted(False)
        plant(onto)
        conforms, results = shacl(onto)
        assert (named(onto.validate()), conforms, nodes(results)) == (validated, False, focus), n


def test_the_shacl_command_exits_1_on_a_violation(tmp_path, capsys):
    planted(False).save(tmp_path / "clean.json")
    planted(True).save(tmp_path / "faulty.json")
    code, out, _ = cli(capsys, "ontology", "shacl", "--repo", tmp_path, "--in", tmp_path / "clean.json")
    assert code == 0 and out.startswith("conforms:")
    code, out, _ = cli(capsys, "ontology", "shacl", "--repo", tmp_path, "--in", tmp_path / "faulty.json")
    assert code == 1 and all(fault in out for fault in FAULTS)


def test_turtle_and_json_ld_parse_back_to_the_ntriples(tmp_path, capsys):
    onto = planted(True)
    onto.add_node("Role:Pat", status="certified", prov={"source": "test", "ref": "x", "approver": "Pat (simulated)"})
    nt = rdf.to_ntriples(onto)
    base = set(rdflib.Graph().parse(data=nt, format="nt"))
    for fmt, parser in (("ttl", "turtle"), ("jsonld", "json-ld")):
        assert set(rdflib.Graph().parse(data=rdf_extra.serialize(nt, fmt), format=parser)) == base, fmt
    onto.save(tmp_path / "onto.json")
    code, _, _ = cli(capsys, "ontology", "export", "--repo", tmp_path, "--format", "ttl", "--in",
                     tmp_path / "onto.json", "--out", tmp_path / "onto.ttl")
    assert code == 0 and set(rdflib.Graph().parse(tmp_path / "onto.ttl", format="turtle")) == base


def test_the_owl_closure_types_nothing_wrongly_on_a_valid_graph():
    owl = rdf.owl()
    schema = rdflib.Graph().parse(data=owl, format="turtle")
    kinds = {kind: {s for s in schema.subjects(rdflib.RDF.type, rdflib.OWL[kind]) if isinstance(s, rdflib.URIRef)}
             for kind in ("Class", "ObjectProperty")}
    assert (len(kinds["Class"]), len(kinds["ObjectProperty"])) == (len(CLASSES), len(RELATIONS))
    assert rdf_extra.owl_wrong_types(rdf.to_ntriples(planted(False)), owl) == 0
    assert rdf_extra.owl_wrong_types(rdf.to_ntriples(fixture_apps()["django"]), owl) == 0
    assert rdf_extra.owl_wrong_types(rdf.to_ntriples(fixture_apps()["sql"]), owl) == 0  # a Term denotes an Entity
    # hasField's one domain is Entity, so (Role, hasField, Field) types the role an Entity
    assert rdf_extra.owl_wrong_types(rdf.to_ntriples(planted(True)), owl) == 1


def test_the_core_loads_no_extra():
    code = ("import json, sys\nimport ontofactory.cli, ontofactory.ontology, ontofactory.lifecycle.check, "
            "ontofactory.lifecycle.runner\nprint(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] in "
            "('rdflib', 'semantica', 'pyshacl', 'owlrl', 'yaml'))))")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(proc.stdout) == []
    assert [m for m in EXTRAS if importlib.util.find_spec(m) is None] == []  # else no module loaded proves nothing
