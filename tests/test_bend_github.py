"""Release evidence uses real REST shapes at a fake gh subprocess boundary."""
import json
import os
import subprocess
from copy import deepcopy
from urllib.error import HTTPError

import pytest

from ontofactory.engine import github
from ontofactory.engine.github import GhError, GitHub

REPO = "Acme/project"
ROOT = f"repos/{REPO}"
API = f"https://api.github.com/{ROOT}"
URL = f"https://github.com/{REPO}/pull/7"
HEAD, BASE, MERGE, DIGEST = "a" * 40, "b" * 40, "c" * 40, "0" * 64
PRIVATE = "candidate text with fixture-token (HTTP 409)"


def wire(status, body, *, code=None):
    """gh api --include prints a status line and headers even when gh exits nonzero."""
    return subprocess.CompletedProcess([], int(status >= 400) if code is None else code,
                                       f"HTTP/2.0 {status} Status\r\nContent-Type: application/json\r\n\r\n{body}",
                                       PRIVATE)


@pytest.fixture
def service(monkeypatch):
    calls, replies = [], []

    def run(argv, **kwargs):
        calls.append(argv[1:])
        if os.name == "nt":
            assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert "--hostname" in argv and argv[argv.index("--hostname") + 1] == "github.com"
        assert not kwargs.get("shell")
        assert replies, "unexpected gh call"
        reply = replies.pop(0)
        if isinstance(reply, subprocess.CompletedProcess):
            return reply
        if isinstance(reply, GhError):
            return subprocess.CompletedProcess(argv, 1, "", str(reply))
        if isinstance(reply, Exception):
            raise reply
        if "--include" in argv:
            assert kwargs["env"]["GH_TOKEN"] == "fixture" and kwargs["env"]["GH_HOST"] == "github.com"
            pages = reply if "--paginate" in argv else [reply]
            return subprocess.CompletedProcess(argv, 0, "\n".join(wire(200, json.dumps(p)).stdout for p in pages), "")
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply), "")

    monkeypatch.setattr(github.subprocess, "run", run)
    return GitHub(REPO, token=lambda: "fixture"), replies, calls


def pr(**changes):
    def side(ref, sha):
        return {"ref": ref, "sha": sha, "repo": {"full_name": REPO.lower()}}
    return {"number": 7, "state": "open", "merged": False, "merge_commit_sha": MERGE, "html_url": URL,
            "url": f"{API}/pulls/7", "head": side("factory/item", HEAD), "base": side("main", BASE),
            "user": {"id": 41}, **changes}


def test_merge_is_one_synchronous_app_squash_of_exact_head(service):
    gh, replies, calls = service
    replies.append({"merged": True, "sha": MERGE, "message": PRIVATE})
    assert gh.merge_bend_pr(7, HEAD) is None
    [args] = calls
    assert args[0] == "api" and "--include" in args and args[args.index("--method") + 1] == "PUT"
    assert f"{ROOT}/pulls/7/merge" in args
    assert sorted(v for i, v in enumerate(args) if i and args[i - 1] == "-f") == ["merge_method=squash", f"sha={HEAD}"]
    assert "fixture" not in repr(gh.calls)


