"""One release-candidate check for enrolled items. The direct path never calls an agent or GitHub."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from ..adapters import backend_for_profile, qualification_backends
from ..pdd.bend import _git, check_bend
from ..pdd.bend_app_tests import PYTHON_IMAGE, run_application_tests
from ..pdd.bend_build import CPU_IMAGE, build_bend
from ..pdd.bend_evidence import BendOutcome
from ..pdd.bend_manifest import load_manifest, requires_bend
from . import bend_state
from .checkout_lease import checkout_lease
from .integrity import integrity_problems

_SHA = re.compile("[0-9a-f]{40}")


def test_image() -> str:
    image = os.environ.get("ONTOFACTORY_BEND_PYTHON_IMAGE", PYTHON_IMAGE)
    if not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise ValueError("the operator must pin the Python test image by immutable ID")
    return image


def head_commit(repo):
    sha = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if not _SHA.fullmatch(sha):
        raise ValueError("expected a full candidate commit")
    return sha


def base_commit(repo, config, head):
    override = os.environ.get("ONTOFACTORY_BEND_BASE")
    if override is not None:
        if not _SHA.fullmatch(override):
            raise ValueError("operator base must be an exact ancestor commit")
        base = _git(repo, "merge-base", head, override).decode().strip()
        if base != override:
            raise ValueError("operator base is not an ancestor of the candidate")
    else:
        name = config.project.default_branch
        if not re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_./-]*", name):
            raise ValueError("invalid default branch for Bend verification")
        base = _git(repo, "merge-base", head, "refs/heads/" + name).decode().strip()
    if not _SHA.fullmatch(base) or base == head:
        raise ValueError("Bend verification needs a distinct base commit; pin the original base for CI")
    return base


def content_digest(repo, revision, spec):
    specs_dir, item = spec.rsplit("/", 1)
    return bend_state.application_content_sha256(repo, item, revision=revision, specs_dir=specs_dir)


def require_clean(repo, spec, *, record_dir="factory-runs"):
    """Only untracked runner-owned output is ignored. Tracked inputs are read from HEAD, not disk edits."""
    data = _git(repo, "status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z")
    receipts = {spec + "/receipt.json", spec + "/receipt.md"}
    for rec in data.split(b"\0"):
        if not rec:
            continue
        status, name = rec[:2], rec[3:].decode("utf-8")
        if name in receipts:
            continue
        if status == b"??" and (name.startswith(record_dir.rstrip("/") + "/") or
                name.startswith((".ontofactory/cache/", ".hypothesis/", ".pytest_cache/"))
                or name == ".ontofactory/ontology.json"):
            continue
        raise ValueError(f"uncommitted Bend candidate input: {name}")


def _policy(repo, config, item, base, head):
    from . import check
    from .replay import Inputs
    from ..config import CHECK_RULES

    if problems := integrity_problems(repo, base):
        raise ValueError("test integrity: " + "; ".join(problems))
    with tempfile.TemporaryDirectory(prefix="ontofactory-native-rules-") as tmp:
        inputs = Inputs(repo, tmp)
        findings = check.run(inputs, base, head, item, "proof")
    rules = {r: {"mode": config.mode(r), "findings": findings[r]} for r in CHECK_RULES}
    for key, result in rules.items():
        if result["mode"] == "block" and result["findings"]:
            raise ValueError(f"static check {key}: {result['findings'][0]}")
    return rules


def entrypoint(manifest):
    # v1 pilot: one IO entry in addition to the pure subject. Multiple sources
    # must identify the entry rather than picking a program by directory order.
    paths = [p for p in manifest.candidate_files if p.endswith(".bend") and p != manifest.subject
             and not p.startswith("proofs/")]
    named = [p for p in paths if p.endswith("/main.bend") or p == "main.bend"]
    if len(named) == 1:
        return named[0]
    if len(paths) == 1:
        return paths[0]
    raise ValueError("Bend application needs one declared IO entry (main.bend)")


def selected_profile(repo):
    """Read the operator's checkout-bound selection, independent of the item currently draining the log."""
    selected = [(backend, os.environ[backend.profile_env]) for backend in qualification_backends()
                if backend.profile_env in os.environ]
    if not selected:
        return None
    if len(selected) != 1:
        raise ValueError("multiple application verification profiles configured")
    backend, path = selected[0]
    return backend.load_profile(Path(path), Path(repo))


