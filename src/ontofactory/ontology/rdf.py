"""The ontology as RDF, with the standard library only (SPEC section 4.2, docs/DESIGN.md).

to_ntriples writes canonical N-Triples: one statement per line, lines sorted and no blank nodes, so a graph gives
the same bytes every time. from_ntriples reads that output back. owl() writes the schema as OWL and shapes(onto) the
SHACL Core shapes for a graph, both as Turtle. rdf_extra.py serializes and validates them with the semantica extra.

A node's IRI is NODE plus its percent-encoded id. Classes, relations and the record fields (status, confidence and
prov_<key>) are in SCHEMA. Node props are in PROP, so a prop named status or guards never meets the record field or
the relation. Each edge is its plain triple plus a statement node, EDGE plus the sha1 of "src|rel|dst", that carries
the edge's record. Strings are plain literals. bool, int and float are xsd:boolean, xsd:integer and xsd:double. Any
other value, such as None or a list, is JSON text with the datatype SCHEMA json.
"""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import quote, unquote

from .schema import ALLOWED, CLASSES, RELATIONS, REQUIRED_PROPS, SCHEMA_VERSION, SEMTYPES, STATUSES
from .store import Ontology

NODE = "urn:ontofactory:node:"
SCHEMA = "urn:ontofactory:schema#"
PROP = "urn:ontofactory:prop#"
EDGE = "urn:ontofactory:edge:"
REF = "urn:ontofactory:ref:"
AGENT = "urn:ontofactory:agent:"
SHAPE = "urn:ontofactory:shape#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
XSD = "http://www.w3.org/2001/XMLSchema#"
PROV = "http://www.w3.org/ns/prov#"
JSON_TYPE = SCHEMA + "json"
PREFIXES = {"rdf": RDF, "rdfs": RDFS, "xsd": XSD, "prov": PROV, "owl": "http://www.w3.org/2002/07/owl#",
            "sh": "http://www.w3.org/ns/shacl#", "s": SCHEMA, "shape": SHAPE}
# What _literal writes for None and the other false values but "": validate() counts such an approver as none
FALSE_VALUES = ('"null"^^s:json "[]"^^s:json "{}"^^s:json "0"^^xsd:integer "0.0"^^xsd:double "-0.0"^^xsd:double '
                '"false"^^xsd:boolean')

# String escapes: ECHAR for these seven, \uXXXX for the other control characters and for U+0085, U+2028 and U+2029,
# where str.splitlines() also breaks a line: each statement stays on one line for any line splitter
_ESCAPE = {i: f"\\u{i:04X}" for i in (*range(0x20), 0x7F, 0x85, 0x2028, 0x2029)} | {ord(c): e for c, e in (
    ("\\", "\\\\"), ('"', '\\"'), ("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t"), ("\b", "\\b"), ("\f", "\\f"))}
_ECHAR = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f", '"': '"', "'": "'", "\\": "\\"}
_UNESCAPE = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|(.))")
# A line to_ntriples writes: <s> <p> <o> . or <s> <p> "literal" . with an optional ^^<datatype>
_LINE = re.compile(r'<([^>]*)> <([^>]*)> (?:<([^>]*)>|"([^"\\]*(?:\\.[^"\\]*)*)"(?:\^\^<([^>]*)>)?) \.')


