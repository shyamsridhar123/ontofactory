"""Turtle, JSON-LD, SHACL validation and an RDFS check of the OWL, with the semantica extra (SPEC section 4.3).

Each function imports semantica, rdflib or owlrl when it runs, so no core module loads them. Without the extra, a
function raises ImportError with the install command. Semantica is used only for run_shacl_validation, its pySHACL
wrapper: the research measured faults in its OWL and SHACL generators, its OntologyValidator and its provenance in
0.7.0 (docs/DESIGN.md).
"""

from __future__ import annotations

import importlib

from .rdf import PROP, PROV, SCHEMA
from .schema import CLASSES

INSTALL = 'uv sync --extra semantica, or pip install "ontofactory[semantica]"'
FORMATS = {"ttl": "turtle", "jsonld": "json-ld"}


def serialize(nt: str, fmt: str) -> str:
    """The N-Triples of rdf.to_ntriples as Turtle (fmt "ttl") or JSON-LD ("jsonld"), written by rdflib. Each parses
    back to the same triples."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown RDF format {fmt!r}; expected one of {', '.join(FORMATS)}")
    graph = _extra("rdflib").Graph()
    for prefix, namespace in (("s", SCHEMA), ("p", PROP), ("prov", PROV)):
        graph.bind(prefix, namespace)
    graph.parse(data=nt, format="nt")
    return graph.serialize(format=FORMATS[fmt])


def shacl(nt: str, shapes: str) -> tuple[bool, list[tuple[str, str, str]]]:
    """N-Triples checked against SHACL shapes in Turtle by Semantica's run_shacl_validation, which runs pySHACL with
    no inference. Returns whether the data conforms, and each result as (focus node, path, message), sorted."""
    report = _extra("semantica.ontology").run_shacl_validation(nt, shapes, data_graph_format="nt")
    # pySHACL gives an inverse path as a blank node, whose id changes from run to run: such a path is ""
    results = sorted((v.focus_node, v.result_path if ":" in (v.result_path or "") else "", v.message or "")
                     for v in (*report.violations, *report.warnings, *report.infos))
    return bool(report.conforms), results


def owl_wrong_types(nt: str, owl: str) -> int:
    """How many rdf:type triples the RDFS closure of the data and the OWL (rdf.owl()) adds whose object is a schema
    class other than the node's own, computed by owlrl. 0 when every edge is an allowed triple."""
    rdflib, owlrl = _extra("rdflib"), _extra("owlrl")
    graph = rdflib.Graph().parse(data=nt, format="nt")
    classes = {rdflib.URIRef(SCHEMA + cls) for cls in CLASSES}
    own = {node: cls for node, cls in graph.subject_objects(rdflib.RDF.type) if cls in classes}
    graph.parse(data=owl, format="turtle")
    owlrl.DeductiveClosure(owlrl.RDFS_Semantics).expand(graph)
    return sum(1 for node, cls in graph.subject_objects(rdflib.RDF.type) if cls in classes and own.get(node) != cls)


def _extra(module: str):
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise ImportError(f"{module} is not installed. Install the semantica extra: {INSTALL}") from exc
