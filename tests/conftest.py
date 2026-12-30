"""Shared test setup: no test reads the operator's own variables (config.OPERATOR_ENV), which the CLI loads, or their
kill switch, shift lease and shift log (lifecycle/runner.py, lifecycle/shift.py), or the model gateway's log
(engine/claude.py), which a runner in cell mode counts toward the day cap."""

import pytest

from ontofactory import config
from ontofactory.engine import claude
from ontofactory.lifecycle import runner, shift
from ontofactory.pdd import bend_manifest


@pytest.fixture(autouse=True)
def no_operator_env(monkeypatch, tmp_path_factory):
    base = tmp_path_factory.getbasetemp()
    monkeypatch.setattr(config, "OPERATOR_ENV", base / "no-operator.env")
    monkeypatch.setattr(config, "BEND_RELEASE_POLICY", base / "no-bend-release.json")
    monkeypatch.setattr(config, "GITEA_DIR", base / "no-gitea")
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", base / "no-bend-enrollments.json")
    monkeypatch.setattr(runner, "STOP_FILE", base / "no-STOP")
    monkeypatch.setattr(shift, "LEASE", base / "shift.lease")
    monkeypatch.setattr(shift, "LOG", base / "shift.log")
    monkeypatch.setattr(claude, "GATEWAY_LOG", base / "no-gateway.jsonl", raising=False)
