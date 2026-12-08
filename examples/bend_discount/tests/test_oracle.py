"""Use the actual binary, not a second implementation in the shipping wrapper."""
import os
import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import permit


@settings(max_examples=35, derandomize=True, deadline=None)
@given(st.integers(min_value=0, max_value=10_000), st.booleans())
def test_real_component_agrees_with_reference_only_on_shared_domain(basis, approved):
    observed = permit(basis, approved, executable=Path(os.environ["DISCOUNT_POLICY_BIN"]),
                      expected_sha256=os.environ["DISCOUNT_POLICY_SHA256"])
    assert observed == (basis <= 1000 or approved)
