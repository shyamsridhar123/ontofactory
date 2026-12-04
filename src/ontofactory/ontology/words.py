"""The words agents and people read, and the neutral text they default to.

Ids and props name no framework. The text a brief, an impact list, a check finding or a prompt prints takes its words
from the first enabled adapter (ontofactory.adapters.words), over NEUTRAL_WORDS. Each key is a word, a phrase or a
prompt passage; list-valued keys (pseudo_roles, copy_intent) hold one item per line.
"""

from __future__ import annotations

NEUTRAL_EXAMPLE = '''"""Contracts for EX-9: stock adjustments above 50 units need a Stock Manager."""

from ontofactory.pdd.spec import Spec, finite, subsets

STRICTNESS = ("allow", "needs_manager", "refused")

spec = Spec(target="shop.policy.stock:adjustment_decision", item="EX-9")
spec.domain(
    units=finite(range(0, 1001)),
    roles=finite(subsets(["Stock User", "Stock Manager", "Other Role"])),
)


# R1: an adjustment of 50 units or fewer needs no approval.
@spec.ensures("C1", requirement="R1", text="50 units or fewer is allowed without approval")
def small_is_allowed(units, roles, result):
    return units > 50 or result == "allow"


# R2: from 51 to 500 units, a user without the Stock Manager role needs approval.
@spec.ensures("C2", requirement="R2", text="51 to 500 units needs a Stock Manager")
def medium_needs_manager(units, roles, result):
    return not (50 < units <= 500 and "Stock Manager" not in roles) or result == "needs_manager"


# R2: a Stock Manager may adjust 51 to 500 units without further approval.
@spec.ensures("C3", requirement="R2", text="a Stock Manager may adjust up to 500 units")
def manager_may_adjust(units, roles, result):
    return not (50 < units <= 500 and "Stock Manager" in roles) or result == "allow"


# R3: more than 500 units is refused for everyone.
@spec.ensures("C4", requirement="R3", text="more than 500 units is refused")
def large_is_refused(units, roles, result):
    return units <= 500 or result == "refused"


# R2: adding a unit never gives a less strict answer.
@spec.ensures("C5", requirement="R2", text="more units never need less approval", relational=True)
def more_units_never_looser(call, units, roles):
    more = min(units + 1, 1000)
    return STRICTNESS.index(call(units=units, roles=roles)) <= STRICTNESS.index(call(units=more, roles=roles))


# R2: the glue reads the session user's roles from the framework; the proof does not cover that call.
spec.trusted(
    "T1",
    guards="shop.auth.session_roles",
    assumes="returns every role of the session user, including roles that come from a group",
    test="tests/test_ex9_boundaries.py::test_session_roles_include_group_roles",
)

# R2, R3: the framework runs the check before every Stock Entry submit, and its error blocks the submit.
spec.trusted(
    "T2",
    guards="Stock Entry.before_submit",
    assumes="the framework runs shop.stock.glue.check_adjustment before each Stock Entry submit, and a validation error raised there stops the submit",
    test="tests/test_ex9_boundaries.py::test_submit_blocked_without_manager",
)'''

NEUTRAL_WORDS: dict[str, str] = {
    # ids, briefs and check findings
    "Entity": "Entity",  # the id prefix agents read, and R-GUARD's finding
    "Entities": "Entities",  # the brief's section header
    "Event": "Event",
    "entities_key": "entities",  # the impact text's list of entities
    "lockable": "lockable",  # a brief note, and R-COPY's finding
    "child": "child",
    "implements_note": "implementation of",  # a brief Handlers line: "<symbol> (implementation of <entity>)"
    "copy_off": "copy_off",  # R-COPY: the flags a field on a lockable entity states
    "edit_after_lock": "edit_after_lock",
    "copy_ops": "copy and amend",
    "copy_intent": "",  # R-COPY: patterns intent.md must match, one per line; none: no intent finding
    "access_level": "access level",  # R-ACCESS
    "reach": "calls",  # B3: how a test reaches a changed function
    "pseudo_roles": "",  # role labels that never match a text, one per line
    # prompt passages (engine/prompts)
    "entities_word": "entities",
    "entity_word": "entity",
    "metadata_files": "the files that declare them",
    "framework_imports": "framework",
    "framework": "the framework",
    "framework_names": "the framework or its apps",
    "guard_forms": "a framework or repository function as a dotted path (`shop.auth.session_roles`, "
                   "`shop.stock.glue.check_adjustment`), an entity (`Stock Entry`), an entity event as Entity.event "
                   "(`Stock Entry.before_submit`), or a field as Entity.fieldname "
                   "(`Sales Order.additional_discount_percentage`)",
    "glue_forms": "event handler, entity method or entry point",
    "boundaries": "event wiring, record fields and their values, database reads, the session user's roles, "
                  "permission checks, status changes, validation errors that block a save",
    "boundary_kinds": "event wiring, record fields, roles, permissions, database reads, status changes",
    "test_site": "a test environment",
    "copy_rule": "R-COPY: a new field on a lockable entity leaves copy_off or edit_after_lock unset, or intent.md "
                 "does not say what copy and amend do with it.",
    "worked_example": NEUTRAL_EXAMPLE,
}


def show_id(nid: str, words: dict[str, str] | None = None) -> str:
    """An id as agents and people read it: the Entity: and Event: prefixes in the adapter's words."""
    cls, sep, key = nid.partition(":")
    if sep and cls in ("Entity", "Event"):
        return f"{(words or NEUTRAL_WORDS)[cls]}:{key}"
    return nid
