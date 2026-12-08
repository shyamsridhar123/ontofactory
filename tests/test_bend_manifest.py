"""Contract shared by Bend planning, freezing, CI discovery, and snapshot construction."""

import json
import os

import pytest

from ontofactory.config import ConfigError, from_dict
from ontofactory.lifecycle.integrity import frozen_paths
from ontofactory.pdd.bend_manifest import discover, load_manifest
from ontofactory.pdd.intent import spec_dir_hash


ITEM = "SALE-1"
SPEC = f"custom/specs/{ITEM}"
M = f"{SPEC}/bend.json"
LAW = f"{SPEC}/LAWS.bend"
PROOF = f"proofs/{ITEM}/PROOF.bend"
SUBJECT = "policy/discount.bend"
TEST = "tests/test_store.py"


@pytest.fixture
def snapshot(tmp_path):
    data = {
        "version": 1, "item": ITEM, "subject": SUBJECT, "entrypoint": "approval",
        "domain": "Whole basis points from 0 to 10000.", "interface": "basis points -> boolean",
        "proof": PROOF, "sources": ["policy/io.bend"], "law_helpers": [],
        "proof_helpers": [], "glue": ["store/discount.py"],
        "laws": {"R1": ["threshold"]}, "boundary_tests": {"R2": [f"{TEST}::test_calls_policy"]},
    }
    for path in (LAW, PROOF, SUBJECT, "policy/io.bend", "store/discount.py", TEST):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fixture\n")
    (tmp_path / M).write_text(json.dumps(data))
    (tmp_path / SPEC / "intent.md").write_text("## Requirements\n- R1: right threshold\n- R2: right call\n")
    return tmp_path, data


def load(root):
    return load_manifest(root, "custom/specs", ITEM)


def test_shared_manifest_and_frozen_paths(snapshot):
    root, _ = snapshot
    manifest = load(root)
    assert discover(root, "custom/specs", [ITEM]) == {ITEM: manifest}
    assert manifest.required_laws == ("threshold",)
    assert manifest.boundary_files == (TEST,)
    assert frozen_paths(root / SPEC, bend=manifest) == [TEST]


@pytest.mark.parametrize(("k", "v"), [
    ("version", True), ("version", 2), ("item", "OTHER"), ("typo", "val"),
    ("domain", ""), ("interface", {}), ("entrypoint", "def something"),
    ("laws", {}), ("laws", {"R1": ["threshold", "threshold"]}),
    ("boundary_tests", {}), ("laws", {"R3": ["typo"]}),
    ("boundary_tests", {"R2": ["tests/x.py"]}),
    ("proof", SUBJECT), ("subject", LAW), ("subject", PROOF),
    ("sources", ["policy/../other.bend"]), ("sources", ["/tmp/a.bend"]),
    ("sources", ["policy\\x.bend"]), ("sources", ["policy/discount.bend"]),
    ("sources", ["Policy/other.bend"]), ("sources", ["policy/DISCOUNT.bend"]),
    ("sources", ["policy/a.bend", "policy/A.bend"]), ("sources", ["policy/CON.bend"]),
    ("glue", [".ontofactory/runner.py"]), ("glue", [TEST]),
    ("proof_helpers", ["proofs/OTHER/h.bend"]), ("law_helpers", ["policy/io.bend"]),
])
def test_invalid_manifest(snapshot, k, v):
    root, data = snapshot
    (root / M).write_text(json.dumps({**data, k: v}))
    with pytest.raises(ValueError):
        load(root)


def test_missing_or_duplicate_keys(snapshot):
    root, data = snapshot
    del data["entrypoint"]
    (root / M).write_text(json.dumps(data))
    with pytest.raises(ValueError, match="entrypoint"):
        load(root)
    (root / M).write_text('{"version":1,"version":1}')
    with pytest.raises(ValueError, match="duplicate"):
        load(root)


@pytest.mark.parametrize("line", ["- R1: conflicting wording", "- R4: ", "- R4 bad format"])
def test_ambiguous_intent(snapshot, line):
    root, _ = snapshot
    with (root / SPEC / "intent.md").open("a") as f:
        f.write(line + "\n")
    with pytest.raises(ValueError, match="requirement"):
        load(root)


