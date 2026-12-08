"""Inspect real policy, requirement, and proof modules from committed fixture bytes."""
import base64
import json

import pytest

from ontofactory.pdd.bend_evidence import BendOutcome
from test_verifier_integration import check_policy, image, policy


SUBJECT = "app/policy.bend"
LAWS = "specs/SALE/LAWS.bend"
PROOF = "proofs/SALE/PROOF.bend"
IMPORT_POLICY = "import ../../app/policy.bend as Policy\n"
MODEL = "import Base\n\ndef expected(manager: Bool) -> Bool:\n  manager\n"


def write(root, path, text):
    (root / path).write_text(text, encoding="utf-8", newline="\n")


def declare(root, **roles):
    path = "specs/SALE/bend.json"
    manifest = json.loads((root / path).read_bytes())
    write(root, path, json.dumps({**manifest, **roles}))


def check(root, image_id, *, rejection=None):
    if rejection is not None:
        # These are draft requirements. The inspector must explain the mismatch
        # before the kernel is ever asked to check an unfinished proof.
        proof = (root / PROOF).read_text(encoding="utf-8")
        write(root, PROOF, proof.replace("{==}", "?pending"))
    # check_policy commits this temporary repository before checking that revision.
    result = check_policy(root, image_id)
    actions = [r for r in json.loads(result.diagnostics) if "action" in r]
    if rejection is None:
        assert result.evidence.outcome == BendOutcome.KERNEL_ACCEPTED, actions
        assert result.evidence.accepted_laws == ("manager_only",)
        assert [r["action"] for r in actions] == ["inspect", "verdict"]
    else:
        assert result.evidence.outcome == BendOutcome.INVALID_OR_INCOMPLETE, actions
        assert not result.evidence.accepted_laws
        assert [r["action"] for r in actions] == ["inspect"], actions
        assert rejection in base64.b64decode(actions[0]["stderr"]).decode()


@pytest.mark.parametrize("owner", ["production", "requirements"])
def test_entrypoint_body_belongs_to_production(policy, image, owner):
    declaration = "law permit:\n  for manager: Bool\n  Bool\n"
    write(policy, "app/flags.bend", "import Base\n\ndef enabled(flag: Bool) -> Bool:\n  flag\n")
    declare(policy, sources=["app/flags.bend"])
    app = "import Base\nimport ./flags.bend as Flags\n\n" + declaration
    laws = (policy / LAWS).read_text(encoding="utf-8")
    if owner == "production":
        app += "\ndef permit(manager):\n  Flags.enabled(manager)\n"
    else:
        # A requirements example supplies a default, but the application is still only an interface.
        laws = laws.replace("\nlaw manager_only:", "\ndef Policy.permit(manager):\n  manager\n\nlaw manager_only:")
    write(policy, SUBJECT, app)
    write(policy, LAWS, laws)
    check(policy, image, rejection=None if owner == "production" else "not defined in its production closure")


@pytest.mark.parametrize("model_role", ["law_helpers", "proof_helpers"])
def test_requirement_dependencies_keep_their_approved_role(policy, image, model_role):
    approved = model_role == "law_helpers"
    model = ("specs" if approved else "proofs") + "/SALE/expected.bend"
    requirement = "specs/SALE/requirement.bend"
    model_import = "./expected.bend" if approved else "../../proofs/SALE/expected.bend"
    write(policy, model, MODEL)
    write(policy, requirement, "import Base\n" + IMPORT_POLICY + f"import {model_import} as Model\n\n"
          "def manager_rule(manager: Bool) -> Type:\n  {Policy.permit(manager) == Model.expected(manager) : Bool}\n")
    declare(policy, law_helpers=[requirement, model] if approved else [requirement],
            proof_helpers=[] if approved else [model])
    write(policy, LAWS, "import Base\nimport ./requirement.bend as Rules\n\n"
          "law manager_only:\n  for manager: Bool\n  Rules.manager_rule(manager)\n")
    check(policy, image, rejection=None if approved else "undeclared proof dependency")


@pytest.mark.parametrize("result_owner", ["Policy.permit", "Model.expected"])
def test_policy_in_premise_does_not_identify_the_result(policy, image, result_owner):
    model = "specs/SALE/expected.bend"
    write(policy, model, MODEL)
    declare(policy, law_helpers=[model])
    write(policy, LAWS, "import Base\n" + IMPORT_POLICY + "import ./expected.bend as Model\n\n"
          "law manager_only:\n  for manager: Bool\n  for -eligible: {Policy.permit(manager) == manager : Bool}\n"
          f"  {{{result_owner}(manager) == manager : Bool}}\n")
    write(policy, PROOF, "import Base\nimport ../../specs/SALE/LAWS.bend as Laws\n\n"
          "def Laws.manager_only(manager, eligible):\n  {==}\n")
    check(policy, image, rejection=None if result_owner == "Policy.permit" else "law result does not refer")