@pytest.mark.parametrize("status", [405, 409, 422])
def test_merge_rejection_uses_http_status_not_stderr_or_body(service, status):
    gh, replies, calls = service
    replies.append(wire(status, '{"merged":true,"message":"already merged (HTTP 200)"}'))
    with pytest.raises(github.GhMergeRejected, match=f"HTTP {status}") as error:
        gh.merge_bend_pr(7, HEAD)
    assert isinstance(error.value, GhError) and PRIVATE not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize("reply", [
    wire(401, PRIVATE), wire(403, PRIVATE), wire(404, PRIVATE), wire(500, "HTTP/2.0 422\n\n{}"),
    wire(202, json.dumps({"merged": True, "sha": MERGE})), wire(204, ""),
    wire(200, PRIVATE), wire(200, '{"message":"already merged"}'), wire(200, "null"),
    wire(200, json.dumps({"merged": False, "sha": MERGE})), wire(200, '{"merged":true}'),
    wire(200, json.dumps({"merged": 1, "sha": MERGE})), wire(200, '{"merged":true,"sha":"bad"}'),
    wire(200, '{"merged":false,"merged":true,"sha":"' + MERGE + '"}'),
    wire(200, '{"merged":true,"sha":"' + MERGE + '","message":NaN}'),
    wire(200, '{"merged":true,"sha":"' + MERGE + '","message":"\udcff"}'),
    wire(200, json.dumps({"merged": True, "sha": MERGE}) + "\nHTTP/2.0 409 Conflict\n\n{}"),
    wire(200, json.dumps({"merged": True, "sha": MERGE}), code=1),
    subprocess.CompletedProcess([], 1, "HTTP/2.0 409 Conflict\nincomplete headers", PRIVATE),
    subprocess.CompletedProcess([], 1, '{"status":405,"errors":["HTTP 409"]}', PRIVATE),
    subprocess.TimeoutExpired(["gh"], 1), OSError(PRIVATE),
])
def test_merge_unknown_never_releases_intent_or_retries(service, reply):
    gh, replies, calls = service
    replies.append(reply)
    with pytest.raises(GhError) as error:
        gh.merge_bend_pr(7, HEAD)
    assert type(error.value) is GhError and "candidate" not in str(error.value) and "fixture" not in str(error.value)
    assert len(calls) == 1


def test_merge_requires_app_and_valid_local_pins_before_invoking_gh(service):
    gh, _, calls = service
    for token in (None, lambda: "", lambda: None):
        with pytest.raises(GhError) as error:
            GitHub(REPO, token=token).merge_bend_pr(7, HEAD)
        assert type(error.value) is GhError
    for number, head in [(True, HEAD), (0, HEAD), ("7", HEAD), (7, HEAD[:8])]:
        with pytest.raises(ValueError):
            gh.merge_bend_pr(number, head)
    assert not calls


def test_token_service_status_is_not_a_merge_rejection(service):
    _, _, calls = service

    def failed_token():
        raise HTTPError("https://unused.invalid", 422, PRIVATE, {}, None)

    with pytest.raises(GhError, match="permission.*HTTP 422") as error:
        GitHub(REPO, token=failed_token).merge_bend_pr(7, HEAD)
    assert type(error.value) is GhError and "candidate" not in str(error.value) and not calls


@pytest.mark.parametrize("state,merged,commit", [("open", False, None), ("closed", False, None),
                                               ("closed", True, MERGE)])
def test_normalized_pr_never_exposes_unmerged_test_merge(service, state, merged, commit):
    gh, replies, calls = service
    replies.append(pr(state=state, merged=merged))
    assert gh.release_pr(URL) == {"number": 7, "state": state, "merged": merged, "merge_sha": commit,
                                  "head_ref": "factory/item", "head_sha": HEAD, "head_repo": REPO,
                                  "base_ref": "main", "base_sha": BASE, "base_repo": REPO, "author_id": 41}
    assert f"{ROOT}/pulls/7" in calls[0]


@pytest.mark.parametrize("ref", [True, -3, "7?r", "https://github.com/else/project/pull/7",
                                 URL.replace("github.com", "github.com.bad"), URL.replace("/pull/", "/issues/"),
                                 URL + "/../../7", URL.replace("github.com", "name@github.com")])
def test_never_reinterprets_another_source_as_local_pr_number(service, ref):
    gh, _, calls = service
    with pytest.raises(ValueError):
        gh.release_pr(ref)
    assert not calls


@pytest.mark.parametrize("field,value", [
    ("head", {"ref": "topic", "sha": HEAD, "repo": {"full_name": "fork/project"}}),
    ("base", {"ref": "main", "sha": BASE, "repo": {"full_name": "other/project"}}),
    ("head", {"ref": "topic", "sha": "abc123", "repo": {"full_name": REPO}}),
    ("number", 8), ("state", "unknown"), ("merged", "false"), ("merged", True),
    ("user", {"id": True}), ("html_url", URL.replace("Acme", "else")),
])
def test_pr_binding_rejects_mismatched_response(service, field, value):
    gh, replies, _ = service
    replies.append(pr(**{field: value}))
    with pytest.raises((ValueError, GhError)):
        gh.release_pr(7)


