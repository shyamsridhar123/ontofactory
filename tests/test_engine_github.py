import base64
import json
import subprocess
from pathlib import Path

import pytest

from ontofactory.engine import github
from ontofactory.engine.github import GhError, GitHub

REPO = "acme/larkspur-erp"


class FakeGh:
    """Stands in for subprocess.run: replays (stdout, returncode, stderr) replies in order and records
    each argv, its keyword arguments, and the text of any --body-file at call time."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.kwargs = []
        self.bodies = []
        self.body_paths = []

    def __call__(self, argv, **kwargs):
        path = argv[argv.index("--body-file") + 1] if "--body-file" in argv else None
        self.calls.append(argv)
        self.kwargs.append(kwargs)
        self.body_paths.append(path)
        self.bodies.append(Path(path).read_text(encoding="utf-8") if path else None)
        stdout, returncode, stderr = self.replies.pop(0)
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


@pytest.fixture
def fake_gh(monkeypatch):
    def install(*replies):
        fake = FakeGh(replies)
        monkeypatch.setattr(github.subprocess, "run", fake)
        return fake

    return install


def ok(stdout=""):
    return (stdout, 0, "")


def test_issue_view_requests_json_fields_with_an_argument_list(fake_gh):
    fake = fake_gh(ok(json.dumps({"number": 1, "title": "Discount approval", "labels": []})))
    issue = GitHub(REPO).issue_view(1)
    assert issue["title"] == "Discount approval"
    assert fake.calls == [["gh", "issue", "view", "1", "--json", github.ISSUE_FIELDS, "--repo", REPO]]
    kwargs = fake.kwargs[0]
    assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["encoding"] == "utf-8"
    assert kwargs["timeout"] == github.GH_TIMEOUT_S and not kwargs.get("shell")


def test_issue_create_creates_missing_labels_and_sends_the_body_by_file(fake_gh):
    body = "Reps give 25 to 30 percent off; Finance wants approval. Café orders too.\n" * 2000
    fake = fake_gh(
        ok(json.dumps([{"name": "Feature"}, {"name": "bug"}])),
        ok(),
        ok("https://github.com/acme/larkspur-erp/issues/4\n"),
    )
    gh = GitHub(REPO)
    url = gh.issue_create("Discount approval", body, ["feature", "lane:proof"])

    assert url == "https://github.com/acme/larkspur-erp/issues/4"
    assert fake.calls[0] == ["gh", "label", "list", "--json", "name", "--limit", "1000", "--repo", REPO]
    assert fake.calls[1] == ["gh", "label", "create", "lane:proof", "--repo", REPO]  # "feature" exists as "Feature"
    create = fake.calls[2]
    assert create[:5] == ["gh", "issue", "create", "--title", "Discount approval"]
    assert create[5:9] == ["--label", "feature", "--label", "lane:proof"]
    assert fake.bodies[2] == body
    assert all(body not in arg for arg in create)
    assert not Path(fake.body_paths[2]).exists()
    assert gh.calls[2]["argv"][-2:] == ["--body-file", "<body>"]
    assert [c["returncode"] for c in gh.calls] == [0, 0, 0]


def test_issue_add_labels_only_creates_labels_that_do_not_exist(fake_gh):
    fake = fake_gh(ok(json.dumps([{"name": "lane:proof"}])), ok(), ok("https://github.com/acme/larkspur-erp/issues/7\n"))
    GitHub(REPO).issue_add_labels("7", ["lane:proof", "stage:plan", "Stage:Plan"])
    assert fake.calls[1] == ["gh", "label", "create", "stage:plan", "--repo", REPO]
    assert fake.calls[2] == [
        "gh", "issue", "edit", "7",
        "--add-label", "lane:proof", "--add-label", "stage:plan", "--add-label", "Stage:Plan", "--repo", REPO,
    ]


def test_issue_create_without_labels_skips_the_label_lookup(fake_gh):
    fake = fake_gh(ok("https://github.com/acme/larkspur-erp/issues/9\n"))
    assert GitHub(REPO).issue_create("Incident", "Error Log shows a new failure").endswith("/issues/9")
    assert fake.calls[0][:3] == ["gh", "issue", "create"]


def test_comments_go_through_body_files_and_return_the_comment_url(fake_gh):
    fake = fake_gh(
        ok("https://github.com/acme/larkspur-erp/issues/1#issuecomment-11\n"),
        ok("https://github.com/acme/larkspur-erp/pull/3#issuecomment-12\n"),
    )
    gh = GitHub(REPO)
    assert gh.issue_comment(1, "Routed to the human lane.").endswith("#issuecomment-11")
    assert gh.pr_comment("3", "## Receipt\nproved: 5").endswith("#issuecomment-12")
    assert fake.calls[0][:4] == ["gh", "issue", "comment", "1"]
    assert fake.calls[1][:4] == ["gh", "pr", "comment", "3"]
    assert fake.bodies == ["Routed to the human lane.", "## Receipt\nproved: 5"]


def test_pr_create_and_pr_view(fake_gh):
    view = {"state": "OPEN", "mergedAt": None, "statusCheckRollup": [], "body": "b", "url": "u", "number": 3}
    fake = fake_gh(ok("https://github.com/acme/larkspur-erp/pull/3\n"), ok(json.dumps(view)))
    gh = GitHub(REPO)
    url = gh.pr_create("factory/LFS-1", "main", "LFS-1: discount approval", "## Receipt\nproved: 5")
    assert url == "https://github.com/acme/larkspur-erp/pull/3"
    assert fake.calls[0][:9] == [
        "gh", "pr", "create", "--head", "factory/LFS-1", "--base", "main", "--title", "LFS-1: discount approval",
    ]
    assert fake.bodies[0] == "## Receipt\nproved: 5"
    assert gh.pr_view(url) == view
    assert fake.calls[1] == ["gh", "pr", "view", url, "--json", github.PR_FIELDS, "--repo", REPO]


def rollup(*checks, head=None):
    return ok(json.dumps({"statusCheckRollup": list(checks), **({"headRefOid": head} if head else {})}))


def test_pr_checks_wait_waits_until_the_pr_head_is_the_pushed_head(fake_gh, monkeypatch):
    """Right after a push GitHub can still show the previous head with its finished checks: those are not the new
    head's CI, so the wait goes on until the PR's head is the one the factory pushed."""
    old, new = "a" * 40, "b" * 40
    passed = {"__typename": "CheckRun", "name": "Server", "status": "COMPLETED", "conclusion": "SUCCESS"}
    failed = {"__typename": "CheckRun", "name": "Server", "status": "COMPLETED", "conclusion": "FAILURE"}
    fake_gh(rollup(passed, head=old), rollup(failed, head=new))
    sleeps = []
    monkeypatch.setattr(github, "sleep", sleeps.append)
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15, head=new) == (False, [failed])
    assert sleeps == [15] and "headRefOid" in github.PR_FIELDS.split(",")


def test_pr_checks_wait_polls_until_every_check_has_a_conclusion(fake_gh, monkeypatch):
    running = {"__typename": "CheckRun", "name": "Server", "status": "IN_PROGRESS", "conclusion": ""}
    waiting = {"__typename": "StatusContext", "context": "factory-verify", "state": "PENDING"}
    passed = {"__typename": "CheckRun", "name": "Server", "status": "COMPLETED", "conclusion": "SUCCESS"}
    green = {"__typename": "StatusContext", "context": "factory-verify", "state": "SUCCESS"}
    skipped = {"__typename": "CheckRun", "name": "Frappe Linter", "status": "COMPLETED", "conclusion": "SKIPPED"}
    fake_gh(rollup(), rollup(running, waiting), rollup(passed, green, skipped))
    sleeps = []
    monkeypatch.setattr(github, "sleep", sleeps.append)

    all_passed, checks = GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15)

    assert all_passed is True
    assert checks == [passed, green, skipped]
    assert sleeps == [15, 15]


def test_pr_checks_wait_reports_a_failed_check_once_all_have_concluded(fake_gh, monkeypatch):
    failed = {"__typename": "CheckRun", "name": "Server", "status": "COMPLETED", "conclusion": "FAILURE"}
    passed = {"__typename": "CheckRun", "name": "Frappe Linter", "status": "COMPLETED", "conclusion": "SUCCESS"}
    fake_gh(rollup(failed, passed))
    monkeypatch.setattr(github, "sleep", lambda s: pytest.fail("should not poll again"))
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15) == (False, [failed, passed])


def test_pr_checks_wait_never_reads_factory_statuses_as_green_ci(fake_gh, monkeypatch):
    """The factory's own statuses (ontofactory/log/<item>, ontofactory/check) and the mission gate's anchor
    (mission-gate/red) are records, not CI: alone they keep the wait going until it times out with no verdict,
    and a failing one fails nothing."""
    log = {"__typename": "StatusContext", "context": "ontofactory/log/LFS-1", "state": "SUCCESS"}
    red = {"__typename": "StatusContext", "context": "mission-gate/red", "state": "SUCCESS"}
    fake_gh(rollup(log, red), rollup(log, red))
    clock = iter([0, 10, 700])
    monkeypatch.setattr(github, "monotonic", lambda: next(clock))
    monkeypatch.setattr(github, "sleep", lambda s: None)
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15) == (None, [])

    check = {"__typename": "StatusContext", "context": "ontofactory/check", "state": "FAILURE"}
    server = {"__typename": "CheckRun", "name": "Server", "status": "COMPLETED", "conclusion": "SUCCESS"}
    fake_gh(rollup(log, check, server))
    monkeypatch.setattr(github, "monotonic", lambda: 0)
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15) == (True, [server])


def test_pr_checks_wait_waits_for_an_actions_check_run(fake_gh, monkeypatch):
    """A green commit status alone is not CI that ran: the wait goes on until an Actions check run exists."""
    green = {"__typename": "StatusContext", "context": "factory-verify", "state": "SUCCESS"}
    server = {"__typename": "CheckRun", "name": "Server", "status": "COMPLETED", "conclusion": "SUCCESS"}
    fake_gh(rollup(green), rollup(green, server))
    sleeps = []
    monkeypatch.setattr(github, "sleep", sleeps.append)
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15) == (True, [green, server])
    assert sleeps == [15]


def test_status_posts_a_commit_status_through_the_rest_api(fake_gh):
    fake = fake_gh(ok("{}"))
    sha, digest = "a" * 40, "b" * 64
    GitHub(REPO).status(sha, "ontofactory/log/LFS-1", digest)
    assert fake.calls == [["gh", "api", "--method", "POST", f"repos/{REPO}/statuses/{sha}", "-f", "state=success",
                           "-f", "context=ontofactory/log/LFS-1", "-f", f"description={digest}"]]


def test_pr_checks_wait_times_out_on_pending_checks_with_no_verdict(fake_gh, monkeypatch):
    """A wait that ran out of time says nothing about CI: None, not a failed round."""
    running = {"name": "Server", "status": "QUEUED", "conclusion": ""}
    fake_gh(rollup(running), rollup(running))
    clock = iter([0, 10, 700])
    monkeypatch.setattr(github, "monotonic", lambda: next(clock))
    monkeypatch.setattr(github, "sleep", lambda s: None)
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15) == (None, [running])


def test_pr_checks_wait_never_reads_a_pr_without_checks_as_green(fake_gh, monkeypatch):
    fake_gh(rollup())
    clock = iter([0, 700])
    monkeypatch.setattr(github, "monotonic", lambda: next(clock))
    assert GitHub(REPO).pr_checks_wait("3", timeout_s=600, poll_s=15) == (None, [])


def test_pr_merge_flags(fake_gh):
    fake = fake_gh(ok(), ok(), ok())
    gh = GitHub(REPO)
    gh.pr_merge("3")
    gh.pr_merge("4", method="rebase", delete_branch=False)
    gh.pr_merge("5", match_head_commit="0123abcd")
    assert fake.calls == [
        ["gh", "pr", "merge", "3", "--squash", "--delete-branch", "--repo", REPO],
        ["gh", "pr", "merge", "4", "--rebase", "--repo", REPO],
        ["gh", "pr", "merge", "5", "--squash", "--delete-branch", "--match-head-commit", "0123abcd", "--repo", REPO],
    ]


def test_pr_edit_replaces_the_body_through_a_file(fake_gh):
    fake = fake_gh(ok())
    GitHub(REPO).pr_edit("https://github.com/acme/larkspur-erp/pull/3", "## Receipt\nchecked: 1")
    assert fake.calls[0][:4] == ["gh", "pr", "edit", "https://github.com/acme/larkspur-erp/pull/3"]
    assert fake.bodies[0] == "## Receipt\nchecked: 1"


def test_pr_merge_rejects_an_unknown_method(fake_gh):
    fake = fake_gh()
    with pytest.raises(ValueError, match="fast-forward"):
        GitHub(REPO).pr_merge("3", method="fast-forward")
    assert fake.calls == []


def test_gh_failure_raises_with_stderr_is_logged_and_removes_the_body_file(fake_gh):
    fake = fake_gh(("", 1, "GraphQL: Could not resolve to a PullRequest with the number of 99.\n"))
    gh = GitHub(REPO, gh="C:/Program Files/GitHub CLI/gh.exe")
    with pytest.raises(GhError, match="Could not resolve to a PullRequest") as err:
        gh.pr_comment("99", "secret-free but long body")
    assert "secret-free but long body" not in str(err.value)
    assert fake.calls[0][0] == "C:/Program Files/GitHub CLI/gh.exe"
    assert gh.calls == [{
        "argv": ["C:/Program Files/GitHub CLI/gh.exe", "pr", "comment", "99", "--repo", REPO, "--body-file", "<body>"],
        "returncode": 1,
    }]
    assert not Path(fake.body_paths[0]).exists()


@pytest.mark.parametrize("problem", [FileNotFoundError(2, "not found", "gh"), subprocess.TimeoutExpired(["gh"], 300)])
def test_gh_that_cannot_run_raises_gh_error(monkeypatch, problem):
    def run(argv, **kwargs):
        raise problem

    monkeypatch.setattr(github.subprocess, "run", run)
    gh = GitHub(REPO)
    with pytest.raises(GhError, match="gh pr view 3"):
        gh.pr_view("3")
    assert gh.calls == [{"argv": ["gh", "pr", "view", "3", "--json", github.PR_FIELDS, "--repo", REPO], "returncode": None}]


def test_with_the_app_token_each_gh_call_sets_gh_token_and_without_it_gh_signs_in_itself(fake_gh, monkeypatch):
    monkeypatch.setenv("GH_HOST", "example.invalid")
    fake = fake_gh(ok("{}"), ok("{}"))
    tokens = iter(["ghs_one", "ghs_two"])
    GitHub(REPO, token=lambda: next(tokens)).pr_view(3)
    GitHub(REPO).pr_view(3)
    assert fake.kwargs[0]["env"]["GH_TOKEN"] == "ghs_one" and fake.kwargs[1]["env"] is None
    assert fake.kwargs[0]["env"]["GH_HOST"] == "github.com"
    assert "ghs_one" not in str(fake.calls)


def test_enrolled_host_calls_use_external_program_and_working_directory(tmp_path, fake_gh, monkeypatch):
    import os
    repo, tools = tmp_path / "candidate", tmp_path / "operator-bin"
    repo.mkdir()
    tools.mkdir()
    name = "gh.exe" if os.name == "nt" else "gh"
    for folder in (repo, tools):
        stub = folder / name
        stub.touch()
        stub.chmod(0o755)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (repo, tools))))
    fake = fake_gh(ok("{}"))
    gh = GitHub(REPO, token=lambda: "fixture")
    gh.bind_checkout(repo)
    gh.pr_view(1)
    assert Path(fake.calls[0][0]) == tools / name
    assert Path(fake.kwargs[0]["cwd"]) == tools
    with pytest.raises(ValueError):
        GitHub(REPO, gh=str(repo / name)).bind_checkout(repo)


def test_a_token_that_cannot_be_minted_fails_the_call_before_gh_starts(fake_gh):
    fake = fake_gh()

    def broken():
        raise OSError("HTTP Error 404: Not Found")

    with pytest.raises(GhError, match="no App installation token: OSError: HTTP Error 404"):
        GitHub(REPO, token=broken).pr_view(3)
    assert fake.calls == []


def test_check_run_posts_a_completed_run_named_factory_ci(fake_gh):
    fake = fake_gh(ok("{}"))
    GitHub(REPO, token=lambda: "ghs_x").check_run("abc123", "failure", "`bash ci.sh` failed", "1 failed")
    assert fake.calls == [["gh", "api", "--method", "POST", f"repos/{REPO}/check-runs", "-f", "name=factory-ci",
                           "-f", "head_sha=abc123", "-f", "status=completed", "-f", "conclusion=failure",
                           "-f", "output[title]=`bash ci.sh` failed", "-f", "output[summary]=1 failed"]]
    with pytest.raises(ValueError, match="conclusion"):
        GitHub(REPO, token=lambda: "ghs_x").check_run("abc123", "neutral", "t", "s")


def test_git_env_authenticates_github_com_as_the_app_with_no_helper_to_fall_back_on():
    assert GitHub(REPO).git_env() is None
    env = GitHub(REPO, token=lambda: "ghs_x").git_env()
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    basic = base64.b64encode(b"x-access-token:ghs_x").decode()
    assert pairs == {"http.https://github.com/.extraheader": f"AUTHORIZATION: basic {basic}", "credential.helper": ""}
    assert env["GIT_TERMINAL_PROMPT"] == "0"
