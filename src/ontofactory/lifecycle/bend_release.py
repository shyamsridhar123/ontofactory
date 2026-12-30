"""Host-only reference and opt-in cold-site delivery; checkout commands never decide release."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from ..adapters import backend_for_id, backend_for_profile
from ..config import load_config
from ..pdd.bend import check_bend
from ..pdd.bend_app_snapshot import GitInputs
from ..pdd.bend_evidence import BendOutcome
from ..pdd.bend_manifest import _checked_path, enrolled_items, load_manifest
from .bend_deploy import require_reference_gate
from . import bend_gate as gates, bend_receipt as receipts, bend_state as state, bend_transport
from .bend_workflow import assert_current_issue
from .integrity import _commit


def _wire(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def tree_id(repo, revision):
    return _commit(state._read_git(repo, "rev-parse", _commit(revision) + "^{tree}").decode().strip())


def check_squash(repo, merged, base, expected_tree):
    parents = state._read_git(repo, "rev-list", "--parents", "-n", "1", _commit(merged)).decode().split()
    if parents != [merged, _commit(base)] or tree_id(repo, merged) != _commit(expected_tree):
        raise ValueError("squash merge does not have the CI-approved parent and exact candidate tree")


def guard_controls(repo, base, head):
    changed = state._read_git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
                              _commit(base), _commit(head), "--")
    for raw in changed.split(b"\0"):
        parts = raw.lower().split(b"/")
        if (parts[0] in {b".github", b".gitea", b".ontofactory", b".claude"}
                or parts[-1] in {b".gitmodules", b".gitattributes"}):
            raise ValueError("enrolled product cannot change delivery controls; review infrastructure separately")


def _glue_paths(repo, manifest, profile):
    raw = _checked_path(repo, manifest.spec + "/bend.json").read_bytes()
    if _sha(raw) != manifest.manifest_sha256:
        raise ValueError("delivery manifest changed since load")
    glue = json.loads(raw)["glue"]
    if profile is not None:
        backend_for_profile(profile).validate_glue(manifest, profile, glue)
    elif glue != ["bridge.py"] or manifest.entrypoint != "permit":
        raise ValueError("only the approved Python discount bridge/permit release interface is supported")
    return glue


def _check_ci_client_path(*checkouts):
    # The application cell sees a staged package, not the paths to either untrusted checkout.
    clients = ("git.exe", "docker.exe") if os.name == "nt" else ("git", "docker")
    for folder in map(Path, os.get_exec_path()):
        if folder.is_absolute() and any((folder / name).resolve().is_relative_to(root)
                                        for name in clients for root in checkouts):
            raise ValueError("Profile-bound CI host tools cannot come from an application checkout")


def require_binding(runner, policy):
    token = getattr(runner.github, "token", None)
    if (policy.repository != runner.config.project.github or policy.repository != runner.github.repo
            or policy.base_branch != runner.config.project.default_branch
            or not runner.config.project.github_app or not callable(token)
            or type(getattr(token, "app_id", None)) is not int or token.app_id != policy.app_id
            or getattr(token, "repo", None) != policy.repository):
        raise ValueError("Bend release requires the operator-selected repository, branch and factory GitHub App")


def require_private_pilot(gh, policy):
    """No implicit downgrade. The host policy digest binds the exception to this exact delivery."""
    pilot = getattr(policy, "private_pilot_repository_id", None)
    if pilot is None:
        return False
    if gh.bend_private_pilot(policy.base_branch, pilot) is not True:
        raise ValueError("private pilot requires the pinned private repository and a non-default branch")
    return True


class EnrollmentMismatch(ValueError):
    """The enrollment inventory was read successfully and disqualifies this delivery."""


def require_single_item(items, item):
    if items != {item}:
        raise EnrollmentMismatch(f"delivery requires exactly one enrolled Bend item ({item}); "
                                 f"found {', '.join(sorted(items)) or 'none'}; aggregate verification is not supported")


def require_single_enrollment(repo, config, item, candidate=None):
    # shortcut: delivery stays single-item until CI and release attest every enrolled obligation.
    items = enrolled_items(repo, load_config(repo).pdd)
    # Cached or remote declarations may add a reason to refuse, not grant current enrollment.
    items.update(set(config.pdd.bend_items) - {item})
    if candidate is not None:
        items.update(set(load_config(candidate).pdd.bend_items) - {item})
    require_single_item(items, item)


def _revoke_check(gh, policy, journal, save):
    ticket = journal.get("revoking") or journal.get("attempt")
    if not ticket:
        return
    if not policy or ticket["repository"] != policy.repository or ticket["app"] != policy.app_id:
        raise ValueError("the original repository and App must revoke their previous check before a new release")
    reset = reconcile_before_rewind(gh, policy, journal) or {}
    save(**(reset | dict(check=None, ci=None, review=None, attempt=None, revoking=ticket)))
    gh.finish_bend_check(ticket["head"], ticket["run"], ticket["app"], None)
    save(revoking=None)


def _withdrawn(journal):
    return "revoking" in journal and journal["revoking"] is None and not journal.get("check")


def _unmerged_pr(gh, policy, journal, *, publication=False):
    ctx = journal["context"]
    if journal.get("merged") or not policy or (policy.repository, policy.sha256) != (ctx["repository"], ctx["policy"]):
        return None
    view = gh.release_pr(journal["pr"])
    if (view["merged"] or view["number"] != journal["pr"] or view["base_repo"] != policy.repository
            or view["head_repo"] != policy.repository or view["base_ref"] != policy.base_branch
            or view["head_ref"] != "factory/" + ctx["item"]):
        return None
    previous = journal.get("publication_from") if publication else None
    if view["head_sha"] == ctx["head"] or (previous is not None and view["head_sha"] == previous):
        return view
    return None


def reconciled_rejection(gh, policy, journal):
    """A closed unmerged PR or a definite synchronous rejection can be abandoned. A timeout alone cannot."""
    intent = journal.get("intent")
    if not intent:
        return None
    view = _unmerged_pr(gh, policy, journal)
    if not view:
        return None
    if view["state"] == "closed":
        return {**journal, "intent": None, "review": None, "rejected": None, "pr": None, "pr_intent": False}
    if view["state"] == "open" and journal.get("rejected") == intent:
        return {**journal, "intent": None, "review": None, "rejected": None}
    return None


def reconcile_before_rewind(gh, policy, journal):
    """Only an authoritative nonmerge releases the CI and review reserved by a merge request."""
    if journal.get("intent"):
        if reset := reconciled_rejection(gh, policy, journal):
            return reset
        raise ValueError("cannot rewind across a merged or unresolved request; reconcile the pull request")


class Delivery:
    def __init__(self, runner, item, policy):
        require_binding(runner, policy)
        self.r, self.i, self.p = runner, item, policy
        self.repo, self.lease, self.gh = runner.repo, runner._bend_lease, runner.github
        self.receipt = receipts._authenticated_on_lease(self.repo, runner.config, item.id, self.lease)
        if not self.receipt:
            raise ValueError("no fresh authenticated Bend receipt")
        self.gate = self.receipt["gate"]
        self.head = gates.head_commit(self.repo)
        self.pin = self.receipt["gate_sha256"]
        if not self.lease.has_publication(self.pin, self.head):
            raise ValueError("current checkout is not the host-issued Bend receipt commit")
        self.base, self.branch = self.gate["base"], "factory/" + item.id
        self.context = dict(version=1, repository=policy.repository, item=item.id, head=self.head,
                            base=self.base, policy=policy.sha256, gate=self.pin, factory=runner.commit)
        self.journal = self.lease.delivery_checkpoint()

    def save(self, *, blobs=(), **fields):
        self.journal = {**self.journal, **fields}
        self.lease.save_delivery(self.journal, blobs=blobs)
        # A display copy for metrics; every authorization above/below reads the protected journal instead.
        self.i.metrics["bend_delivery"] = {"receipt_head": self.head, "gate_sha256": self.pin,
            "binary_sha256": self.gate["binary_sha256"],
            "branch_policy": ("private-pilot" if getattr(self.p, "private_pilot_repository_id", None) is not None
                              else "github-protected"),
            **{k: self.journal[k] for k in ("pr", "ci", "check", "review", "merged", "release", "smoked",
                                             "site_checkpoint", "site_witnesses", "site_rollback", "rollback_witnesses")
               if self.journal.get(k) is not None}}

    def active(self):
        self.enrollment()
        if self.journal.get("context") != self.context:
            raise ValueError("release policy, factory or candidate changed; start a new checked delivery")
        number = self.journal.get("pr")
        if type(number) is not int or number <= 0:
            raise ValueError("no protected pull request identity")
        return number

    def enrollment(self, candidate=None):
        try:
            require_single_enrollment(self.repo, self.r.config, self.i.id, candidate)
        except (ValueError, OSError):
            self.revoke_check()
            raise

    def profile(self, item):
        profile = gates.application_profile(self.repo, self.r.config, item)
        if not gates.matches_profile(self.gate, profile):
            raise ValueError("current operator application profile differs from the authenticated gate")
        return profile

    def view(self, *, merged=None):
        number = self.active()
        require_private_pilot(self.gh, self.p)
        view = self.gh.release_pr(number)
        if (view["number"] != number or view["head_repo"] != self.p.repository or view["base_repo"] != self.p.repository
                or view["head_ref"] != self.branch or view["base_ref"] != self.p.base_branch
                or view["head_sha"] != self.head):
            raise ValueError("release pull request no longer matches the recorded repository, branches and head")
        if merged is not None and view["merged"] is not merged:
            raise ValueError("unexpected pull request merge state")
        if not view["merged"] and (view["state"] != "open" or view["base_sha"] != self.base
                                   or self.gh.branch_head(self.p.base_branch) != self.base):
            raise ValueError("PR is closed or the base changed; refresh the candidate on the current base")
        return view

    def pr(self):
        self.enrollment()
        if self.journal.get("merged") or self.journal.get("intent"):
            raise ValueError("cannot reopen publication during or after a protected merge")
        self.require_branch_policy()
        if self.gh.branch_head(self.p.base_branch) != self.base:
            raise ValueError("default branch moved before publication")
        m = load_manifest(self.repo, self.r.config.pdd.specs_dir, self.i.id)
        profile = self.profile(m.item)
        if getattr(self.p, "site_baseline_sha256", None) is not None:
            self._site().ready()
        _glue_paths(self.repo, m, profile)
        guard_controls(self.repo, self.base, self.head)
        self.revoke_check()
        if self.journal.get("context") != self.context:
            if self.journal.get("intent") or self.journal.get("merged"):
                raise ValueError("previous merge attempt needs reconciliation, not a replacement release")
            if self.journal.get("publication_from"):
                raise ValueError("restore the pending receipt or reconcile its publication before replacing it")
            previous = self.journal.get("context", {})
            old = self.journal.get("pr") if previous.get("repository") == self.p.repository else None
            keep_withdrawal = old is not None and _withdrawn(self.journal)
            if keep_withdrawal and (previous["item"], previous["policy"]) != (self.i.id, self.p.sha256):
                raise ValueError("reconcile the original PR before changing its release binding")
            self.journal = {"context": self.context, "pr": old}
            if keep_withdrawal:
                self.journal["revoking"] = None  # same PR; a replacement receipt is not a new CI attempt
                if previous["head"] != self.head:
                    self.journal["publication_from"] = _commit(previous["head"])
            self.save()
        if profile is not None:
            # A qualification profile is not permission to publish the app. Inspect an operator-opened PR only.
            number = self.gh.find_release_pr(self.branch, self.p.base_branch)
            if number is None:
                return "waiting", "Profile-bound CI requires an operator-published same-repository PR for the exact receipt head"
            if self.journal.get("pr") not in (None, number):
                raise ValueError("Profile-bound CI pull request differs from the protected PR identity")
            self.journal = {**self.journal, "pr": number}
            self.view(merged=False)
            self.save(pr=number, publication_from=None)
            self.i.pr_url = f"https://github.com/{self.p.repository}/pull/{number}"
            return "passed", f"confirmed existing PR {number} for Profile-bound CI; no publication by the factory"
        self._push_receipt()
        body = self.r._pr_body(self.i, receipts._encoded(self.receipt)["receipt.md"].decode())
        if self.journal.get("pr"):
            self.view(merged=False)
            self.gh.pr_edit(self.active(), body)
            if self.journal.get("publication_from"):
                self.save(publication_from=None)
        else:
            number = self.gh.find_release_pr(self.branch, self.p.base_branch) if self.journal.get("pr_intent") else None
            if number is None:
                self.save(pr_intent=True)
                url = self.gh.pr_create(self.branch, self.p.base_branch, f"{self.i.id}: {self.i.title}", body)
                pattern = rf"https://github\.com/{re.escape(self.p.repository)}/pull/([1-9][0-9]*)"
                match = re.fullmatch(pattern, url)
                if not match:
                    raise ValueError("unexpected created pull request URL")
                number = int(match[1])
            self.save(pr=number)
            self.view(merged=False)
        self.i.pr_url = f"https://github.com/{self.p.repository}/pull/{self.active()}"
        self.r._log(self.i, "push", head=self.head, pr=self.active())
        return "passed", f"published verified receipt {self.head[:12]} to {self.i.pr_url}"

    def _push_receipt(self):
        previous = self.journal.get("publication_from")
        if previous is None:
            bend_transport.push_head(self.repo, self.p, self.gh, self.branch, self.head)
            return
        view = _unmerged_pr(self.gh, self.p, self.journal, publication=True)
        if not view or view["state"] != "open" or view["base_sha"] != self.base:
            raise ValueError("cannot replace the receipt head; reconcile the pull request")
        if view["head_sha"] != self.head:
            bend_transport.push_head(self.repo, self.p, self.gh, self.branch, self.head, expected_head=previous)

    def require_branch_policy(self):
        if self.p.base_branch == self.branch:
            raise ValueError("the release base must differ from the factory item branch")
        if require_private_pilot(self.gh, self.p):
            return
        if self.gh.bend_branch_protected(self.p.base_branch, self.p.app_id) is not True:
            raise ValueError("server-side protection must require fresh human reviews and the trusted Bend App check")

    def revoke_check(self):
        _revoke_check(self.gh, self.p, self.journal, self.save)

    def ci(self):
        if self.journal.get("intent"):
            raise ValueError("cannot replace CI during a merge attempt")
        # A failed retry must not leave the old check, reviewer or artifact active.
        number = self.active()
        run = None
        try:
            self.revoke_check()
            self.view(merged=False)
            if getattr(self.p, "site_baseline_sha256", None) is not None:
                self._site().ready()
            run = self.gh.start_bend_check(self.head, self.p.app_id)
            # Keep the confirmed withdrawal recoverable until replacement CI actually starts.
            self.journal = {"context": self.context, "pr": number}
            self.save(attempt={"repository": self.p.repository, "head": self.head, "run": run, "app": self.p.app_id})
            with bend_transport.remote_checkout(self.repo, self.p, self.gh, self.branch, self.head, self.base) as clean:
                self.enrollment(clean)
                m = load_manifest(clean, self.r.config.pdd.specs_dir, self.i.id)
                profile = self.profile(m.item)
                glue_paths = _glue_paths(clean, m, profile)
                if profile is not None:
                    _check_ci_client_path(profile.checkout, clean)
                guard_controls(clean, self.base, self.head)
                for path, data in receipts._encoded(self.receipt).items():
                    if not receipts._matches(clean / m.spec / path, data):
                        raise ValueError("remote receipt differs from the issued receipt")
                pins = state.contract_pins(clean, self.i.id, self.r.config.pdd.specs_dir)
                approval = self.lease.approval(*pins)
                if (not approval or approval.epoch != self.gate["epoch"] or
                        gates.content_digest(clean, self.head, m.spec) != self.gate["content_sha256"]):
                    raise ValueError("independent CI does not match the approved remote inputs")
                check = check_bend(clean, m, revision=self.head, expected_approval=approval.native_sha256, image=gates.CPU_IMAGE)
                if check.evidence.outcome != BendOutcome.KERNEL_ACCEPTED:
                    raise ValueError(f"independent CI kernel did not accept: {check.evidence.outcome.value}")
                kernel = check.evidence.to_bytes()
                fresh, built = gates.application_check(clean, self.r.config, m, approval, self.base, self.head,
                                                      kernel, _sha(kernel), gates.test_image(), profile=profile)
                if fresh != {**self.gate, "revision": self.head, "kernel_sha256": _sha(kernel)}:
                    raise ValueError("independent CI differs from accepted product, executable, tools or tests")
                git = GitInputs(clean, clean.parent, time.monotonic() + (600 if profile else 60))
                tree = git.tree(self.head)
                ci = dict(context=self.context, pr=self.active(), tree=tree_id(clean, self.head), gate=fresh,
                          diagnostics=check.evidence.diagnostics_sha256)
                if profile is None:
                    files = {p: git.blob(tree, p) for p in glue_paths}
                else:
                    backend = backend_for_profile(profile)
                    self.profile(m.item)  # Do not start another site after the qualification profile is withdrawn.
                    files, ci[backend.package_record_key] = backend.recheck_package(
                        git, tree, profile, glue_paths, built.binary, fresh["binary_sha256"])
                ci["glue"] = {p: _sha(files[p]) for p in glue_paths}
            self.view(merged=False)
            self.profile(m.item)
            payload = _wire(ci)
            pin = _sha(payload)
            blobs = [("ci-gate", pin, payload), ("kernel", _sha(kernel), kernel),
                     ("diagnostics", ci["diagnostics"], check.diagnostics),
                     ("release-file", fresh["binary_sha256"], built.binary),
                     *(("release-file", _sha(b), b) for b in files.values())]
            self.save(blobs=blobs, ci=pin)
            self.gh.finish_bend_check(self.head, run, self.p.app_id, pin)
            self.save(check=run)
            self.checked()
        except Exception:
            try:
                if run is not None:
                    self.revoke_check()
            finally:
                self.r._log(self.i, "ci", head=self.head, passed=False)
            raise
        self.r._log(self.i, "ci", head=self.head, passed=True)
        detail = "; disposable Bench witness passed" if profile is not None else ""
        return "passed", f"independent kernel + {fresh['suite']}; App check {run}, ELF {fresh['binary_sha256']}{detail}"

    def checked(self):
        from ..pdd.bend_report import make_receipt
        pin, run = self.journal.get("ci"), self.journal.get("check")
        if type(run) is not int or run < 1:
            raise ValueError("no completed independent CI run")
        ci = json.loads(self.lease.release_blob("ci-gate", pin))
        if (ci["context"] != self.context or ci["pr"] != self.active() or ci["gate"]["revision"] != self.head
                or any(ci["gate"][k] != v for k, v in self.gate.items() if k not in {"kernel_sha256", "revision"})):
            raise ValueError("protected CI identity does not match the current release")
        kernel = self.lease.release_blob("kernel", ci["gate"]["kernel_sha256"])
        manifest = load_manifest(self.repo, self.r.config.pdd.specs_dir, self.i.id)
        profile = self.profile(manifest.item)
        if profile is not None:
            index = ci.get(backend_for_profile(profile).package_record_key)
            if _sha(_wire(index)) != profile.head_runtime_sha256:
                raise ValueError("protected CI package does not match the current application profile")
        evidence = make_receipt(manifest, ci["gate"], kernel, _sha(_wire(ci["gate"])))
        if evidence["kernel"]["diagnostics_sha256"] != ci["diagnostics"]:
            raise ValueError("missing matching independent kernel evidence")
        events = json.loads(self.lease.release_blob("diagnostics", ci["diagnostics"]))
        if not isinstance(events, list) or not events or events[0] != {"commit": self.head}:
            raise ValueError("the independent CI kernel checked a different Git commit")
        if not self.gh.bend_check_matches(self.head, run, self.p.app_id, pin):
            raise ValueError("current App check does not attest this exact head, CI evidence and toolchain")
        return ci

    def current_review(self):
        review = self.gh.release_review(self.active(), self.head, reviewers=self.p.reviewers)
        if review and (review["commit"] != self.head or review["user_id"] not in self.p.reviewers):
            raise ValueError("review does not match the enrolled release")
        if self.journal.get("review") != review:
            self.save(review=review)
            if review:
                self.r._log(self.i, "human", action="approval", approver_kind="person", active_minutes=0,
                            by=review["login"], review_id=review["id"], head=self.head)
        return review

    def _site(self):
        policy = getattr(self, "p", None)
        if getattr(policy, "site_baseline_sha256", None) is None:
            require_reference_gate(self.gate)
            return None
        if not policy.private_pilot_repository_id or self.gate.get("version") != 2:
            raise ValueError("cold-site policy requires a private pilot with profile-bound CI")
        profile = self.profile(self.i.id)
        if profile is None:
            raise ValueError("missing authorized application profile")
        return backend_for_profile(profile).site_delivery().ColdSite(self, profile)

    def recheck_authority(self):
        from ..config import bend_release_policy
        if bend_release_policy(self.repo) != self.p or gates.refresh_stage(self.r, self.i, reset=False):
            raise ValueError("site authorization or verification changed")
        assert_current_issue(self.r, self.i)

    def recheck_site(self, merged):
        """A cold start can take minutes. Re-read authority before selecting its result."""
        self.recheck_authority()
        if self.merged()[0] != merged:
            raise ValueError("site merge changed during activation")

    def approve(self):
        site = self._site()
        self.view(merged=False)
        ci = self.checked()
        if site:
            site.ready(ci)
        review = self.current_review()
        if not review:
            return "waiting", f"awaiting an allowlisted human review of {self.head[:12]} on {self.i.pr_url}"
        return "passed", f"current-head review {review['id']} by {review['login']}"

    def merge(self):
        from ..engine.github import GhMergeRejected

        site = self._site()
        if self.journal.get("rejected"):
            reset = reconciled_rejection(self.gh, self.p, self.journal)
            if not reset:
                raise ValueError("the explicitly rejected merge has a conflicting remote outcome; operator reconciliation required")
            self.journal = reset
            self.save()
        view = self.view()
        ci = self.checked()
        if not view["merged"]:
            if self.journal.get("intent"):
                return "waiting", "merge response is uncertain; reconcile the PR, or close it unmerged before restarting"
            self.require_branch_policy()
            if site:
                site.ready(ci)
            review = self.current_review()
            if not review:
                self.save(intent=None)
                return "waiting", f"current-head review is missing or dismissed on {self.i.pr_url}"
            if site:
                self.recheck_authority()
            number = self.view(merged=False)["number"]
            # Review lookup may span several pages. Do not reserve a superseded App run.
            self.checked()
            self.save(intent={"review": review["id"], "check": self.journal["check"], "ci": self.journal["ci"]})
            try:
                require_single_enrollment(self.repo, self.r.config, self.i.id)
            except (ValueError, OSError):
                # No request was sent. Persist the cancellation together with the revocation ticket.
                self.journal["intent"] = None
                self.revoke_check()
                raise
            try:
                self.gh.merge_bend_pr(number, self.head)
            except GhMergeRejected:
                self.save(rejected=self.journal["intent"])
                if reset := reconciled_rejection(self.gh, self.p, self.journal):
                    self.journal = reset
                    self.save()
                raise
            view = self.view()
            if not view["merged"]:
                return "waiting", "GitHub has not completed the head-pinned squash merge"
        expected = {"review": (self.journal.get("review") or {}).get("id"), "check": self.journal["check"], "ci": self.journal["ci"]}
        if not expected["review"] or self.journal.get("intent") != expected:
            raise ValueError("remote merge has no matching host-authorized review and CI intent")
        merged = _commit(view["merge_sha"])
        self.verify_merged(merged, ci)
        self.save(merged=merged)
        return "passed", f"squash {merged[:12]} has the exact CI-tested tree for receipt {self.head[:12]}"

    def verify_merged(self, merged, ci):
        granted = self.journal["review"]
        still = self.gh.release_review(self.active(), self.head, reviewers=self.p.reviewers, merged_review=granted["id"])
        if not still or (still["id"], still["user_id"], still["commit"]) != (granted["id"], granted["user_id"], self.head):
            raise ValueError("the review reserved before merge no longer confirms that exact merged candidate")
        if self.gh.branch_head(self.p.base_branch) != merged:
            raise ValueError("default branch moved; refusing to deploy a different main")
        with bend_transport.remote_checkout(self.repo, self.p, self.gh, self.p.base_branch, merged) as source:
            check_squash(source, merged, self.base, ci["tree"])

    def merged(self):
        view, ci = self.view(merged=True), self.checked()
        sha = self.journal.get("merged")
        if not sha or view["merge_sha"] != sha:
            raise ValueError("no matching protected squash merge")
        self.verify_merged(sha, ci)
        return sha, ci

    def deploy(self):
        from . import bend_deploy
        site = self._site()
        merged, ci = self.merged()
        if site:
            return site.deploy(merged, ci)
        args = dict(repository=self.p.repository, item=self.i.id,
                    merge_sha=merged, receipt_head=self.head, gate_sha256=self.pin, ci_sha256=self.journal["ci"],
                    python_image=ci["gate"]["python_image"], binary_sha256=ci["gate"]["binary_sha256"],
                    binary=self.lease.release_blob("release-file", ci["gate"]["binary_sha256"]),
                    glue={p: self.lease.release_blob("release-file", pin) for p, pin in ci["glue"].items()})
        release = bend_deploy.release_id_for(**args)
        activation = {"id": release, "destination": str(self.p.destination)}
        if self.journal.get("activation") not in (None, activation):
            raise ValueError("release differs from the previously reserved deployment")
        self.save(activation=activation)
        status = bend_deploy.release_status(self.p.destination, release)
        if status is None:
            require_private_pilot(self.gh, self.p)
            if bend_deploy.deploy(self.p.destination, **args) != release:
                raise ValueError("activated artifact differs from the protected deployment intent")
        elif status not in {"pending", "passed"}:
            raise ValueError("this deployment has already failed or been rolled back")
        if bend_deploy.active_release(self.p.destination) != release:
            raise ValueError("deployment is no longer the active artifact")
        if self.gh.branch_head(self.p.base_branch) != merged:
            raise ValueError("default branch moved during activation; refusing the provisional release")
        self.save(release=release)
        return "passed", f"activated exact CI artifact {release} at operator sandbox; smoke pending"

    def smoke(self):
        from . import bend_deploy
        site = self._site()
        if site:
            return site.smoke(*self.merged())
        release = self.journal.get("release")
        if not release:
            raise ValueError("no protected deployment to smoke")
        self.merged()
        if bend_deploy.release_status(self.p.destination, release) == "passed":
            if bend_deploy.active_release(self.p.destination) != release:
                raise ValueError("cannot resume smoke on a superseded release")
            evidence = f"confirmed previously observed successful smoke for {release}"
        else:
            if bend_deploy.smoke(self.p.destination, release, repo=self.repo) != release:
                raise ValueError("smoke result does not name this activation")
            evidence = f"deployed Python bridge and CI executable passed discount smoke for {release}"
        self.save(smoked=release)
        return "passed", evidence


def abort_pending(lease):
    """Only undo this job's own still-pending activation. A completed or unrelated release is never rolled back here."""
    from . import bend_deploy
    j = lease.delivery_checkpoint()
    activation = j.get("activation")
    if activation and not j.get("smoked"):
        dest, rid = Path(activation["destination"]), activation["id"]
        if "backend" in activation:
            backend_for_id(activation["backend"]).site_delivery().abort_if_pending(lease._repo, dest, rid)
            return
        bend_deploy.abort_if_pending(dest, rid, reason="Bend release prerequisites no longer hold")