def test_branch_head_is_the_named_branch_commit_not_a_tag_or_prefix(service):
    gh, replies, calls = service
    branch = {"name": "release/v1", "commit": {"sha": HEAD, "url": f"{API}/commits/{HEAD}"}}
    replies.extend([branch, {**branch, "name": "renamed"}, {**branch, "commit": {"sha": "abc"}}])
    assert gh.branch_head("release/v1") == HEAD
    assert f"{ROOT}/branches/release%2Fv1" in calls[0]
    for _ in range(2):
        with pytest.raises((ValueError, GhError)):
            gh.branch_head("release/v1")


def review(id=11, uid=101, state="APPROVED", sha=HEAD, kind="User", login="a-human"):
    return {"id": id, "user": {"id": uid, "login": login, "type": kind}, "state": state,
            "commit_id": sha, "pull_request_url": f"{API}/pulls/7"}


def test_real_review_pages_reduce_to_current_decision_then_reread_head(service):
    gh, replies, calls = service
    replies.extend([pr(), [[review(id=14, state="CHANGES_REQUESTED")],
                           [review(id=12), review(id=15, state="COMMENTED")]], pr()])
    assert gh.release_review(URL, HEAD, reviewers=(101,)) == {
        "id": 12, "user_id": 101, "login": "a-human", "commit": HEAD}
    assert len(calls) == 3 and calls[0] == calls[2]
    assert "--paginate" in calls[1] and "--slurp" in calls[1]
    assert f"{ROOT}/pulls/7/reviews?per_page=100" in calls[1]


@pytest.mark.parametrize("pages", [
    [[]], [[review(uid=41)]], [[review(uid=102)]], [[review(kind="Bot")]], [[review(login="ci[bot]")]],
    [[review(state="DISMISSED")]], [[review(state="COMMENTED")]], [[review(sha=BASE)]],
    [[review()], [review(id=12, state="DISMISSED")]], [[review()], [review(id=12, sha=BASE)]],
    [[review(), review(id=12, state="CHANGES_REQUESTED")]],
    [[review(), review(id=12, uid=202, state="CHANGES_REQUESTED")]],
    [[review(), review(id=12, uid=404, state="CHANGES_REQUESTED")]],
    [[review(), review(state="DISMISSED")]], [[review(id=True)]],
    [[{**review(), "pull_request_url": f"{API}/pulls/999"}]],
])
def test_absent_stale_self_bot_superseded_or_conflicting_reviews_never_grant(service, pages):
    gh, replies, _ = service
    replies.extend([pr(), pages, pr()])
    assert gh.release_review(7, HEAD, reviewers=(41, 101, 202)) is None


def test_head_change_before_or_during_review_lookup_is_not_approval(service):
    gh, replies, calls = service
    moved = pr()
    moved["head"]["sha"] = BASE
    replies.extend([moved, pr(), [[review()]], moved])
    assert gh.release_review(7, HEAD, reviewers=(101,)) is None
    assert len(calls) == 1
    assert gh.release_review(7, HEAD, reviewers=(101,)) is None
    assert len(calls) == 4


def test_merged_pr_can_only_confirm_the_exact_review_reserved_before_merge(service):
    gh, replies, _ = service
    merged = pr(state="closed", merged=True, merge_commit_sha=MERGE)
    replies.extend([merged, merged, [[review(id=14)]], merged, [[review(id=11)]], merged])
    assert gh.release_review(7, HEAD, reviewers=(101,)) is None
    assert gh.release_review(7, HEAD, reviewers=(101,), merged_review=11) is None
    assert gh.release_review(7, HEAD, reviewers=(101,), merged_review=11)["id"] == 11


def check(**changes):
    return {"id": 92, "url": f"{API}/check-runs/92", "head_sha": HEAD, "name": "ontofactory-bend-ci",
            "status": "completed", "conclusion": "success", "external_id": DIGEST, "app": {"id": 88}, **changes}


