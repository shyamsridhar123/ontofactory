"""Real kernel, Git transfer, isolated application checks and deployment. The GitHub service and writer are scripted."""
import json
import sqlite3
from contextlib import closing

import pytest

from ontofactory import config as factory_config
from ontofactory.lifecycle import bend_deploy, bend_state, bend_transport
from ontofactory.lifecycle.model import STAGES
from test_authoring_loop import GitHub, authored_case, git


class LocalHub(GitHub):
    repo = "test/store"

    class Token:
        app_id, repo = 57, "test/store"
        def __call__(self):
            raise AssertionError("a local release test must never request credentials")

    def __init__(self, remote):
        super().__init__()
        self.remote, self.review, self.check, self.merged = remote, None, None, None
        self.check_current = True
        self.started, self.conclusions = 0, []
        self.move_on_ci = True
        self.merges = 0
        self.created = 0
        self.protected = True
        self.lose_pr_reply = True
        self.reject_base_once = True
        self.lose_merge_reply = False
        self.token = self.Token()

    def branch_head(self, branch):
        return git(self.remote, "rev-parse", "refs/heads/" + branch).decode().strip()

    def bend_branch_protected(self, branch, app_id):
        return self.protected and branch == "main" and app_id == 57

    def pr_create(self, head, base, title, body):
        assert head == "factory/SALE" and base == "main" and "unapproved_limit" in body
        self.head = self.branch_head(head)
        self.created += 1
        if self.lose_pr_reply:
            raise TimeoutError("pull request created; reply lost")
        return "https://github.com/test/store/pull/42"

    def find_release_pr(self, head_ref, base_ref):
        assert self.created == 1 and head_ref == "factory/SALE" and base_ref == "main"
        return 42

    def release_pr(self, ref):
        assert ref == 42
        return dict(number=42, state="closed" if self.merged else "open", merged=bool(self.merged),
                    merge_sha=self.merged, head_ref="factory/SALE", base_ref="main",
                    head_sha=self.branch_head("factory/SALE"), base_sha=self.branch_head("main"),
                    head_repo=self.repo, base_repo=self.repo, author_id=72)

    def release_review(self, ref, head, *, reviewers, merged_review=None):
        assert ref == 42 and head == self.head and 11 in reviewers
        if merged_review is not None:
            assert self.merged
            return self.review if self.review and self.review["id"] == merged_review else None
        return self.review

    def start_bend_check(self, head, app_id):
        assert head == self.branch_head("factory/SALE")
        self.started += 1
        run = 420 + self.started
        self.check = head, run, app_id, None
        if self.move_on_ci:
            git(self.remote, "update-ref", "refs/heads/factory/SALE", self.branch_head("main"), head)
            self.move_on_ci = False
        return run

    def finish_bend_check(self, head, run_id, app_id, ci_sha256):
        assert self.check[:3] == (head, run_id, app_id)
        self.check = head, run_id, app_id, ci_sha256
        self.conclusions.append("success" if ci_sha256 else "failure")

    def bend_check_matches(self, head, run_id, app_id, ci_sha256):
        return self.check_current and self.check == (head, run_id, app_id, ci_sha256)

    def merge_bend_pr(self, ref, match_head_commit):
        from ontofactory.engine.github import GhMergeRejected
        assert self.review and ref == 42
        assert match_head_commit == self.branch_head("factory/SALE")
        parent = self.branch_head("main")
        if self.reject_base_once:
            self.reject_base_once = False
            advanced = git(self.remote, "-c", "user.name=Sandbox", "-c", "user.email=sandbox@example.invalid",
                           "commit-tree", parent + "^{tree}", "-p", parent, "-m", "Concurrent base").decode().strip()
            git(self.remote, "update-ref", "refs/heads/main", advanced, parent)
            raise GhMergeRejected("scripted HTTP 409: merge refused")
        merged = git(self.remote, "-c", "user.name=Sandbox", "-c", "user.email=sandbox@example.invalid",
                     "commit-tree", match_head_commit + "^{tree}", "-p", parent, "-m", "Local server squash").decode().strip()
        git(self.remote, "update-ref", "refs/heads/main", merged, parent)
        self.merged, self.merges = merged, self.merges + 1
        if self.lose_merge_reply:
            raise TimeoutError("local server merged; response lost")