def test_enrollment_survives_manifest_removal(snapshot):
    root, _ = snapshot
    with pytest.raises(ValueError, match="enroll"):
        discover(root, "custom/specs", [])
    (root / M).rename(root / SPEC / "removed.json")
    with pytest.raises(ValueError, match="bend.json"):
        discover(root, "custom/specs", [ITEM])
    assert discover(root, "custom/specs", []) == {}


@pytest.mark.parametrize("command", [["prove", "--ci"], ["prove", ITEM], ["receipt", ITEM], ["run", ITEM]])
def test_incomplete_backend_never_passes_enrolled_item_as_python(tmp_path, command, capsys):
    from ontofactory.cli import main

    (tmp_path / ".ontofactory").mkdir()
    (tmp_path / ".ontofactory/config.toml").write_text(f'[pdd]\nbend_items = ["{ITEM}"]\n')
    assert main([*command, "--repo", str(tmp_path)]) != 0
    captured = capsys.readouterr()
    expected = ("authoring requires [engine] cell = true" if command[0] == "run"
                else f"missing specs/{ITEM}/bend.json")
    assert f"{ITEM}: Bend verification is required; {expected}" in captured.out + captured.err
    assert not (tmp_path / "factory-runs").exists()


def test_operator_enrollment_cannot_be_removed_by_candidate(tmp_path, monkeypatch, capsys):
    from ontofactory.cli import main
    from ontofactory.pdd import bend_manifest

    registry = tmp_path / "operator.json"
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", registry)
    root = tmp_path / "checkout"
    root.mkdir()
    registry.write_text(json.dumps({str(root.resolve()): [ITEM]}))
    for args in (["prove", "--ci"], ["prove", ITEM], ["receipt", ITEM], ["run", ITEM]):
        assert main([*args, "--repo", str(root)]) != 0
        out = capsys.readouterr()
        expected = ("authoring requires [engine] cell = true" if args[0] == "run"
                    else f"missing specs/{ITEM}/bend.json")
        assert f"{ITEM}: Bend verification is required; {expected}" in out.out + out.err
    for alias in (f"../specs/{ITEM}", f"{ITEM}/.", f"sub/../{ITEM}", ITEM.lower()):
        assert main(["prove", alias, "--repo", str(root)]) != 0
        out = capsys.readouterr()
        expected = (f"{alias}: Bend verification is required; missing or mismatched enrollment" if alias == ITEM.lower()
                    else f"invalid portable repository path: {alias!r}")
        assert expected in out.out + out.err and "nothing to prove" not in out.out


def test_unenrolled_manifest_is_not_empty_ci_success(snapshot):
    from ontofactory.cli import main

    root, _ = snapshot
    (root / ".ontofactory").mkdir()
    (root / ".ontofactory/config.toml").write_text('[pdd]\nspecs_dir = "custom/specs"\n')
    assert main(["prove", "--ci", "--repo", str(root)]) != 0


def test_frozen_discovery_cannot_omit_a_native_manifest(snapshot):
    root, data = snapshot
    with pytest.raises(ValueError, match="manifest"):
        frozen_paths(root / SPEC)
    stale = load(root)
    (root / M).write_text(json.dumps({**data, "interface": "another interface"}))
    with pytest.raises(ValueError, match="manifest"):
        frozen_paths(root / SPEC, bend=stale)


def test_native_freeze_uses_enrollment_even_if_manifest_was_removed(snapshot):
    from ontofactory.pdd.bend_manifest import frozen_bend_paths

    root, _ = snapshot
    config = from_dict({"pdd": {"specs_dir": "custom/specs", "bend_items": [ITEM]}}).pdd
    (root / SPEC / "build-plan.md").write_text("## Smoke scenarios\n- `tests/check_order.py`: smoke\n")
    assert frozen_bend_paths(root, config, ITEM) == ["tests/check_order.py", TEST]
    (root / SPEC / "build-plan.md").write_text("## Smoke scenarios\n- `../outside/test.py`: smoke\n")
    with pytest.raises(ValueError):
        frozen_bend_paths(root, config, ITEM)
    (root / M).unlink()
    with pytest.raises(ValueError, match="bend.json"):
        frozen_bend_paths(root, config, ITEM)