def application_profile(repo, config, item):
    """Only a host-set path may authorize the service network; target commands are never executed."""
    profile = selected_profile(repo)
    if profile is None:
        if config.tests.command or config.tests.trusted_command or config.tests.reset_command:
            raise ValueError("Bend verification does not run checkout-configured host test commands")
        return None
    if profile.item != item or profile.app != config.project.app_package:
        raise ValueError("application profile does not match the selected item and application")
    return profile


def matches_profile(gate, profile):
    if profile is None:
        return gate.get("version") == 1 and "application_profile_sha256" not in gate
    backend = backend_for_profile(profile)
    return (
        gate.get("version") == 2
        and gate.get("application_backend") == backend.backend_id
        and gate.get("application_profile_sha256") == profile.sha256
        and gate.get("service_images") == backend.service_images()
    )


def _gates(repo, config, item, lease, approval, *, author=None, method="auto", no_trusted_run=False):
    from .runner import PddProver
    from .bend_workflow import check_and_repair

    lease.invalidate_application(approval)
    if method != "auto" or no_trusted_run:
        raise ValueError("Bend requires the independent kernel and all boundary tests; no overrides")
    m = load_manifest(repo, config.pdd.specs_dir, item)
    cards = PddProver(repo, card_approvers=config.approval.card_approvers).validate_cards(repo / m.spec)
    if cards:
        raise ValueError("Bend decision cards: " + "; ".join(cards))
    require_clean(repo, m.spec)
    image = test_image()
    profile = application_profile(repo, config, item)
    if author is None:
        rev = head_commit(repo)
        lease.begin_check(approval, revision=rev, snapshot_sha256=m.candidate_digest(repo),
                          toolchain_sha256=CPU_IMAGE[7:])
        check = check_bend(repo, m, revision=rev, expected_approval=approval.native_sha256, image=CPU_IMAGE)
        checkpoint = lease.finish_check(approval, check)
        if check.evidence.outcome != BendOutcome.KERNEL_ACCEPTED or not checkpoint.record_sha256:
            raise ValueError(f"Bend verification did not pass: {check.evidence.outcome.value}")
    else:
        runner, work_item = author
        check, checkpoint = check_and_repair(runner, work_item, lease)
    rev = checkpoint.revision
    base = base_commit(repo, config, rev)
    gate, _ = application_check(repo, config, m, approval, base, rev, check.evidence.to_bytes(), checkpoint.record_sha256, image,
                                **({"profile": profile} if profile is not None else {}))
    if not matches_profile(gate, application_profile(repo, config, item)):
        raise ValueError("application profile changed while checking the candidate")
    if base_commit(repo, config, rev) != base:
        raise ValueError("base changed while running Bend application tests")
    lease.record_application(approval, revision=rev, gate=gate)
    return gate