def test_publish_is_fixed_host_payload_and_readback_binds_repo_and_issuer(service):
    gh, replies, calls = service
    replies.extend([check(status="in_progress", conclusion=None, external_id=None), check(), check(),
                    {"total_count": 1, "check_runs": [check()]}])
    assert gh.start_bend_check(HEAD, 88) == 92
    post = calls[0]
    assert post[post.index("--method") + 1] == "POST" and f"{ROOT}/check-runs" in post
    assert {v for i, v in enumerate(post) if i and post[i - 1] == "-f"} == {
        "name=ontofactory-bend-ci", f"head_sha={HEAD}", "status=in_progress"}
    gh.finish_bend_check(HEAD, 92, 88, DIGEST)
    assert "PATCH" in calls[1] and f"external_id={DIGEST}" in calls[1] and "conclusion=success" in calls[1]
    assert gh.bend_check_matches(HEAD, 92, 88, DIGEST)
    assert f"{ROOT}/check-runs/92" in calls[2] and "--method" not in calls[2]
    assert f"{ROOT}/commits/{HEAD}/check-runs?check_name=ontofactory-bend-ci&app_id=88&filter=latest&per_page=2" in calls[3]


def test_older_green_cannot_hide_a_later_attempt_and_a_rejection_is_published(service):
    gh, replies, calls = service
    replies.extend([check(), {"total_count": 1, "check_runs": [check(id=93, status="in_progress", conclusion=None)]},
                    check(conclusion="failure", external_id=None)])
    assert not gh.bend_check_matches(HEAD, 92, 88, DIGEST)
    gh.finish_bend_check(HEAD, 92, 88, None)
    assert "conclusion=failure" in calls[-1] and not any(arg.startswith("external_id=") for arg in calls[-1])


@pytest.mark.parametrize("changes", [
    {"id": 1}, {"name": "factory-ci"}, {"head_sha": BASE}, {"external_id": DIGEST.upper() + "0"},
    {"app": {"id": 99}}, {"app": None}, {"status": "in_progress"},
    {"conclusion": "neutral"}, {"external_id": None},
    {"url": "https://api.github.com/repos/fork/project/check-runs/92"},
])
def test_readback_refuses_wrong_or_incomplete_check(service, changes):
    gh, replies, _ = service
    replies.append(check(**changes))
    assert not gh.bend_check_matches(HEAD, 92, 88, DIGEST)


@pytest.mark.parametrize("latest", [{"total_count": 0, "check_runs": []},
                                    {"total_count": 2, "check_runs": [check(), check(id=93)]}])
def test_empty_or_nonunique_latest_named_check_is_not_evidence(service, latest):
    gh, replies, _ = service
    replies.extend([check(), latest])
    assert not gh.bend_check_matches(HEAD, 92, 88, DIGEST)


@pytest.mark.parametrize("script,reason", [
    ([wire(403, PRIVATE)], "permission.*HTTP 403"),
    ([check(), wire(404, PRIVATE)], "lookup.*HTTP 404"),
    ([check(), OSError(PRIVATE)], "lookup"),
    ([wire(200, PRIVATE)], "protocol.*HTTP 200"),
    ([[]], "protocol"), ([{}], "protocol"), ([check(id=True)], "protocol"),
    ([check(conclusion="SUCCESS")], "protocol"), ([check(status=PRIVATE)], "protocol"),
    ([check(app={"id": "88"})], "protocol"), ([check(url=None)], "protocol"),
    ([check(), {"total_count": True, "check_runs": []}], "protocol"),
    ([check(), {"total_count": 1, "check_runs": []}], "protocol"),
    ([check(), {"total_count": 1, "check_runs": [None]}], "protocol"),
    ([check(), {"total_count": 1, "check_runs": [{}]}], "protocol"),
])
def test_unavailable_or_malformed_check_is_not_a_negative_verdict(service, script, reason):
    gh, replies, _ = service
    replies.extend(script)
    with pytest.raises(GhError, match=reason) as error:
        gh.bend_check_matches(HEAD, 92, 88, DIGEST)
    assert type(error.value) is GhError and "candidate" not in str(error.value) and "fixture" not in str(error.value)