def test_native_freeze_validates_inputs_and_future_target_case(snapshot):
    from ontofactory.pdd.bend_manifest import frozen_bend_paths

    root, _ = snapshot
    config = from_dict({"pdd": {"specs_dir": "custom/specs", "bend_items": [ITEM]}}).pdd
    plan = root / SPEC / "build-plan.md"
    (root / TEST).unlink()
    plan.write_text("## Smoke scenarios\n- `tests/Test_Store.py`: smoke\n")
    with pytest.raises(ValueError, match="case"):
        frozen_bend_paths(root, config, ITEM)
    plan.unlink()
    os.link(root / PROOF, plan)
    with pytest.raises(ValueError, match="link"):
        frozen_bend_paths(root, config, ITEM)


def test_registry_rejects_linked_data(tmp_path, monkeypatch):
    from ontofactory.pdd import bend_manifest

    root = tmp_path / "repo"
    root.mkdir()
    registry = tmp_path / "operator.json"
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", registry)
    (root / "data").write_text("{}")
    os.link(root / "data", registry)
    with pytest.raises(ValueError, match="link"):
        bend_manifest.enrolled_items(root, from_dict({}).pdd)
    registry.unlink()
    try:
        registry.symlink_to(tmp_path / "absent")
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError, match="link"):
        bend_manifest.enrolled_items(root, from_dict({}).pdd)

def test_candidate_hashes_declared_sources_and_tests(snapshot):
    root, _ = snapshot
    manifest = load(root)
    approved = manifest.approval_digest(root)
    for path in [SUBJECT, "policy/io.bend", "store/discount.py", TEST]:
        before = manifest.candidate_digest(root)
        (root / path).write_bytes(b"fixture\r\n")
        assert manifest.candidate_digest(root) != before
        assert manifest.approval_digest(root) == approved


def test_manifest_carries_validated_meaning_and_checks_cached_inputs(snapshot):
    root, data = snapshot
    m = load(root)
    assert (m.domain, m.interface) == (data["domain"], data["interface"])
    with (root / SPEC / "intent.md").open("a") as f:
        f.write("- R3: new uncovered obligation\n")
    with pytest.raises(ValueError, match="intent"):
        m.approval_digest(root)


def test_duplicate_law_across_requirements(snapshot):
    root, data = snapshot
    data["laws"]["R2"] = list(data["laws"]["R1"])
    (root / M).write_text(json.dumps(data))
    with pytest.raises(ValueError, match="duplicate"):
        load(root)


def test_exact_identities_are_separate_from_legacy_normalization(snapshot):
    root, data = snapshot
    manifest = load(root)
    old = manifest.approval_digest(root)
    snapshot_digest = manifest.candidate_digest(root)
    (root / PROOF).write_bytes(b"another proof\n")
    assert manifest.approval_digest(root) == old
    assert manifest.candidate_digest(root) != snapshot_digest
    legacy = spec_dir_hash(root / SPEC)
    (root / LAW).write_bytes(b"fixture\r\n")
    assert spec_dir_hash(root / SPEC) == legacy
    assert manifest.approval_digest(root) != old
    before = manifest.approval_digest(root)
    (root / M).write_text(json.dumps({**data, "interface": "whole percentage -> boolean"}))
    assert load(root).approval_digest(root) != before
    (root / SUBJECT).unlink()
    with pytest.raises(ValueError, match="discount.bend"):
        load(root).candidate_digest(root)


def test_hardlinked_dependency_rejected(snapshot):
    root, _ = snapshot
    (root / SUBJECT).unlink()
    os.link(root / PROOF, root / SUBJECT)
    with pytest.raises(ValueError, match="link"):
        load(root)


def test_directory_symlink_rejected_even_during_planning(snapshot):
    root, data = snapshot
    try:
        (root / "alias").symlink_to(root / "policy", target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    (root / M).write_text(json.dumps({**data, "sources": ["alias/not_written_yet.bend"]}))
    with pytest.raises(ValueError, match="link"):
        load(root)


def test_enrollment_config_is_unambiguous():
    assert from_dict({}).pdd.bend_items == []
    assert from_dict({"pdd": {"bend_items": [ITEM]}}).pdd.bend_items == [ITEM]
    for items in ([ITEM, ITEM.lower()], ["../item"], ["CON"], ["item."]):
        with pytest.raises(ConfigError):
            from_dict({"pdd": {"bend_items": items}})