def to_ntriples(onto: Ontology, base: str = NODE) -> str:
    """Each node's class, label, props and record; each edge's plain triple and its statement node with the record.
    A record is status, confidence, each prov key, prov:wasDerivedFrom REF plus the percent-encoded "source|ref",
    and for a certified record with an approver prov:wasAttributedTo AGENT plus the approver."""
    lines: set[str] = set()
    for node in onto.nodes.values():
        s = _iri(base, node["id"])
        lines.add(f"{s} <{RDF}type> {_iri(SCHEMA, node['cls'])} .")
        lines.add(f"{s} <{RDFS}label> {_literal(node['label'])} .")
        lines.update(f"{s} {_iri(PROP, key)} {_literal(value)} ." for key, value in node["props"].items())
        lines.update(_record(s, node))
    for edge in onto.edges.values():
        s, p, o = _iri(base, edge["src"]), _iri(SCHEMA, edge["rel"]), _iri(base, edge["dst"])
        key = f"{edge['src']}|{edge['rel']}|{edge['dst']}"
        st = f"<{EDGE}{hashlib.sha1(key.encode('utf-8')).hexdigest()}>"
        lines.update((f"{s} {p} {o} .", f"{st} <{RDF}type> <{RDF}Statement> .", f"{st} <{RDF}subject> {s} .",
                      f"{st} <{RDF}predicate> {p} .", f"{st} <{RDF}object> {o} ."))
        lines.update(_record(st, edge))
    return "".join(f"{line}\n" for line in sorted(lines))


def from_ntriples(text: str, base: str = NODE) -> Ontology:
    """The graph that to_ntriples wrote, read back with the same nodes and edges. report and meta are not part of
    the RDF. A line that to_ntriples does not write raises ValueError."""
    records: dict[str, dict] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        m = _LINE.fullmatch(line)
        if m is None:
            raise ValueError(f"N-Triples line {number} is not one that to_ntriples writes: {line[:160]}")
        subject, predicate, iri, lexical, datatype = m.groups()
        value = iri if iri is not None else _value(_unescape(lexical), datatype)
        rec = records.setdefault(subject, {"props": {}, "prov": {}})
        if predicate.startswith(PROP):
            rec["props"][unquote(predicate[len(PROP):])] = value
        elif predicate.startswith(SCHEMA + "prov_"):
            rec["prov"][unquote(predicate[len(SCHEMA) + 5:])] = value
        elif predicate in (f"{SCHEMA}status", f"{SCHEMA}confidence", f"{RDFS}label"):
            rec[predicate.rpartition("#")[2]] = value
        elif predicate == f"{RDF}type" and value.startswith(SCHEMA):
            rec["cls"] = unquote(value[len(SCHEMA):])
        elif predicate in (f"{RDF}subject", f"{RDF}object"):
            rec[predicate[len(RDF):]] = unquote(value.removeprefix(base))
        elif predicate == f"{RDF}predicate":
            rec["predicate"] = unquote(value.removeprefix(SCHEMA))
        # what is left (plain edge triples, PROV-O links, rdf:Statement) repeats what the records hold
    onto = Ontology()
    for subject, rec in sorted(records.items()):
        if "cls" in rec:
            onto.add_node(unquote(subject.removeprefix(base)), rec["cls"], rec.get("label"), rec["props"], rec["prov"],
                          rec.get("status", "confirmed"), rec.get("confidence", 1.0))
        elif "predicate" in rec:
            onto.add_edge(rec["subject"], rec["predicate"], rec["object"], rec["prov"], rec.get("status", "confirmed"),
                          rec.get("confidence", 1.0))
    return onto


def owl() -> str:
    """The schema as OWL in Turtle: an owl:Class per class and an owl:ObjectProperty per relation. A relation with
    one domain or range gets that class, and one with several gets an owl:unionOf of them."""
    out = [_prefixes("owl", "rdfs", "s"), f'<{SCHEMA[:-1]}> a owl:Ontology ;\n    owl:versionInfo "{SCHEMA_VERSION}" .',
           "", *(f"s:{cls} a owl:Class ." for cls in CLASSES)]
    for rel in RELATIONS:
        domains = sorted({src for src, r, _ in ALLOWED if r == rel})
        ranges = sorted({dst for _, r, dst in ALLOWED if r == rel})
        out.append(f"\ns:{rel} a owl:ObjectProperty ;\n    rdfs:domain {_union(domains)} ;\n"
                   f"    rdfs:range {_union(ranges)} .")
    return "\n".join(out) + "\n"


