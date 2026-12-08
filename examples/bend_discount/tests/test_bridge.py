"""Frozen application boundary: a trusted harness supplies an actual read-only ELF and its binding."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import permit


@pytest.mark.parametrize(("basis", "approved", "expected"), [
    (0, False, True), (999, False, True), (999, True, True),
    (1000, False, True), (1000, True, True),
    (1001, False, False), (1001, True, True), (10000, False, False), (10000, True, True),
])
def test_discount_boundaries(basis, approved, expected):
    observed = permit(basis, approved, executable=Path(os.environ["DISCOUNT_POLICY_BIN"]),
                      expected_sha256=os.environ["DISCOUNT_POLICY_SHA256"])
    assert observed is expected