@pytest.mark.parametrize("bad_id", [None, True, 0, "92"])
def test_publish_requires_a_positive_integer_run_id(service, bad_id):
    gh, replies, _ = service
    replies.append(check(id=bad_id))
    with pytest.raises((ValueError, GhError)):
        gh.start_bend_check(HEAD, 88)


def test_invalid_check_arguments_cause_no_gh_call(service):
    gh, _, calls = service
    for sha, digest in [(HEAD[:8], DIGEST), (HEAD, "candidate output")]:
        with pytest.raises(ValueError):
            gh.finish_bend_check(sha, 92, 88, digest)
    assert not gh.bend_check_matches(HEAD, True, 88, DIGEST)
    assert not gh.bend_check_matches(HEAD, 1, False, DIGEST)
    assert not calls


def test_check_publication_never_falls_back_to_operator_signin(service):
    _, _, calls = service
    with pytest.raises(GhError):
        GitHub(REPO).start_bend_check(HEAD, 88)
    assert not calls


def classic():
    return {"url": f"{API}/branches/release/v1/protection", "enforce_admins": {"enabled": True},
            "allow_deletions": {"enabled": False}, "allow_force_pushes": {"enabled": False},
            "required_pull_request_reviews": {
                "dismiss_stale_reviews": True, "require_last_push_approval": True, "required_approving_review_count": 1,
                "bypass_pull_request_allowances": {"users": [], "teams": [], "apps": []}},
            "required_status_checks": {"strict": True, "contexts": ["ontofactory-bend-ci"],
                                       "checks": [{"context": "ontofactory-bend-ci", "app_id": 88}]}}


def ruleset():
    return {"id": 13, "source": REPO, "source_type": "Repository", "enforcement": "active", "target": "branch",
            "bypass_actors": [], "current_user_can_bypass": "never",
            "conditions": {"ref_name": {"include": ["refs/heads/release/v1"], "exclude": []}},
            "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "pull_request", "parameters": {
                "dismiss_stale_reviews_on_push": True, "require_last_push_approval": True,
                "required_approving_review_count": 2}}, {"type": "required_status_checks", "parameters": {
                    "strict_required_status_checks_policy": True, "required_status_checks": [
                        {"context": "ontofactory-bend-ci", "integration_id": 88}]}}]}


def applied(rs):
    rows = [dict(rule, ruleset_source_type=rs["source_type"], ruleset_source=rs["source"], ruleset_id=rs["id"])
            for rule in rs["rules"]]
    return [rows[:2], rows[2:]]


def pilot_metadata(**changes):
    return dict(dict(id=321, full_name=REPO.lower(), url=API, private=True, visibility="private",
                     archived=False, disabled=False, default_branch="main"), **changes)


def test_private_pilot_verifies_repo_identity_with_a_metadata_get_only(service):
    gh, replies, calls = service
    replies.append(pilot_metadata())
    assert gh.bend_private_pilot("release/v1", 321)
    assert calls == [["api", "--hostname", "github.com", "--include", ROOT]]


@pytest.mark.parametrize("changes", [
    {"id": 123}, {"full_name": "someone/else"}, {"url": API + "-copy"},
    {"private": False}, {"visibility": "internal"}, {"visibility": "public"},
    {"archived": True}, {"disabled": True}, {"default_branch": "release/v1"},
])
def test_pilot_mode_is_only_for_the_named_private_nondefault_target(service, changes):
    gh, replies, _ = service
    replies.append(pilot_metadata(**changes))
    assert not gh.bend_private_pilot("release/v1", 321)


@pytest.mark.parametrize("reply", [
    {}, pilot_metadata(id=True), pilot_metadata(private=1), pilot_metadata(default_branch=""),
    wire(403, PRIVATE), wire(404, PRIVATE),
])
def test_private_pilot_missing_or_malformed_metadata_never_grants_access(service, reply):
    gh, replies, _ = service
    replies.append(reply)
    with pytest.raises((GhError, ValueError)):
        gh.bend_private_pilot("release/v1", 321)