def revoke_ticket(runner, policy, lease, journal):
    if policy:
        require_binding(runner, policy)

    def save(**fields):
        journal.update(fields)
        lease.save_delivery(journal)

    _revoke_check(runner.github, policy, journal, save)


def profile_on_resume(runner, journal):
    """Do not leave a pre-merge check green if its qualification profile no longer applies."""
    if not journal.get("attempt") or journal.get("merged"):
        return gates.selected_profile(runner.repo)
    lease = runner._bend_lease
    try:
        profile = gates.selected_profile(runner.repo)
        provenance = lease.provenance(journal["context"].get("gate"))
        if not provenance or not gates.matches_profile(provenance[0], profile):
            raise ValueError("application profile no longer matches the outstanding Bend check")
        return profile
    except (ValueError, OSError):
        revoke_ticket(runner, runner._bend_transport_policy, lease, journal)
        raise


def check_delivery_enrollment(runner, item_id, journal):
    lease, policy = runner._bend_lease, runner._bend_transport_policy
    if journal.get("revoking") and not journal.get("merged"):
        runner._factory_commit()
        revoke_ticket(runner, policy, lease, journal)
    try:
        require_single_enrollment(runner.repo, runner.config, item_id)
    except EnrollmentMismatch:
        if journal.get("attempt") and not journal.get("merged"):
            revoke_ticket(runner, policy, lease, journal)
        raise