def shapes(onto: Ontology) -> str:
    """SHACL Core shapes as Turtle, for the data of onto. They check what validate() checks:

    - per class, a closed shape with one property shape per allowed relation, sh:or over several ranges;
    - the closed shapes ignore rdf:type, rdfs:label, the record fields, PROV-O and every prop key in onto;
    - required props, present and neither "" nor None; status in STATUSES, confidence from 0 to 1, semtype in SEMTYPES;
    - exactly one hasField owner per Field, of any class, as validate() counts them;
    - one class of CLASSES per record, and a node id of the form Class:key;
    - one shape for edge statement nodes, whose subject and object must be nodes of the graph;
    - a certified record needs prov_approver, and a false value (None, 0, False, an empty string, list or dict)
      is none."""
    props = sorted({key for node in onto.nodes.values() for key in node["props"]})
    provs = sorted({"source", "ref", "approver"}
                   | {key for rec in (*onto.nodes.values(), *onto.edges.values()) for key in rec["prov"]})
    record = ["s:status", "s:confidence", *(_iri(SCHEMA, f"prov_{key}") for key in provs), "prov:wasDerivedFrom",
              "prov:wasAttributedTo"]
    values = " ".join(f'"{status}"' for status in STATUSES)
    # sh:in shapes carry a message of their own: pySHACL's lists the allowed values in hash order
    checks = [f'[ sh:path s:status ; sh:minCount 1 ; sh:maxCount 1 ; sh:in ( {values} ) ; '
              'sh:message "a record needs one status of STATUSES" ]',
              "[ sh:path s:confidence ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:double ; "
              "sh:minInclusive 0.0e0 ; sh:maxInclusive 1.0e0 ]"]
    out = [_prefixes("rdf", "rdfs", "xsd", "prov", "sh", "s", "shape")]
    for cls in CLASSES:
        ranges: dict[str, list[str]] = {}
        for src, rel, dst in sorted(ALLOWED):
            if src == cls:
                ranges.setdefault(rel, []).append(dst)
        own = []
        for rel, dsts in ranges.items():
            either = " ".join(f"[ sh:class s:{dst} ]" for dst in dsts)
            own.append(f"[ sh:path s:{rel} ; sh:class s:{dsts[0]} ]" if len(dsts) == 1 else
                       f"[ sh:path s:{rel} ; sh:or ( {either} ) ]")
        own += [f'[ sh:path {_iri(PROP, key)} ; sh:minCount 1 ; sh:minLength 1 ; sh:not [ sh:in ( "null"^^s:json ) ] ; '
                'sh:message "a required prop is missing" ]' for key in REQUIRED_PROPS[cls]]
        if cls == "Field":
            semtypes = " ".join(f'"{semtype}"' for semtype in SEMTYPES)
            own += [f'[ sh:path {_iri(PROP, "semtype")} ; sh:in ( {semtypes} ) ; '
                    'sh:message "semtype is not one of SEMTYPES" ]',
                    "[ sh:path [ sh:inversePath s:hasField ] ; sh:minCount 1 ; sh:maxCount 1 ]"]
        out.append(_shape(cls, f"sh:targetClass s:{cls}", ["rdf:type", "rdfs:label", *record,
                                                             *(_iri(PROP, key) for key in props)], own + checks))
    parts = [f"[ sh:path rdf:{part} ; sh:minCount 1 ; sh:maxCount 1 ; sh:nodeKind sh:IRI ]"
             for part in ("subject", "predicate", "object")]
    parts += [f'[ sh:path ( rdf:{part} rdf:type ) ; sh:minCount 1 ; sh:message "an edge needs both its nodes" ]'
              for part in ("subject", "object")]  # a node of the graph has its class
    out.append(_shape("Statement", "sh:targetClass rdf:Statement", ["rdf:type", *record], parts + checks))
    classes = " ".join(f"s:{cls}" for cls in CLASSES)
    out.append("shape:Typed a sh:NodeShape ;\n    sh:targetSubjectsOf s:status ;\n    sh:property [ sh:path rdf:type ; "
               f'sh:minCount 1 ; sh:maxCount 1 ; sh:in ( {classes} rdf:Statement ) ; sh:message "a record needs one '
               'class of CLASSES" ] .\n')
    # a node IRI percent-encodes the id, so the ":" after the class is "%3A", and a key follows it
    out.append('shape:Id a sh:NodeShape ;\n    sh:targetSubjectsOf s:status ;\n'
               '    sh:message "a node id needs the form Class:key" ;\n'
               '    sh:or ( [ sh:class rdf:Statement ] [ sh:pattern "%3A." ] ) .\n')
    out.append('shape:Certified a sh:NodeShape ;\n    sh:targetSubjectsOf s:status ;\n'
               '    sh:message "a certified record needs prov_approver" ;\n'
               '    sh:or ( [ sh:not [ sh:path s:status ; sh:hasValue "certified" ] ] '
               f'[ sh:path {_iri(SCHEMA, "prov_approver")} ; sh:minCount 1 ; sh:minLength 1 ; '
               f'sh:not [ sh:in ( {FALSE_VALUES} ) ] ] ) .\n')
    return "\n".join(out)