def test_branch_protection_accepts_complete_classic_proof_with_only_gets(service):
    gh, replies, calls = service
    replies.extend([[[]], classic()])
    assert gh.bend_branch_protected("release/v1", 88)
    assert f"{ROOT}/branches/release%2Fv1/protection" in calls[1]
    assert all("--method" not in argv and "-f" not in argv for argv in calls)


@pytest.mark.parametrize("key,value", [
    ("enabled", False),
    ("url", f"{API}/branches/Release/v1/protection"), ("url", f"{API}/branches/main/protection"),
    ("enforce_admins.enabled", False), ("allow_deletions.enabled", True), ("allow_force_pushes.enabled", True),
    ("required_pull_request_reviews.dismiss_stale_reviews", False),
    ("required_pull_request_reviews.require_last_push_approval", False),
    ("required_pull_request_reviews.bypass_pull_request_allowances", {"teams": [], "users": []}),
    ("required_pull_request_reviews.bypass_pull_request_allowances", {"teams": [], "users": [], "apps": [{"id": 88}]}),
    ("required_status_checks.enforcement_level", "non_admins"),
    ("required_status_checks.checks", []),
    ("required_status_checks.checks", [{"context": "ontofactory-bend-ci", "app_id": -1}]),
    ("required_status_checks.checks", [{"context": "ontofactory-bend-ci", "app_id": 88},
                                      {"context": "ontofactory-bend-ci", "app_id": None}]),
])
def test_weak_incomplete_or_wrong_classic_configuration_is_not_enough(service, key, value):
    gh, replies, _ = service
    p = classic()
    obj = p
    for part in key.split(".")[:-1]:
        obj = obj[part]
    obj[key.split(".")[-1]] = value
    replies.extend([[[]], p])
    assert not gh.bend_branch_protected("release/v1", 88)


def test_ruleset_must_be_effective_and_its_actual_bypass_list_visible(service):
    gh, replies, calls = service
    rs = ruleset()
    replies.extend([applied(rs), rs])
    assert gh.bend_branch_protected("release/v1", 88)
    assert f"{ROOT}/rules/branches/release%2Fv1?per_page=100" in calls[0]
    assert "--paginate" in calls[0]
    assert f"{ROOT}/rulesets/13?includes_parents=false" in calls[1]
    assert all("--method" not in argv and "-f" not in argv for argv in calls)


@pytest.mark.parametrize("change", ["redacted", "actor", "caller-exempt", "evaluate", "other-repo",
                                    "other-branch", "no-conditions", "no-rules", "wrong-issuer", "not-current",
                                    "rewrite", "split-rulesets"])
def test_never_infers_unbypassable_ruleset_from_partial_or_stale_data(service, change):
    gh, replies, _ = service
    rs = ruleset()
    pages = applied(deepcopy(rs))
    if change == "redacted":
        del rs["bypass_actors"]
    elif change == "actor":
        rs["bypass_actors"] = [{"actor_type": "RepositoryRole", "bypass_mode": "pull_request"}]
    elif change == "caller-exempt":
        rs["current_user_can_bypass"] = "exempt"
    elif change == "evaluate":
        rs["enforcement"] = "evaluate"
    elif change == "other-repo":
        rs["source"] = "fork/project"
    elif change == "other-branch":
        rs["conditions"]["ref_name"]["include"] = ["refs/heads/main"]
    elif change == "no-conditions":
        rs["conditions"] = None
    elif change == "no-rules":
        del rs["rules"]
    elif change == "wrong-issuer":
        rs["rules"][-1]["parameters"]["required_status_checks"][0]["integration_id"] = 77
    elif change == "not-current":
        rs["rules"][-2]["parameters"]["dismiss_stale_reviews_on_push"] = False
    elif change == "rewrite":
        rs["rules"].pop(1)
    else:
        pages[1][1]["ruleset_id"] = 14
    weak_classic = {**classic(), "enforce_admins": {"enabled": False}}
    replies.extend([pages, *([] if change == "split-rulesets" else [rs]), weak_classic])
    assert not gh.bend_branch_protected("release/v1", 88)


