"""Scripted GitHub service for the real local release round in test_factory_end_to_end."""
from test_authoring_loop import GitHub, git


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
