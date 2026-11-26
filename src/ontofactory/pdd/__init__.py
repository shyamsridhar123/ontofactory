"""Proof-Driven Development engine (PDD Kit semantics; see docs/DESIGN.md).

proved = every input of a declared finite domain checked, for a deterministic pure target;
checked = property-based, sampled or symbolic (CrossHair) search found no counterexample, not a
proof; trusted = an assumed boundary contract paired with a named test that passed;
uncovered = no evidence. Verus proves Rust code, so it never labels a Python target.
"""

from .intent import Card, Intent, parse_cards, parse_intent, spec_hash, validate_cards
from .landscape import LandscapeRow, build_landscape, counts
from .mutate import Mutant, MutationReport, mutation_check
from .receipt import receipt, render_receipt
from .spec import (
    Clause,
    Finite,
    Floats,
    Ints,
    SampledFrom,
    Spec,
    Trusted,
    finite,
    floats,
    ints,
    load_spec,
    sampled_from,
    subsets,
)
from .verify import ClauseResult, SpecResult, TrustedResult, run_trusted_tests, verify

__all__ = [
    "Card", "Clause", "ClauseResult", "Finite", "Floats", "Intent", "Ints", "LandscapeRow",
    "Mutant", "MutationReport", "SampledFrom", "Spec", "SpecResult", "Trusted", "TrustedResult",
    "build_landscape", "counts", "finite", "floats", "ints", "load_spec", "mutation_check",
    "parse_cards", "parse_intent", "receipt", "render_receipt", "run_trusted_tests",
    "sampled_from", "spec_hash", "subsets", "validate_cards", "verify",
]
