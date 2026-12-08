"""Use the real packaged checker and kernel. Deliberately separate from fast model-free protocol tests."""
import json
import os
import subprocess

import pytest

from ontofactory.pdd.bend import check_bend
from ontofactory.pdd.bend_evidence import BendOutcome
from ontofactory.pdd.bend_manifest import load_manifest


@pytest.fixture
def image():
    actual = os.environ.get("ONTOFACTORY_TEST_BEND_IMAGE")
    if not actual:
        pytest.fail("the Bend integration suite requires ONTOFACTORY_TEST_BEND_IMAGE=sha256:<built image ID>")
    return actual


@pytest.fixture
def policy(tmp_path):
    root = tmp_path
    files = {
        "app/policy.bend": "import Base\n\ndef permit(manager: Bool) -> Bool:\n  manager\n",
        "specs/SALE/intent.md": "## Requirements\n- R1: Only the manager is permitted.\n",
        "specs/SALE/LAWS.bend": (
            "import Base\nimport ../../app/policy.bend as Policy\n\nlaw manager_only:\n"
            "  for manager: Bool\n  {Policy.permit(manager) == manager : Bool}\n"),
        "proofs/SALE/PROOF.bend": (
            "import Base\nimport ../../specs/SALE/LAWS.bend as Laws\n\n"
            "def Laws.manager_only(manager):\n  {==}\n"),
    }
    for path, text in files.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    (root / "specs/SALE/bend.json").write_text(json.dumps({
        "version": 1, "item": "SALE", "entrypoint": "permit", "domain": "Boolean manager flag",
        "interface": "Bool -> Bool", "subject": "app/policy.bend", "sources": [],
        "proof": "proofs/SALE/PROOF.bend", "proof_helpers": [], "law_helpers": [], "glue": [],
        "laws": {"R1": ["manager_only"]}, "boundary_tests": {},
    }))
    return root


def check_policy(root, image):
    git = ["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=", "-c", "user.name=Fixture",
           "-c", "user.email=fixture@example.invalid", "-C", str(root)]
    for args in (["init", "-q"], ["add", "."], ["commit", "--allow-empty", "-qm", "Proof fixture"]):
        subprocess.run(git + args, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    revision = subprocess.check_output(git + ["rev-parse", "HEAD"],
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).decode().strip()
    m = load_manifest(root, "specs", "SALE")
    return check_bend(root, m, expected_approval=m.approval_digest(root), image=image, revision=revision)


@pytest.mark.parametrize(("change", "expected"), [
    ("valid", BendOutcome.KERNEL_ACCEPTED), ("wrong-implementation", BendOutcome.INVALID_OR_INCOMPLETE),
    ("hole", BendOutcome.INVALID_OR_INCOMPLETE), ("unfilled", BendOutcome.INVALID_OR_INCOMPLETE),
    ("missing-law-import", BendOutcome.INVALID_OR_INCOMPLETE), ("unsafe", BendOutcome.INVALID_OR_INCOMPLETE),
    ("undeclared-import", BendOutcome.INVALID_OR_INCOMPLETE), ("model-not-subject", BendOutcome.INVALID_OR_INCOMPLETE),
    ("foreign", BendOutcome.INVALID_OR_INCOMPLETE), ("startup-files", BendOutcome.KERNEL_ACCEPTED),
])
def test_real_kernel(policy, image, change, expected):
    root = policy
    proof = root / "proofs/SALE/PROOF.bend"
    subject = root / "app/policy.bend"
    laws = root / "specs/SALE/LAWS.bend"
    if change == "wrong-implementation":
        subject.write_text(subject.read_text().replace("  manager\n", "  False{}\n"))
    elif change == "hole":
        proof.write_text(proof.read_text().replace("{==}", "?TODO"))
    elif change == "unfilled":
        proof.write_text(proof.read_text().split("def Laws.")[0])
    elif change == "missing-law-import":
        proof.write_text("import Base\n")
    elif change == "unsafe":
        subject.write_text(subject.read_text().replace("def permit", "@unsafe def permit"))
    elif change == "undeclared-import":
        extra = root / "app/extra.bend"
        extra.write_text("import Base\n")
        proof.write_text("import ../../app/extra.bend as Extra\n" + proof.read_text())
    elif change == "model-not-subject":
        laws.write_text(laws.read_text().replace("Policy.permit(manager)", "manager"))
    elif change == "foreign":
        with subject.open("a") as f:
            f.write('\ndef external() -> IO(Unit):\n  import "./external.js"\n')
    elif change == "startup-files":
        (root / "bunfig.toml").write_text('preload = ["./unexpected.js"]\n')
        (root / "unexpected.js").write_text('throw Error("unexpected project preloader");\n')
        (root / ".env").write_text("BENDTT=/nonexistent-kernel\n")
    result = check_policy(root, image)
    assert result.evidence.outcome == expected, result.diagnostics
    assert result.evidence.accepted_laws == (("manager_only",) if expected == BendOutcome.KERNEL_ACCEPTED else ())


def test_missing_image_never_falls_back_to_installed_checker(policy, image):
    root = policy
    # A non-existent content ID with --pull=never measures unavailable tooling
    # without modifying the daemon or breaking a real installation.
    absent = "sha256:" + "0" * 64
    assert image != absent
    result = check_policy(root, absent)
    assert result.evidence.outcome == BendOutcome.UNAVAILABLE, result.diagnostics
    assert result.evidence.accepted_laws == ()
