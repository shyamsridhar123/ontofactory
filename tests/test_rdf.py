"""The ontology as RDF in the core (SPEC section 4.2): canonical N-Triples out and back in, the schema as OWL, the
SHACL shapes, and the export command. All of it is stdlib; tests_extras/ validates the output with the semantica
extra."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.cli import main
from ontofactory.ontology import CLASSES, RELATIONS, SEMTYPES, STATUSES, Ontology, rdf

SRC = Path(__file__).resolve().parents[1] / "src"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
XSD = "http://www.w3.org/2001/XMLSchema#"
ORDER = "<urn:ontofactory:node:Entity%3ASales%20Order>"
TOTAL = "<urn:ontofactory:node:Field%3ASales%20Order.grand_total>"
# A W3C N-Triples statement with no blank node
_IRI = r'<(?:[^\x00-\x20<>"{}|^`\\]|\\u[0-9A-Fa-f]{4}|\\U[0-9A-Fa-f]{8})*>'
_LITERAL = (r'"(?:[^"\\\n\r]|\\[tbnrf"\'\\]|\\u[0-9A-Fa-f]{4}|\\U[0-9A-Fa-f]{8})*"'
            rf'(?:\^\^{_IRI}|@[A-Za-z]+(?:-[A-Za-z0-9]+)*)?')
NT_LINE = re.compile(rf"{_IRI} {_IRI} (?:{_IRI}|{_LITERAL}) \.")
# str.splitlines() also breaks a line at U+0085, U+2028 and U+2029, so the export escapes them too
TRICKY = 'a "quoted" \\ back\nslash\ttab \x01 _: café\u2028line\x85next\u2029end'
APPROVER = "Pat Lee (simulated)"


def sample(reverse: bool = False) -> Ontology:
    """Each kind of value and record the export carries: str, bool, int, float, None and list props, a label, an
    extra prov key, a certified node and edge with an approver, and a proposed edge. reverse adds them backwards."""
    prov = {"source": "test.sample", "ref": "tests/test_rdf.py"}
    nodes = [
        ("Entity:Sales Order", "Sales Order", {"module": "Selling", "child": False, "lockable": True}, prov,
         "confirmed", 1.0),
        ("Field:Sales Order.grand_total", "Grand Total",
         {"entity": "Sales Order", "fieldname": "grand_total", "fieldtype": "Currency", "semtype": "money",
          "access_level": 0, "default": None, "options": ["a", 1], "ratio": 0.25, "description": TRICKY},
         prov | {"line": 7}, "confirmed", 1.0),
        ("Role:Sales Manager", None, {}, prov | {"approver": APPROVER}, "certified", 1.0),
        ("Symbol:shop.orders.total", None, {"kind": "function"}, {"source": "ast", "ref": "shop/orders.py:3"},
         "proposed", 0.5),
    ]
    edges = [
        ("Entity:Sales Order", "hasField", "Field:Sales Order.grand_total", prov, "confirmed", 1.0),
        ("Role:Sales Manager", "canWrite", "Entity:Sales Order", prov | {"approver": APPROVER}, "certified", 1.0),
        ("Symbol:shop.orders.total", "writesField", "Field:Sales Order.grand_total",
         {"source": "code_graph.pyast", "ref": "writes"}, "proposed", 0.5),
    ]
    onto = Ontology()
    for nid, label, props, p, status, confidence in (reversed(nodes) if reverse else nodes):
        onto.add_node(nid, label=label, props=props, prov=p, status=status, confidence=confidence)
    for src, rel, dst, p, status, confidence in (reversed(edges) if reverse else edges):
        onto.add_edge(src, rel, dst, prov=p, status=status, confidence=confidence)
    return onto


def statement(src: str, rel: str, dst: str) -> str:
    return f"<urn:ontofactory:edge:{hashlib.sha1(f'{src}|{rel}|{dst}'.encode()).hexdigest()}>"


def cli(capsys, *argv):
    code = main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


# ---------------------------------------------------------------- N-Triples
def test_from_ntriples_gives_back_every_node_and_edge_with_its_types():
    onto = sample()
    back = rdf.from_ntriples(rdf.to_ntriples(onto))
    assert back.nodes == onto.nodes and back.edges == onto.edges
    props = back.nodes["Field:Sales Order.grand_total"]["props"]
    assert [type(props[k]) for k in ("access_level", "default", "options", "ratio", "description")] == \
        [int, type(None), list, float, str]
    assert props["description"] == TRICKY
    assert type(back.nodes["Entity:Sales Order"]["props"]["child"]) is bool
    assert back.nodes["Field:Sales Order.grand_total"]["prov"]["line"] == 7
    base = "https://example.test/node/"
    assert rdf.from_ntriples(rdf.to_ntriples(onto, base=base), base=base).nodes == onto.nodes


def test_ntriples_are_sorted_lines_with_no_blank_node_whatever_the_insertion_order():
    text = rdf.to_ntriples(sample())
    assert text == rdf.to_ntriples(sample(reverse=True))
    lines = text.splitlines()
    assert text.endswith(" .\n") and lines == sorted(set(lines))
    assert "_:" not in text
    assert [line for line in lines if not NT_LINE.fullmatch(line)] == []


def test_each_node_has_its_class_label_props_and_record_fields():
    lines = set(rdf.to_ntriples(sample()).splitlines())
    assert {
        f"{ORDER} <{RDF}type> <urn:ontofactory:schema#Entity> .",
        f'{ORDER} <http://www.w3.org/2000/01/rdf-schema#label> "Sales Order" .',
        f'{ORDER} <urn:ontofactory:prop#module> "Selling" .',
        f'{ORDER} <urn:ontofactory:prop#child> "false"^^<{XSD}boolean> .',
        f'{ORDER} <urn:ontofactory:schema#status> "confirmed" .',
        f'{ORDER} <urn:ontofactory:schema#confidence> "1.0"^^<{XSD}double> .',
        f'{ORDER} <urn:ontofactory:schema#prov_source> "test.sample" .',
        f'{ORDER} <urn:ontofactory:schema#prov_ref> "tests/test_rdf.py" .',
        f"{ORDER} <http://www.w3.org/ns/prov#wasDerivedFrom> <urn:ontofactory:ref:test.sample%7Ctests%2Ftest_rdf.py> .",
        f'{TOTAL} <urn:ontofactory:prop#access_level> "0"^^<{XSD}integer> .',
        f'{TOTAL} <urn:ontofactory:prop#ratio> "0.25"^^<{XSD}double> .',
        f'{TOTAL} <urn:ontofactory:prop#default> "null"^^<urn:ontofactory:schema#json> .',
        f'{TOTAL} <urn:ontofactory:prop#options> "[\\"a\\", 1]"^^<urn:ontofactory:schema#json> .',
        f'{TOTAL} <urn:ontofactory:prop#description> '
        f'"a \\"quoted\\" \\\\ back\\nslash\\ttab \\u0001 _\\u003A café\\u2028line\\u0085next\\u2029end" .',
        f'{TOTAL} <urn:ontofactory:schema#prov_line> "7"^^<{XSD}integer> .',
    } <= lines
    role = "<urn:ontofactory:node:Role%3ASales%20Manager>"
    assert f"{role} <http://www.w3.org/ns/prov#wasAttributedTo> <urn:ontofactory:agent:Pat%20Lee%20%28simulated%29> ." \
        in lines
    assert not any("wasAttributedTo" in line for line in lines if line.startswith(ORDER))  # only certified records


def test_each_edge_is_a_plain_triple_and_a_statement_with_its_record():
    lines = set(rdf.to_ntriples(sample()).splitlines())
    st = statement("Entity:Sales Order", "hasField", "Field:Sales Order.grand_total")
    assert {
        f"{ORDER} <urn:ontofactory:schema#hasField> {TOTAL} .",
        f"{st} <{RDF}type> <{RDF}Statement> .",
        f"{st} <{RDF}subject> {ORDER} .",
        f"{st} <{RDF}predicate> <urn:ontofactory:schema#hasField> .",
        f"{st} <{RDF}object> {TOTAL} .",
        f'{st} <urn:ontofactory:schema#status> "confirmed" .',
        f'{st} <urn:ontofactory:schema#confidence> "1.0"^^<{XSD}double> .',
        f"{st} <http://www.w3.org/ns/prov#wasDerivedFrom> <urn:ontofactory:ref:test.sample%7Ctests%2Ftest_rdf.py> .",
    } <= lines
    certified = statement("Role:Sales Manager", "canWrite", "Entity:Sales Order")
    assert f'{certified} <urn:ontofactory:schema#prov_approver> "{APPROVER}" .' in lines
    typed = [line for line in lines if line.split(" ", 2)[1] == f"<{RDF}type>"]
    assert len(typed) == 4 + 3  # a class per node, rdf:Statement per edge


def test_two_hash_seeds_export_the_same_bytes(tmp_path):
    path = tmp_path / "onto.json"
    sample().save(path)
    outs = []
    for seed in ("0", "12345"):
        out = tmp_path / f"{seed}.nt"
        env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONHASHSEED": seed}
        subprocess.run([sys.executable, "-c", "import sys; from ontofactory.cli import main; sys.exit(main())",
                        "ontology", "export", "--in", str(path), "--out", str(out)], check=True, env=env,
                       cwd=tmp_path)
        outs.append(out.read_bytes())
    assert outs[0] == outs[1] == rdf.to_ntriples(sample()).encode("utf-8")


def test_from_ntriples_refuses_a_line_the_export_does_not_write():
    with pytest.raises(ValueError, match="line 2"):
        rdf.from_ntriples(rdf.to_ntriples(sample()).splitlines()[0] + "\n_:b0 <urn:x> <urn:y> .\n")


# ---------------------------------------------------------------- OWL and SHACL
def test_owl_has_a_class_per_class_and_a_property_per_relation_with_unions():
    text = rdf.owl()
    assert [c for c in CLASSES if f"\ns:{c} a owl:Class .\n" not in text] == []
    assert [r for r in RELATIONS if f"\ns:{r} a owl:ObjectProperty ;\n" not in text] == []
    assert "s:hasField a owl:ObjectProperty ;\n    rdfs:domain s:Entity ;\n    rdfs:range s:Field .\n" in text
    assert ("s:verifies a owl:ObjectProperty ;\n    rdfs:domain s:Test ;\n"
            "    rdfs:range [ a owl:Class ; owl:unionOf ( s:Contract s:Trusted ) ] .\n") in text
    assert "rdfs:domain [ a owl:Class ; owl:unionOf ( s:PullRequest s:Symbol ) ]" in text  # implements


def test_shapes_close_each_class_and_check_what_validate_checks():
    text = rdf.shapes(sample())
    for cls in CLASSES:
        assert f"shape:{cls} a sh:NodeShape ;\n    sh:targetClass s:{cls} ;\n    sh:closed true ;\n" in text
    ignored = re.search(r"sh:ignoredProperties \(([^)]*)\)", text)[1].split()
    assert {"rdf:type", "rdfs:label", "s:status", "s:confidence", "<urn:ontofactory:schema#prov_source>",
            "<urn:ontofactory:schema#prov_approver>", "<urn:ontofactory:schema#prov_line>", "prov:wasDerivedFrom",
            "prov:wasAttributedTo", "<urn:ontofactory:prop#ratio>", "<urn:ontofactory:prop#kind>"} <= set(ignored)
    assert "sh:property [ sh:path s:hasField ; sh:class s:Field ]" in text
    assert "sh:property [ sh:path s:verifies ; sh:or ( [ sh:class s:Contract ] [ sh:class s:Trusted ] ) ]" in text
    assert ('sh:property [ sh:path <urn:ontofactory:prop#fieldtype> ; sh:minCount 1 ; sh:minLength 1 ; '
            'sh:not [ sh:in ( "null"^^s:json ) ] ; sh:message "a required prop is missing" ]') in text  # None too
    assert "sh:property [ sh:path <urn:ontofactory:prop#semtype> ; sh:in ( " + " ".join(f'"{s}"' for s in SEMTYPES) \
        + ' ) ; sh:message "semtype is not one of SEMTYPES" ]' in text
    assert "sh:property [ sh:path [ sh:inversePath s:hasField ] ; sh:minCount 1 ; sh:maxCount 1 ]" in text
    assert "sh:in ( " + " ".join(f'"{s}"' for s in STATUSES) + ' ) ; sh:message "a record needs one status of ' \
        'STATUSES" ]' in text  # messages of their own, as pySHACL lists sh:in values in hash order
    assert "sh:minInclusive 0.0e0 ; sh:maxInclusive 1.0e0" in text
    assert "shape:Statement a sh:NodeShape ;\n    sh:targetClass rdf:Statement ;" in text
    assert "shape:Certified a sh:NodeShape ;\n    sh:targetSubjectsOf s:status ;" in text
    # what validate() also rejects: a class outside CLASSES, an id with no key, an edge to or from no node, and a
    # certified record whose approver is None or another false value
    classes = " ".join(f"s:{cls}" for cls in CLASSES)
    assert ("shape:Typed a sh:NodeShape ;\n    sh:targetSubjectsOf s:status ;\n    sh:property [ sh:path rdf:type ; "
            f'sh:minCount 1 ; sh:maxCount 1 ; sh:in ( {classes} rdf:Statement ) ; sh:message "a record needs one '
            'class of CLASSES" ] .\n') in text
    assert ("shape:Id a sh:NodeShape ;\n    sh:targetSubjectsOf s:status ;\n    sh:message \"a node id needs the form "
            "Class:key\" ;\n    sh:or ( [ sh:class rdf:Statement ] [ sh:pattern \"%3A.\" ] ) .\n") in text
    for part in ("subject", "object"):
        assert f'sh:property [ sh:path ( rdf:{part} rdf:type ) ; sh:minCount 1 ; sh:message "an edge needs both ' \
               'its nodes" ]' in text
    assert ('sh:not [ sh:in ( "null"^^s:json "[]"^^s:json "{}"^^s:json "0"^^xsd:integer "0.0"^^xsd:double '
            '"-0.0"^^xsd:double "false"^^xsd:boolean ) ]') in text


def test_export_to_standard_output_writes_the_bytes_out_writes(tmp_path):
    """A pipe or console with another code page, here cp1252 as on Windows, gets the UTF-8 bytes with LF line ends
    that --out writes, so what --check read back is what was printed."""
    onto = sample()
    onto.add_node("Entity:Café", label="Café → Ünïcode", props={"module": "Test"}, prov={"source": "test"})
    path = tmp_path / "onto.json"
    onto.save(path)
    env = {key: value for key, value in os.environ.items() if key != "PYTHONUTF8"}
    env |= {"PYTHONPATH": str(SRC), "PYTHONIOENCODING": "cp1252"}
    proc = subprocess.run([sys.executable, "-c", "import sys; from ontofactory.cli import main; sys.exit(main())",
                           "ontology", "export", "--in", str(path), "--check"], capture_output=True, env=env,
                          cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == rdf.to_ntriples(onto).encode("utf-8")


# ---------------------------------------------------------------- the export command
def test_export_writes_ntriples_and_check_reads_them_back(tmp_path, capsys):
    path, out = tmp_path / "onto.json", tmp_path / "out" / "onto.nt"
    sample().save(path)
    code, _, err = cli(capsys, "ontology", "export", "--repo", tmp_path, "--in", path, "--out", out, "--check")
    assert code == 0 and "the same 4 nodes and 3 edges" in err
    assert out.read_text(encoding="utf-8") == rdf.to_ntriples(sample())
    code, printed, _ = cli(capsys, "ontology", "export", "--repo", tmp_path, "--in", path)
    assert code == 0 and printed == rdf.to_ntriples(sample())


def test_check_fails_when_the_ntriples_do_not_read_back(tmp_path, capsys, monkeypatch):
    path = tmp_path / "onto.json"
    sample().save(path)
    lossy = rdf.from_ntriples  # drops the triples whose subject is the role node
    monkeypatch.setattr(rdf, "from_ntriples", lambda text: lossy("".join(
        line + "\n" for line in text.splitlines() if not line.startswith("<urn:ontofactory:node:Role%3A"))))
    code, _, err = cli(capsys, "ontology", "export", "--repo", tmp_path, "--in", path, "--out", tmp_path / "x.nt",
                       "--check")
    assert code == 1 and "Role:Sales Manager" in err


def test_export_writes_owl_without_an_ontology_and_shapes_for_one(tmp_path, capsys):
    code, out, _ = cli(capsys, "ontology", "export", "--repo", tmp_path, "--format", "owl")
    assert code == 0 and out == rdf.owl()
    path = tmp_path / "onto.json"
    sample().save(path)
    code, out, _ = cli(capsys, "ontology", "export", "--repo", tmp_path, "--format", "shacl", "--in", path)
    assert code == 0 and out == rdf.shapes(sample())


def test_turtle_json_ld_and_shacl_name_the_extra_when_it_is_missing(tmp_path, capsys, monkeypatch):
    path = tmp_path / "onto.json"
    sample().save(path)
    for name in ("rdflib", "semantica", "pyshacl", "owlrl"):
        monkeypatch.setitem(sys.modules, name, None)  # import fails, as with no extra installed
    for argv in (("export", "--format", "ttl"), ("export", "--format", "jsonld"), ("shacl",)):
        code, _, err = cli(capsys, "ontology", *argv, "--repo", tmp_path, "--in", path)
        assert code == 2 and "uv sync --extra semantica" in err, argv
