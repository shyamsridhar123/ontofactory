"""Lifecycle ontology: schema, graph store, builder, queries, prompt brief and the words agents read.

The ontology names no framework: an Entity is a type of business record, read by an adapter (ontofactory.adapters)
from one framework's declarations.
"""

from .brief import brief, estimate_tokens, impact_text
from .build import build_ontology, from_code_graph, promote_evidenced, record_evidence
from .query import concepts_for_text, impact, neighbors, summary, trace
from .schema import (
    ALLOWED, CLASSES, RELATIONS, REQUIRED_PROPS, SCHEMA_VERSION, SEMTYPES, STATUSES, node_id, validate_triple,
)
from .store import Ontology, migrate
from .words import NEUTRAL_WORDS, show_id

__all__ = [
    "ALLOWED", "CLASSES", "NEUTRAL_WORDS", "RELATIONS", "REQUIRED_PROPS", "SCHEMA_VERSION", "SEMTYPES", "STATUSES",
    "Ontology", "brief", "build_ontology", "concepts_for_text", "estimate_tokens", "from_code_graph", "impact",
    "impact_text", "migrate", "neighbors", "node_id", "promote_evidenced", "record_evidence", "show_id", "summary",
    "trace", "validate_triple",
]