def audit_progress(runner, item):
    """Reconcile the candidate and outstanding App check before issue freshness can stop resume."""
    was_verified = item.done("verify")
    checks_out_candidate = item.done("decide")
    stale = gates.refresh_stage(runner, item, reset=True)
    journal = runner._bend_lease.delivery_checkpoint()
    if checks_out_candidate and journal.get("attempt") and not journal.get("merged"):
        # The candidate checkout happened after _ready's trust check and can lead to withdrawal below.
        runner._factory_commit()
    completed = any(item.done(s) for s in ("pr", "ci", "approve", "merge", "deploy", "smoke"))
    if completed or journal.get("attempt") or journal.get("revoking"):
        check_delivery_enrollment(runner, item.id, journal)  # refresh may have checked out another branch
    if journal.get("attempt") and not journal.get("merged") and not item.done("verify"):
        revoke_ticket(runner, runner._bend_transport_policy, runner._bend_lease, journal)
    if was_verified and stale != "decide":
        assert_current_issue(runner, item)
    if completed:
        context = journal.get("context", {})
        if (context.get("head") != item.metrics.get("bend_receipt_commit")
                or context.get("gate") != item.metrics.get("bend_gate_sha256")):
            raise ValueError("delivery history belongs to a different candidate")
    # GitHub confirmed withdrawal. The PR may have closed even if verification already rewound.
    if _withdrawn(journal) and not journal.get("intent") and not journal.get("merged") and not item.done("merge"):
        if journal.get("pr"):
            view = _unmerged_pr(runner.github, runner._bend_transport_policy, journal, publication=True)
            # Closing the PR during an uncertain push cannot authorize recreating its branch.
            if view and view["state"] == "closed" and not journal.get("publication_from"):
                journal.update(pr=None, pr_intent=False, publication_from=None)
                runner._bend_lease.save_delivery(journal)
            elif not view or view["state"] != "open":
                raise ValueError("cannot restart CI after withdrawal; reconcile the pull request")
        stage = "ci" if journal.get("pr") and not journal.get("publication_from") else "pr"
        if item.done(stage):
            runner._restart(item, stage)
            item.metrics.pop("bend_delivery", None)
            if stage == "pr":
                item.pr_url = None
            runner._save(item)
    for stage, key in (("pr", "pr"), ("ci", "check"), ("merge", "merged"), ("deploy", "release"), ("smoke", "smoked")):
        if item.done(stage) and (not journal.get(key) or item.stage(stage).status != "passed"):
            raise ValueError(f"{stage} has no matching protected Bend release checkpoint")
    if item.done("approve") and not journal.get("review") and not item.done("merge"):
        runner._restart(item, "approve")
    if item.done("smoke"):
        from . import bend_deploy
        activation = journal.get("activation")
        if not activation or journal["smoked"] != activation["id"]:
            raise ValueError("no matching confirmed smoke result at the deployment destination")
        dest = Path(activation["destination"])
        if "backend" in activation:
            backend = backend_for_id(activation["backend"]).site_delivery()
            status = backend.release_status(runner.repo, dest, journal["smoked"],
                                            journal["site_checkpoint"], journal["site_witnesses"])
        else:
            status = bend_deploy.release_status(dest, journal["smoked"])
        if status != "passed":
            raise ValueError("no matching confirmed smoke result at the deployment destination")


def run_stage(runner, item, name):
    try:
        stale = gates.refresh_stage(runner, item, reset=False)
        if stale:
            if name in {"deploy", "smoke"} and item.done("merge"):
                abort_pending(runner._bend_lease)
            return "waiting", f"missing fresh Bend {stale} evidence"
        assert_current_issue(runner, item)
        from ..config import bend_release_policy
        policy = bend_release_policy(runner.repo)
        if not policy:
            if name in {"deploy", "smoke"}:
                abort_pending(runner._bend_lease)
            return "waiting", "Bend candidate verified; no operator-authorized release sandbox"
        return getattr(Delivery(runner, item, policy), name)()
    except Exception:
        if name in {"deploy", "smoke"}:
            abort_pending(runner._bend_lease)
        raise