@pytest.mark.parametrize("script,reason", [
    ([wire(403, PRIVATE)], "permission.*HTTP 403"), ([[[]], wire(404, PRIVATE)], "lookup.*HTTP 404"),
    ([applied(ruleset()), wire(401, PRIVATE)], "permission.*HTTP 401"),
    ([wire(200, PRIVATE)], "protocol.*HTTP 200"), ([OSError(PRIVATE)], "lookup"),
    ([[None]], "protocol"), ([[[None]]], "protocol"), ([[[{"type": "pull_request"}]]], "protocol"),
    ([applied(ruleset()), []], "protocol"), ([applied(ruleset()), {**ruleset(), "rules": "bad"}], "protocol"),
    ([applied(ruleset()), {**ruleset(), "rules": [{"type": "pull_request", "parameters": {}}]}], "protocol"),
    ([[[]], None], "protocol"), ([[[]], {}], "protocol"),
    ([[[]], {**classic(), "required_status_checks": []}], "protocol"),
    ([[[]], {**classic(), "required_status_checks": {"strict": True}}], "protocol"),
    ([[[]], {**classic(), "required_status_checks": {"contexts": [], "checks": [{"context": "ci"}]}}], "protocol"),
    ([[[]], {**classic(), "required_status_checks": {**classic()["required_status_checks"], "strict": 1}}], "protocol"),
    ([[[]], {**classic(), "required_status_checks": {**classic()["required_status_checks"], "contexts": None}}], "protocol"),
    ([[[]], {**classic(), "required_pull_request_reviews": {
        **classic()["required_pull_request_reviews"], "required_approving_review_count": True}}], "protocol"),
])
def test_indeterminate_server_protection_explains_failure(service, script, reason):
    gh, replies, _ = service
    replies.extend(script)
    with pytest.raises(GhError, match=reason) as error:
        gh.bend_branch_protected("release/v1", 88)
    assert type(error.value) is GhError and "candidate" not in str(error.value) and "fixture" not in str(error.value)


def test_later_page_permission_failure_overrides_already_fetched_protective_rules(service):
    gh, replies, calls = service
    page = wire(200, json.dumps(sum(applied(ruleset()), [])))
    replies.append(subprocess.CompletedProcess([], 1, page.stdout + "\n" + wire(403, PRIVATE).stdout, PRIVATE))
    with pytest.raises(GhError, match="permission.*HTTP 403") as error:
        gh.bend_branch_protected("release/v1", 88)
    assert type(error.value) is GhError and "candidate" not in str(error.value) and len(calls) == 1


def test_find_release_pr_is_read_only_scoped_and_revalidates_detail(service):
    gh, replies, calls = service
    replies.extend([[[]], [[pr()]], pr()])
    assert gh.find_release_pr("factory/item", "main") is None
    assert gh.find_release_pr("factory/item", "main") == 7
    assert calls[0] == calls[1] and "--paginate" in calls[0] and "--slurp" in calls[0]
    assert f"{ROOT}/pulls?state=open&head=Acme%3Afactory%2Fitem&base=main&per_page=100" in calls[0]
    assert f"{ROOT}/pulls/7" in calls[2]
    assert all("--method" not in argv for argv in calls)


@pytest.mark.parametrize("case", ["ambiguous", "foreign", "different-ref", "closed", "moved", "redirect", "denied"])
def test_uncertain_pr_recovery_never_returns_an_id_or_a_false_absence(service, case):
    gh, replies, _ = service
    row, detail = pr(), pr()
    if case == "foreign":
        row["head"]["repo"]["full_name"] = "else/project"
    if case == "different-ref":
        row["base"]["ref"] = "other"
    if case == "closed":
        detail["state"] = "closed"
    if case == "moved":
        detail["head"]["sha"] = BASE
    if case == "redirect":
        row["html_url"] = URL.replace("Acme", "fork")
    pages = [[row], [pr(number=9)]] if case == "ambiguous" else [[row]]
    replies.extend([GhError("HTTP 403") if case == "denied" else pages, detail])
    with pytest.raises((GhError, ValueError)):
        gh.find_release_pr("factory/item", "main")