def test_actual_release_round_waits_for_the_review_and_deploys_the_ci_bytes(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    hub = LocalHub(origin)
    repo, config, _, _, _, _, _, ledger, runner = authored_case(tmp_path, monkeypatch, github=hub)
    # Configure the real policy parser with an isolated, private operator file, not target-repo TOML.
    dest, settings = tmp_path / "deployment", tmp_path / "private"
    dest.mkdir(mode=0o700)
    settings.mkdir(mode=0o700)
    path = settings / "bend-release.json"
    path.write_text(json.dumps(dict(checkout=str(repo.resolve()), repository="test/store", base_branch="main",
                                    reviewers=[11], app_id=57, destination=str(dest.resolve()))))
    path.chmod(0o600)
    monkeypatch.setattr(factory_config, "BEND_RELEASE_POLICY", path)
    monkeypatch.setattr(bend_transport, "_origin", lambda p: (str(origin), "file"))
    config.project.github_app = True
    config.ci.command = config.deploy.command = "unused-candidate-command"
    item = runner().run("SALE")
    assert item.stage("pr").status == "failed" and hub.created == 1 and hub.check is None
    item = runner().run("SALE")
    assert item.stage("ci").status == "failed" and hub.conclusions == ["failure"] and not item.stage("approve")
    git(origin, "update-ref", "refs/heads/factory/SALE", hub.head, hub.branch_head("main"))
    item = runner().run("SALE")
    assert item.done("ci") and item.stage("approve").status == "waiting", item.stages
    assert hub.conclusions == ["failure", "success"] and hub.started == 2
    assert hub.created == 1 and hub.check is not None and not hub.merges and bend_deploy.active_release(dest) is None
    hub.review = {"id": 987, "user_id": 11, "login": "fixture-reviewer", "commit": hub.head}
    hub.check_current = False
    item = runner().run("SALE")
    assert item.stage("approve").status == "failed" and not item.stage("merge"), item.stages
    hub.check_current = True
    item = runner().run("SALE", stop_after="approve")
    assert item.done("approve") and not item.stage("merge"), item.stages
    hub.protected = False
    item = runner().run("SALE")
    assert item.stage("merge").status == "failed" and not hub.merges
    hub.protected = True
    hub.review = None
    item = runner().run("SALE")
    assert item.stage("merge").status == "waiting" and not hub.merges
    hub.review = {"id": 1001, "user_id": 11, "login": "fixture-reviewer", "commit": hub.head}
    original_base = hub.branch_head("main")
    item = runner().run("SALE")
    assert item.stage("merge").status == "failed" and hub.branch_head("main") != original_base and hub.merges == 0
    item = runner().run("SALE", restart_from="ci")
    assert item.stage("ci").status == "failed" and hub.conclusions[-1] == "failure"  # old check revoked despite stale base
    # Restore the disposable bare fixture for the remaining controls. No real repository is rewound.
    git(origin, "update-ref", "refs/heads/main", original_base, hub.branch_head("main"))
    hub.lose_merge_reply = True
    item = runner().run("SALE")
    assert item.stage("merge").status == "failed" and hub.merges == 1 and not item.stage("deploy")
    item = runner().run("SALE", stop_after="merge")
    assert item.done("merge") and hub.merges == 1
    recorded_review = hub.review
    hub.review = {**recorded_review, "id": 1002}
    item = runner().run("SALE")
    assert item.stage("deploy").status == "failed" and bend_deploy.active_release(dest) is None
    hub.review = recorded_review
    # Damage a retained executable in this disposable operator store; restoration is test setup only.
    pin = item.metrics["bend_delivery"]["binary_sha256"]
    database = next(ledger.glob("*.sqlite3"))
    with closing(sqlite3.connect(database)) as conn, conn:
        original, = conn.execute("SELECT payload FROM evidence WHERE kind='release-file' AND digest=?", (pin,)).fetchone()
        conn.execute("UPDATE evidence SET payload=? WHERE digest=?", (b"different artifact", pin))
    item = runner().run("SALE")
    assert item.stage("deploy").status == "failed" and "corrupted" in item.stage("deploy").evidence
    assert bend_deploy.active_release(dest) is None
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE evidence SET payload=? WHERE digest=?", (original, pin))

    class LostHost(BaseException):
        pass

    original_save = bend_state.ItemLease.save_delivery
    def interrupt_after_activation(lease, record, **kwargs):
        if record.get("release") and not record.get("smoked"):
            raise LostHost
        return original_save(lease, record, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(bend_state.ItemLease, "save_delivery", interrupt_after_activation)
        with pytest.raises(LostHost):
            runner().run("SALE")
    active = bend_deploy.active_release(dest)
    assert active and bend_deploy.release_status(dest, active) == "pending"
    item = runner().run("SALE")
    assert all(item.done(stage) for stage in STAGES), [(s.name, s.status, s.evidence) for s in item.stages]
    assert hub.merges == 1 and hub.merged != hub.head and bend_deploy.active_release(dest) == active
    assert item.metrics["bend_delivery"]["smoked"] == active
    observation = {"scope": "local acceptance; scripted GitHub and author; real Git, Bend, ELF, Python and rollback store",
                   "stages": {s: item.stage(s).status for s in STAGES}, "checks": hub.conclusions,
                   "source_gate": item.metrics["bend_gate_sha256"], "ci_gate": item.metrics["bend_delivery"]["ci"],
                   "receipt_head": hub.head, "squash_commit": hub.merged, "deployed_release": active,
                   "elf_sha256": item.metrics["bend_delivery"]["binary_sha256"], "pull_requests_created": hub.created,
                   "merges_observed": hub.merges}
    before = bend_deploy.active_release(dest)
    # A legitimate later commit on main, even with identical files, is not this delivery.
    later = git(origin, "-c", "user.name=Sandbox", "-c", "user.email=sandbox@example.invalid",
                "commit-tree", hub.merged + "^{tree}", "-p", hub.merged, "-m", "Later default branch").decode().strip()
    git(origin, "update-ref", "refs/heads/main", later, hub.merged)
    retry = runner().run("SALE", restart_from="deploy")
    assert retry.stage("deploy").status == "failed" and "different main" in retry.stage("deploy").evidence
    assert bend_deploy.active_release(dest) == before
    observation["later_main_deployment"] = "refused; active good release unchanged"
    (tmp_path / "release-observation.json").write_text(json.dumps(observation, indent=2) + "\n", encoding="utf-8")
