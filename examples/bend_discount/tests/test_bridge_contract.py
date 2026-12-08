"""Python input and output contracts, exercised only inside the Linux test cell."""
import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import decode_decision, permit


def test_runtime_artifact_is_mounted_read_only_and_executable():
    program = Path(os.environ["DISCOUNT_POLICY_BIN"])
    assert program.is_file() and os.access(program, os.X_OK)
    assert os.statvfs(program).f_flag & os.ST_RDONLY


@pytest.mark.parametrize(("basis", "approved"), [
    (-1, False), (10_001, True), (1000.0, False), (True, True), ("1000", False),
    (1000, 0), (1000, 1), (1000, "yes"), (None, True),
])
def test_bridge_rejects_bad_inputs_before_opening_a_program(tmp_path, basis, approved):
    with pytest.raises(ValueError):
        permit(basis, approved, executable=tmp_path / "not-installed", expected_sha256="a" * 64)


def test_bridge_rejects_substituted_program_without_running_it(tmp_path):
    program = tmp_path / "substituted"
    program.write_bytes(b"not the approved executable")
    with pytest.raises(ValueError, match="digest"):
        permit(1001, False, executable=program, expected_sha256=hashlib.sha256(b"approved").hexdigest())


@pytest.mark.parametrize(("output", "expected"), [(b"allow\n", True), (b"deny\n", False)])
def test_bridge_decodes_actual_native_decision(output, expected):
    assert decode_decision(0, output, b"") is expected


@pytest.mark.parametrize(("rc", "stdout", "stderr"), [
    (1, b"allow\n", b""), (0, b"maybe\n", b""), (0, b"allow\nmore", b""),
    (0, b"", b"allow\n"), (0, b"deny\n", b"failed"),
])
def test_bridge_never_defaults_to_allow(rc, stdout, stderr):
    with pytest.raises(RuntimeError):
        decode_decision(rc, stdout, stderr)
