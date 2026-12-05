"""Shared test setup: no test reads the operator's own variables (config.OPERATOR_ENV), which the CLI loads, or their
kill switch, shift lease and shift log (lifecycle/runner.py, lifecycle/shift.py)."""

import pytest

from ontofactory import config
from ontofactory.lifecycle import runner, shift


@pytest.fixture(autouse=True)
def no_operator_env(monkeypatch, tmp_path_factory):
    base = tmp_path_factory.getbasetemp()
    monkeypatch.setattr(config, "OPERATOR_ENV", base / "no-operator.env")
    monkeypatch.setattr(runner, "STOP_FILE", base / "no-STOP")
    monkeypatch.setattr(shift, "LEASE", base / "shift.lease")
    monkeypatch.setattr(shift, "LOG", base / "shift.log")
