"""A scripted author is not an approval or a verdict."""
import base64
import json

import pytest

from ontofactory.lifecycle import bend_workflow as workflow
from ontofactory.pdd.bend_evidence import BendOutcome


def test_diagnostics_return_only_limited_checker_output_to_the_writer():
    raw = json.dumps([
        {"commit": "a" * 40},
        {"action": "inspect", "stdout": "", "stderr": ""},
        {"action": "verdict", "returncode": 1, "error": None, "stdout": "",
         "stderr": base64.b64encode(b"SOME PROOFS FAIL\nwrong type\n" + b"x" * 20_000).decode()},
    ]).encode()
    feedback = workflow.repair_feedback(BendOutcome.INVALID_OR_INCOMPLETE, raw)
    assert "wrong type" in feedback and len(feedback) <= 4000
    assert "information" in feedback or "diagnostic" in feedback


@pytest.mark.parametrize("outcome", [v for v in BendOutcome if v != BendOutcome.INVALID_OR_INCOMPLETE])
def test_infrastructure_and_passes_never_request_semantic_repair(outcome):
    with pytest.raises(ValueError):
        workflow.repair_feedback(outcome, b"[]")


@pytest.mark.parametrize("stage", ["pr", "ci", "approve", "merge", "deploy", "smoke"])
def test_authoring_cannot_release_an_item_with_legacy_pass_records(stage, monkeypatch, tmp_path):
    from ontofactory.lifecycle import runner as stages
    from ontofactory.lifecycle.model import Item

    monkeypatch.setattr(stages, "_default_commit", lambda: "1" * 40)
    r = stages.Runner(tmp_path, engine=object(), github=object())
    r._bend_lease = object()
    monkeypatch.setattr(r, "_save", lambda item: None)
    monkeypatch.setattr(r, "_record", lambda *a, **k: None)
    monkeypatch.setattr(r, "_git_state", lambda: {})
    r._git_seen = {}
    monkeypatch.setattr(r, "_" + stage, lambda item: pytest.fail("legacy release path reached"))
    item = Item("SALE")
    assert not r._run_stage(item, stage)
    assert item.stage(stage).status == "waiting"


def test_approval_cli_shows_pins_but_requires_explicit_reviewed_values(tmp_path, monkeypatch, capsys):
    import shutil
    from pathlib import Path
    from ontofactory.cli import main
    from ontofactory.lifecycle import bend_state
    from ontofactory.lifecycle.integrity import check_digest
    from ontofactory.pdd.bend_manifest import load_manifest

    repo, store = tmp_path / "store", tmp_path / "operator"
    shutil.copytree(Path(__file__).parents[1] / "examples/bend_discount", repo)
    m = load_manifest(repo, "specs", "SALE")
    spec = repo / m.spec
    (spec / "checks.json").write_text(json.dumps({"checks": {p: check_digest((repo / p).read_bytes())
                                                              for p in m.boundary_files}}))
    card = spec / "decision-cards.md"
    card.write_text("## D1: Approve domain?\n\nAnswer:\nApproved by:\n")
    lease = bend_state.item_lease
    monkeypatch.setattr(bend_state, "item_lease", lambda root, item, **kw: lease(root, item, state_dir=store))
    # A host records that planning/review completed; neither displaying pins nor
    # editing candidate files should create this checkpoint.
    with lease(repo, "SALE", state_dir=store) as locked:
        locked.invalidate_review()
        locked.record_review(*bend_state.review_pins(repo, "SALE"))
    args = ["bend-approval", "SALE", "--repo", str(repo)]
    native, frozen = bend_state.contract_pins(repo, "SALE")
    assert main(args) == 0 and "No approval written" in capsys.readouterr().out
    with lease(repo, "SALE", state_dir=store) as locked:
        assert locked.approval(native, frozen) is None
    assert main([*args, "--native-sha256", native, "--spec-sha256", frozen]) != 0
    assert "open decision cards" in capsys.readouterr().err
    card.write_text("## D1: Approve domain?\n\nAnswer: Yes\nApproved by: fixture\n")
    assert main([*args, "--native-sha256", native, "--spec-sha256", frozen]) != 0
    native, frozen = bend_state.contract_pins(repo, "SALE")
    assert main([*args, "--native-sha256", native, "--spec-sha256", frozen]) == 0
    with lease(repo, "SALE", state_dir=store) as locked:
        assert locked.approval(native, frozen).by
