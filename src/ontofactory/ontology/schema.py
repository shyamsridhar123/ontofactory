"""Lifecycle ontology schema: classes, relations, allowed triples, required props (docs/DESIGN.md)."""

from __future__ import annotations

CLASSES: tuple[str, ...] = (
    "DocType", "Field", "Role", "Module", "Symbol", "DocEvent", "WorkItem", "Requirement",
    "DecisionCard", "Contract", "Trusted", "Test", "Verification", "Mutant", "Receipt",
    "RoutingDecision", "PullRequest", "Deployment", "Incident",
)

# Anything outside this set fails Ontology.validate().
ALLOWED: frozenset[tuple[str, str, str]] = frozenset({
    ("DocType", "hasField", "Field"),
    ("Field", "linksTo", "DocType"),
    ("DocType", "hasChild", "DocType"),
    ("Role", "canRead", "DocType"),
    ("Role", "canWrite", "DocType"),
    ("Role", "canSubmit", "DocType"),
    ("Module", "defines", "Symbol"),
    ("Symbol", "calls", "Symbol"),
    ("Module", "imports", "Module"),
    ("Symbol", "implements", "DocType"),
    ("Symbol", "handles", "DocEvent"),
    ("DocEvent", "on", "DocType"),
    ("Symbol", "readsField", "Field"),
    ("Symbol", "writesField", "Field"),
    ("WorkItem", "states", "Requirement"),
    ("DecisionCard", "resolves", "Requirement"),
    ("Requirement", "refinedBy", "Contract"),
    ("Contract", "constrains", "Symbol"),
    ("Requirement", "concerns", "DocType"),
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

# Props a node of the class must carry. Only classes whose consumers (query, brief, build) read a
# prop are listed; every other class requires nothing.
REQUIRED_PROPS: dict[str, tuple[str, ...]] = {cls: () for cls in CLASSES} | {
    "Field": ("doctype", "fieldname", "fieldtype"),
    "DocEvent": ("doctype", "event"),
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
