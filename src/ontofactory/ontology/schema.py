"""Lifecycle ontology schema: classes, relations, allowed triples, required props, semantic types (docs/DESIGN.md).

The classes name no framework. An Entity is a type of business record and an Event a point in its lifecycle; an
adapter (ontofactory.adapters) reads them from one framework's declarations. A Term is a business term that a person
certified (ontology/inferred.py); it denotes the Entities and Fields it names.
"""

from __future__ import annotations

SCHEMA_VERSION = 2  # a saved file of an older version migrates on load (Ontology.load, adapters.migrate)

CLASSES: tuple[str, ...] = (
    "Entity", "Field", "Role", "Module", "Symbol", "Event", "EntryPoint", "Term", "WorkItem", "Requirement",
    "DecisionCard", "Contract", "Trusted", "Test", "Verification", "Mutant", "Receipt",
    "RoutingDecision", "PullRequest", "Deployment", "Incident",
)

# Anything outside this set fails Ontology.validate().
ALLOWED: frozenset[tuple[str, str, str]] = frozenset({
    ("Entity", "hasField", "Field"),
    ("Field", "linksTo", "Entity"),
    ("Entity", "hasChild", "Entity"),
    ("Role", "canRead", "Entity"),
    ("Role", "canWrite", "Entity"),
    ("Role", "canSubmit", "Entity"),
    ("Module", "defines", "Symbol"),
    ("Symbol", "calls", "Symbol"),
    ("Module", "imports", "Module"),
    ("Symbol", "implements", "Entity"),
    ("Symbol", "handles", "Event"),
    ("Event", "on", "Entity"),
    ("Symbol", "readsField", "Field"),
    ("Symbol", "writesField", "Field"),
    ("Symbol", "serves", "EntryPoint"),
    ("Term", "denotes", "Entity"),
    ("Term", "denotes", "Field"),
    ("WorkItem", "states", "Requirement"),
    ("DecisionCard", "resolves", "Requirement"),
    ("Requirement", "refinedBy", "Contract"),
    ("Contract", "constrains", "Symbol"),
    ("Requirement", "concerns", "Entity"),
    ("Requirement", "concerns", "Field"),
    ("Trusted", "guards", "Symbol"),
    ("Test", "verifies", "Contract"),
    ("Test", "verifies", "Trusted"),
    ("Verification", "evidences", "Contract"),
    ("Mutant", "mutates", "Symbol"),
    ("Mutant", "killedBy", "Contract"),
    ("Receipt", "covers", "Requirement"),
    ("RoutingDecision", "routes", "WorkItem"),
    ("PullRequest", "implements", "WorkItem"),
    ("Deployment", "includes", "PullRequest"),
    ("Incident", "observedIn", "Deployment"),
    ("Incident", "opens", "WorkItem"),
    ("Incident", "suspects", "PullRequest"),
})

RELATIONS: tuple[str, ...] = tuple(sorted({rel for _, rel, _ in ALLOWED}))

# Lowest to highest. "certified" needs prov["approver"]; validate() enforces it.
STATUSES: tuple[str, ...] = ("ambiguous", "proposed", "confirmed", "certified")
STATUS_RANK: dict[str, int] = {s: i for i, s in enumerate(STATUSES)}

# graphify edge labels -> ontology status.
GRAPHIFY_STATUS: dict[str, str] = {"EXTRACTED": "confirmed", "INFERRED": "proposed", "AMBIGUOUS": "ambiguous"}

# What a Field holds, whatever its native type (its fieldtype prop). validate() rejects any other value. R-MONEY reads
# money and percent; a reference or children field names the entity it points at in its target prop.
SEMTYPES: tuple[str, ...] = (
    "money", "percent", "number", "currency", "reference", "children", "status", "enum", "identifier", "temporal",
    "boolean", "text", "other",
)

# Props a node of the class must carry. Only classes whose consumers (query, brief, build) read a
# prop are listed; every other class requires nothing.
REQUIRED_PROPS: dict[str, tuple[str, ...]] = {cls: () for cls in CLASSES} | {
    "Field": ("entity", "fieldname", "fieldtype", "semtype"),
    "Event": ("entity", "event"),
    "EntryPoint": ("name",),
    "Requirement": ("text",),
    "Contract": ("clause",),
}


def validate_triple(src_cls: str, rel: str, dst_cls: str) -> bool:
    return (src_cls, rel, dst_cls) in ALLOWED


def node_id(cls: str, key: str) -> str:
    return f"{cls}:{key}"


def split_id(nid: str) -> tuple[str, str]:
    cls, _, key = nid.partition(":")
    return cls, key