def application_check(repo, config, m, approval, base, rev, kernel, kernel_pin, image, *, profile=None):
    """Run the same build, policy, boundary, regression and before/after checks locally and at the remote head."""
    if head_commit(repo) != rev:
        raise ValueError("Bend candidate changed during proof")
    require_clean(repo, m.spec)
    rules = _policy(repo, config, m.item, base, rev)
    if profile is not None:
        original_checkout = profile.checkout
        backend = backend_for_profile(profile)
        if profile.item != m.item or profile.app != config.project.app_package or profile.base_commit != base:
            raise ValueError("application profile differs from verification context")
        # For a temporary authenticated CI checkout, verify both exact commits before rebinding
        # the in-memory location. Never persist this copy, or let a candidate choose its source policy.
        if repo.resolve() != profile.checkout:
            from dataclasses import replace
            if (application_profile(profile.checkout, config, m.item) != profile
                    or head_commit(profile.checkout) != rev
                    or base_commit(profile.checkout, config, rev) != base):
                raise ValueError("profiled CI inputs differ from the operator-bound candidate")
            profile = replace(profile, checkout=repo.resolve())
    built = build_bend(repo, m, revision=rev, evidence=kernel, host_record_sha256=kernel_pin,
                       expected_approval=approval.native_sha256, image=CPU_IMAGE,
                       entry=profile.entry if profile is not None else entrypoint(m),
                       **({"reviewed_profile": profile} if profile is not None else {}))
    if profile is None:
        results = run_application_tests(repo, m, revision=rev, base=base, artifact=built, python_image=image)
    else:
        results = backend.run_tests(repo, m, revision=rev, base=base, artifact=built, python_image=image, profile=profile,
                                   original_checkout=original_checkout)
    gate = dict(version=1, item=m.item, epoch=approval.epoch, revision=rev, base=base,
                content_sha256=content_digest(repo, rev, m.spec), approval_sha256=approval.native_sha256,
                spec_sha256=approval.spec_sha256, snapshot_sha256=built.binding.snapshot_sha256,
                toolchain_sha256=CPU_IMAGE[7:], python_image=image, entry=built.binding.entry,
                kernel_sha256=kernel_pin, binary_sha256=built.binding.binary_sha256,
                boundary=sorted(results.boundary), suite=results.suite, fail_to_pass=results.fail_to_pass, rules=rules)
    if profile is not None:
        gate.update(version=2, application_backend=backend.backend_id, application_profile_sha256=profile.sha256,
                    service_images=backend.service_images())
    require_clean(repo, m.spec)
    if head_commit(repo) != rev:
        raise ValueError("candidate changed while running Bend application tests")
    return gate, built


def direct_gate(repo, config, item, *, method="auto", no_trusted_run=False):
    with checkout_lease(repo):
        if not requires_bend(repo, config.pdd, item):
            raise ValueError("item is not enrolled for Bend")
        pins = bend_state.contract_pins(repo, item, config.pdd.specs_dir)
        with bend_state.item_lease(repo, item) as lease:
            approval = lease.approval(*pins)
            if not approval:
                raise ValueError("a matching reviewed Bend law approval is required")
            return _gates(repo, config, item, lease, approval, method=method, no_trusted_run=no_trusted_run)


def runner_gate(runner, item):
    from .bend_workflow import current_approval

    lease = runner._bend_lease
    approval = current_approval(runner, item, lease)
    if approval is None or approval.epoch != item.metrics.get("bend_epoch"):
        raise ValueError("law approval is missing or stale; return to decide")
    return _gates(runner.repo, runner.config, item.id, lease, approval, author=(runner, item))


def refresh_stage(runner, item, *, reset):
    """Reconcile the history file with protected evidence, even when verify was marked passed."""
    from .bend_receipt import _authenticated_on_lease
    from .bend_workflow import assert_current_issue

    lease = runner._bend_lease
    if not item.done("decide"):
        return "decide"
    if item.done("merge") and runner._git_proc("rev-parse", "--verify", "--quiet",
                                               f"refs/heads/factory/{item.id}").returncode:
        raise ValueError("the local receipt-bearing branch is missing after merge")
    runner._checkout(item)  # release correspondence is checked against the *remote* squash, not a local main
    try:
        pins = bend_state.contract_pins(runner.repo, item.id, runner.config.pdd.specs_dir)
        approval = lease.approval(*pins)
    except (ValueError, FileNotFoundError):
        approval = None
    stage = "decide"
    if approval and approval.epoch == item.metrics.get("bend_epoch"):
        stage = "verify"
        if not item.done("verify"):
            return stage
        assert_current_issue(runner, item)
        try:
            receipt = _authenticated_on_lease(runner.repo, runner.config, item.id, lease)
            head = head_commit(runner.repo)
            if (receipt and head == item.metrics.get("bend_receipt_commit")
                    and receipt["gate_sha256"] == item.metrics.get("bend_gate_sha256")
                    and lease.has_publication(receipt["gate_sha256"], head)):
                return None
        except (ValueError, OSError):
            pass
    if item.done("merge"):
        raise ValueError("merged Bend release no longer matches approved evidence; do not rewind delivery")
    if reset:
        runner._restart(item, stage)
        runner._save(item)
    return stage
