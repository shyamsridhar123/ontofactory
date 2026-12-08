"""Identity and policy checks for the shared native gate (no live model or remote service)."""
import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle import bend_gate as gate
from test_bend_state import approve, paths
from test_pdd_bend import git


@pytest.fixture
def history(tmp_path):
    repo = tmp_path
    git(repo, "init", "-qb", "main")
    (repo / "app.py").write_text("value = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Base")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "checkout", "-qb", "factory/SALE")
    (repo / "app.py").write_text("value = 2\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Feature")
    return repo, base, git(repo, "rev-parse", "HEAD").decode().strip()


def test_native_verification_binds_all_git_inputs_except_its_own_receipt(history):
    repo, base, head = history
    before = gate.content_digest(repo, head, "specs/SALE")
    assert gate.base_commit(repo, from_dict({}), head) == base
    spec = repo / "specs/SALE"
    spec.mkdir(parents=True)
    (spec / "receipt.md").write_text("Display only\n")
    (spec / "receipt.json").write_text("{}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Receipt")
    assert before == gate.content_digest(repo, git(repo, "rev-parse","HEAD").decode().strip(), "specs/SALE")
    (spec / "checks.json").write_text("{}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Changed coverage")
    assert before != gate.content_digest(repo, git(repo, "rev-parse","HEAD").decode().strip(), "specs/SALE")


def test_dirty_source_or_controls_are_not_the_committed_candidate(history):
    repo, _, _ = history
    gate.require_clean(repo, "specs/SALE")
    (repo / "factory-runs").mkdir()
    (repo / "factory-runs/lifecycle.json").write_text("{}")
    gate.require_clean(repo, "specs/SALE", record_dir="factory-runs")
    (repo / "app.py").write_text("different")
    with pytest.raises(ValueError, match="uncommitted"):
        gate.require_clean(repo, "specs/SALE", record_dir="factory-runs")


def test_base_is_not_selected_by_an_invalid_config_ref_or_unrelated_history(history, monkeypatch):
    repo, _, head = history
    config = from_dict({})
    config.project.default_branch = "--bad"
    with pytest.raises(ValueError):
        gate.base_commit(repo, config, head)
    config.project.default_branch = "main"
    monkeypatch.setenv("ONTOFACTORY_BEND_BASE", head)
    with pytest.raises(ValueError):
        gate.base_commit(repo, config, head)


def test_image_pin_is_not_a_tag(monkeypatch):
    monkeypatch.setenv("ONTOFACTORY_BEND_PYTHON_IMAGE", "python:latest")
    with pytest.raises(ValueError, match="image"):
        gate.test_image()


@pytest.mark.parametrize("cell", [False, True])
@pytest.mark.parametrize("registered", [False, True], ids=["unregistered-manifest", "registered"])
def test_unenrolled_item_in_enrolled_checkout_never_runs_legacy_host_commands(history, monkeypatch, cell, registered):
    from ontofactory.lifecycle import runner as stages

    repo, _, _ = history
    config = from_dict({"pdd": {"bend_items": ["SALE"] if registered else []}, "engine": {"cell": cell}})
    (repo / "specs/SALE").mkdir(parents=True)
    (repo / "specs/SALE/bend.json").write_text("{}")
    monkeypatch.setattr(stages, "_default_commit", lambda: "1" * 40)
    runner = stages.Runner(repo, config, engine=object(), github=object())
    monkeypatch.setattr(runner, "_run_item", lambda *args: pytest.fail("entered legacy runner"))
    with pytest.raises(ValueError, match="isolated legacy"):
        runner.run("OTHER", issue=1)


@pytest.mark.parametrize("command", ["command", "trusted_command", "reset_command"])
def test_checkout_test_commands_never_satisfy_an_enrolled_gate(paths, monkeypatch, command):
    repo, home = paths
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    (repo / "specs/SALE/decision-cards.md").write_text("## D1: Apply this policy?\n\nAnswer: Yes\nApproved by: fixture\n")
    git(repo, "init", "-qb", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Reviewed requirements")
    approve(repo, None)
    config = from_dict({"pdd": {"bend_items": ["SALE"]}, "tests": {command: "unused-check-command"}})
    with pytest.raises(ValueError, match="checkout-configured host test commands"):
        gate.direct_gate(repo, config, "SALE")


@pytest.mark.parametrize("lane,mode", [("test", "off"), ("test", "shadow"), ("proof", "off")])
def test_routing_or_rule_mode_cannot_skip_a_required_native_gate(history, monkeypatch, lane, mode):
    from ontofactory.config import CHECK_RULES
    from ontofactory.lifecycle import runner as stages
    from ontofactory.lifecycle.model import Item

    repo, _, _ = history
    config = from_dict({"pdd": {"bend_items": ["SALE"]}, "rules": dict.fromkeys(CHECK_RULES, mode)})
    monkeypatch.setattr(stages, "_default_commit", lambda: "1" * 40)
    runner = stages.Runner(repo, config, engine=object(), github=object())
    runner._bend_lease = object()  # run() already established enrollment
    def rejected(*args):
        raise ValueError("kernel rejected fixture proof")
    monkeypatch.setattr(gate, "runner_gate", rejected)
    monkeypatch.setattr(runner, "_verify_tests", lambda *args: pytest.fail("ran the legacy gate"))
    with pytest.raises(ValueError, match="kernel rejected fixture proof"):
        runner._verify(Item("SALE", route={"lane": lane}))