def _record(subject: str, rec: dict) -> list[str]:
    prov = rec["prov"]
    out = [f"{subject} <{SCHEMA}status> {_literal(rec['status'])} .",
           f"{subject} <{SCHEMA}confidence> {_literal(rec['confidence'])} ."]
    out += [f"{subject} {_iri(SCHEMA, f'prov_{key}')} {_literal(value)} ." for key, value in prov.items()]
    source = f"{prov.get('source', '')}|{prov.get('ref', '')}"
    out.append(f"{subject} <{PROV}wasDerivedFrom> {_iri(REF, source)} .")
    if rec["status"] == "certified" and prov.get("approver"):
        out.append(f"{subject} <{PROV}wasAttributedTo> {_iri(AGENT, str(prov['approver']))} .")
    return out


def _iri(namespace: str, name: str) -> str:
    return f"<{namespace}{quote(name, safe='')}>"


def _literal(value) -> str:
    if isinstance(value, str):
        return f'"{_escape(value)}"'
    if isinstance(value, bool):
        return f'"{str(value).lower()}"^^<{XSD}boolean>'
    if isinstance(value, int):
        return f'"{value}"^^<{XSD}integer>'
    if isinstance(value, float):
        return f'"{value!r}"^^<{XSD}double>'
    return f'"{_escape(json.dumps(value, sort_keys=True, ensure_ascii=False))}"^^<{JSON_TYPE}>'


def _escape(text: str) -> str:
    # "_:" opens a blank node label, so a string that holds it gets \u003A: no export has "_:" in it anywhere
    return text.translate(_ESCAPE).replace("_:", "_\\u003A")


def _unescape(text: str) -> str:
    if "\\" not in text:
        return text
    return _UNESCAPE.sub(lambda m: chr(int(m[1] or m[2], 16)) if m[3] is None else _ECHAR[m[3]], text)


def _value(text: str, datatype: str | None):
    if datatype is None:
        return text
    if datatype == f"{XSD}boolean":
        return text in ("true", "1")
    if datatype == f"{XSD}integer":
        return int(text)
    if datatype == f"{XSD}double":
        return float(text)
    if datatype == JSON_TYPE:
        return json.loads(text)
    raise ValueError(f"no value of datatype <{datatype}> is written by to_ntriples")


def _union(classes: list[str]) -> str:
    if len(classes) == 1:
        return f"s:{classes[0]}"
    return f"[ a owl:Class ; owl:unionOf ( {' '.join(f's:{cls}' for cls in classes)} ) ]"


def _prefixes(*names: str) -> str:
    return "".join(f"@prefix {name}: <{PREFIXES[name]}> .\n" for name in names)


def _shape(name: str, target: str, ignored: list[str], checks: list[str]) -> str:
    parts = [f"shape:{name} a sh:NodeShape", target, "sh:closed true", f"sh:ignoredProperties ( {' '.join(ignored)} )",
             *(f"sh:property {check}" for check in checks)]
    return " ;\n    ".join(parts) + " .\n"
