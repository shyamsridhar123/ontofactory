"""Shared test setup: no test reads the operator's own variables (config.OPERATOR_ENV), which the CLI loads."""

import pytest

from ontofactory import config


@pytest.fixture(autouse=True)
def no_operator_env(monkeypatch, tmp_path_factory):
    monkeypatch.setattr(config, "OPERATOR_ENV", tmp_path_factory.getbasetemp() / "no-operator.env")
