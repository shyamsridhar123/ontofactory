"""gh CLI wrapper: argument lists only, JSON output, bodies through temp files, every call logged.

With a token (engine/app.py's AppToken), every gh call and every push the runner makes goes as the factory's GitHub
App installation, never as the operator's own sign-in."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import quote, urlencode

ISSUE_FIELDS = "number,title,body,labels,state,url,createdAt,author"
PR_FIELDS = "state,mergedAt,statusCheckRollup,body,url,number,headRefOid"
PASSED = {"SUCCESS", "NEUTRAL", "SKIPPED"}
PENDING = {"", "PENDING", "EXPECTED"}  # CheckRun with no conclusion yet, or StatusContext still waiting
# commit statuses the factory and the mission gate post as records (the factory log, check verdicts,
# the gate's anchor): never CI, so pr_checks_wait leaves them out
RECORD_CONTEXTS = ("ontofactory/", "mission-gate/")
MERGE_METHODS = ("merge", "squash", "rebase")
GH_TIMEOUT_S = 300
CHECK_RUN = "factory-ci"  # the check cell's check run; the ruleset on main requires it from the App
CONCLUSIONS = ("success", "failure")
BEND_CHECK = "ontofactory-bend-ci"
_CHECK_STATUSES = {"queued", "in_progress", "completed", "waiting", "requested", "pending"}
_CHECK_CONCLUSIONS = {None, "action_required", "cancelled", "failure", "neutral", "skipped", "stale",
                      "startup_failure", "success", "timed_out"}
_STATUS_LINE = re.compile(r"HTTP/(?:1\.[01]|2(?:\.0)?|3(?:\.0)?) ([1-5][0-9]{2})(?: [^\r\n]*)?\r?\n")
_HEADERS = re.compile(r"(?:[!#$%&'*+.^_`|~0-9A-Za-z-]+:[^\r\n]*\r?\n)*\r?\n")
_JSON_SPACE = re.compile(r"[ \t\r\n]*")
_BAD_UTF8 = re.compile(r"[\udc80-\udcff]")  # undecodable bytes retained by surrogateescape


def _release_repo(value: str) -> str:
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", value)
            or value.split("/")[1] in (".", "..")):
        raise ValueError("release repository must be a GitHub owner/name")
    return value


def _release_branch(value: str) -> str:
    """A literal branch name, not a fully qualified ref, revision expression or CLI option."""
    if (not isinstance(value, str) or value in {"@", "HEAD"} or value.startswith(("-", "refs/"))
            or value.endswith(".") or ".." in value or "@{" in value or re.search(r"[\x00- \x7f~^:?*\\\[]", value)
            or any(not p or p.startswith(".") or p.endswith(".lock") for p in value.split("/"))):
        raise ValueError("release requires a literal Git branch name")
    return value


def _positive_id(value) -> bool:
    return type(value) is int and value > 0


def _hex(value, size) -> bool:
    return isinstance(value, str) and len(value) == size and bool(re.fullmatch("[0-9a-f]+", value))


def _oid(value) -> str:
    if not _hex(value, 40):
        raise ValueError("expected an exact GitHub commit SHA")
    return value


def _same_name(value, expected) -> bool:
    # GitHub owner and repository names are ASCII and case-insensitive.
    return isinstance(value, str) and value.isascii() and value.lower() == expected.lower()


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


class GhError(RuntimeError):
    """A gh call failed or could not start."""


class GhMergeRejected(GhError):
    """GitHub definitively rejected this PUT. Reconcile the PR before releasing its merge intent."""


def _protocol(detail: str) -> GhError:
    return GhError(f"GitHub Bend protocol failure (HTTP 200): {detail}")


def _fields(obj, *, optional=False, **fields):
    """Validate the evidence projection, not unrelated GitHub fields. JSON booleans are not IDs."""
    if not isinstance(obj, dict):
        raise _protocol("expected an object")
    for key, kinds in fields.items():
        if optional and key not in obj:
            continue
        if type(obj.get(key, ...)) not in (kinds if isinstance(kinds, tuple) else (kinds,)):
            raise _protocol(f"missing or invalid {key}")
    return obj


def _items(values, kind):
    if not isinstance(values, list) or not all(isinstance(v, kind) for v in values):
        raise _protocol("invalid evidence list")
    return values


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _invalid_constant(_):
    raise ValueError("non-JSON constant")


def _pr_identity(pr, repo, n):
    author = _obj(pr.get("user")).get("id")
    if (not _positive_id(n) or not _positive_id(pr.get("number")) or pr["number"] != n or not _positive_id(author)
            or not _same_name(pr.get("html_url"), f"https://github.com/{repo}/pull/{n}")
            or not _same_name(pr.get("url"), f"https://api.github.com/repos/{repo}/pulls/{n}")
            or pr.get("state") not in ("open", "closed")):
        raise GhError("inconsistent GitHub release PR identity or state")
    result = {"number": n, "state": pr["state"], "author_id": author}
    for side in ("head", "base"):
        src = _obj(pr.get(side))
        if not _same_name(_obj(src.get("repo")).get("full_name"), repo):
            raise GhError(f"release PR {side} is not in the selected repository")
        result.update({f"{side}_ref": _release_branch(src.get("ref")), f"{side}_sha": _oid(src.get("sha")),
                       f"{side}_repo": repo})
    return result


def _requires_app(checks, field, app_id):
    for check in _items(checks, dict):
        _fields(check, context=str)
        _fields(check, optional=field == "integration_id", **{field: (int, type(None))})
    named = [c for c in checks if c["context"].lower() == BEND_CHECK]
    return (len(named) == 1 and named[0]["context"] == BEND_CHECK
            and _positive_id(named[0].get(field)) and named[0][field] == app_id)


def _requires_reviews(reviews, stale_flag):
    _fields(reviews, optional=True, required_approving_review_count=int, require_last_push_approval=bool,
            **{stale_flag: bool})
    count = reviews.get("required_approving_review_count")
    return (_positive_id(count) and count <= 10 and reviews.get(stale_flag) is True
            and reviews.get("require_last_push_approval") is True)


def _classic_protects(policy, repo, branch, app_id):
    url = _fields(policy, url=str)["url"]
    prefix = f"https://api.github.com/repos/{repo}/branches/"
    _fields(policy, optional=True, enabled=bool, required_pull_request_reviews=dict, required_status_checks=dict)
    for flag in ("enforce_admins", "allow_force_pushes", "allow_deletions", "allow_fork_syncing"):
        if flag in policy:
            _fields(policy[flag], optional=True, enabled=bool)
    reviews, checks = policy.get("required_pull_request_reviews", {}), policy.get("required_status_checks", {})
    if "required_pull_request_reviews" in policy:
        _fields(reviews, dismiss_stale_reviews=bool)
    bypass = _fields(reviews.get("bypass_pull_request_allowances", {}))
    for kind in ("users", "teams", "apps"):
        _items(bypass.get(kind, []), dict)
    if "required_status_checks" in policy:
        _fields(checks, contexts=list, checks=list)
    _fields(checks, optional=True, strict=bool, enforcement_level=str)
    _items(checks.get("contexts", []), str)
    app_required = _requires_app(checks.get("checks", []), "app_id", app_id)
    reviews_required = _requires_reviews(reviews, "dismiss_stale_reviews")
    return (_same_name(url[:len(prefix)], prefix)
            and url[len(prefix):] in {quote(branch, safe=s) + "/protection" for s in ("", "/")}
            and policy.get("enabled", True) is True and _obj(policy.get("enforce_admins")).get("enabled") is True
            and all(_obj(policy.get(k)).get("enabled") is False for k in ("allow_force_pushes", "allow_deletions"))
            and ("allow_fork_syncing" not in policy or _obj(policy["allow_fork_syncing"]).get("enabled") is False)
            and reviews_required and reviews["required_approving_review_count"] <= 6
            and bypass == {"users": [], "teams": [], "apps": []} and "contexts" in checks
            and checks.get("strict") is True and checks.get("enforcement_level", "everyone") == "everyone" and app_required)


def _protective_rules(rows, app_id):
    rules = {}
    for row in _items(rows, dict):
        kind = _fields(row, type=str)["type"]
        params = _fields(row.get("parameters", {}))
        if "parameters" in row and kind == "pull_request":
            _fields(params, dismiss_stale_reviews_on_push=bool, require_last_push_approval=bool,
                    required_approving_review_count=int)
        if "parameters" in row and kind == "required_status_checks":
            _fields(params, required_status_checks=list, strict_required_status_checks_policy=bool)
        if kind in rules:
            return False
        rules[kind] = params
    checks = rules.get("required_status_checks", {})
    _fields(checks, optional=True, strict_required_status_checks_policy=bool, do_not_enforce_on_create=bool)
    app_required = _requires_app(checks.get("required_status_checks", []), "integration_id", app_id)
    reviews_required = _requires_reviews(rules.get("pull_request", {}), "dismiss_stale_reviews_on_push")
    return ("deletion" in rules and "non_fast_forward" in rules and reviews_required and app_required
            and checks.get("strict_required_status_checks_policy") is True and not checks.get("do_not_enforce_on_create"))


class GitHub:
    def __init__(self, repo: str, gh: str = "gh", token=None) -> None:
        self.repo = repo
        self.gh = gh
        self._host_cwd = None
        self.token = token  # None: gh's own sign-in; a callable: the App installation token each call sets as GH_TOKEN
        self.calls: list[dict] = []  # {"argv": [...], "returncode": int | None}, bodies shown as "<body>"

    def bind_checkout(self, checkout: Path) -> None:
        """Resolve the privileged client outside candidate files before passing it an installation token."""
        checkout = checkout.resolve(strict=True)
        name = Path(self.gh)
        if name.is_absolute():
            paths = [name]
        elif name.name == self.gh:
            program = self.gh + ".exe" if os.name == "nt" and not self.gh.lower().endswith(".exe") else self.gh
            paths = [Path(p) / program for p in os.get_exec_path() if Path(p).is_absolute()]
        else:
            raise ValueError("the host GitHub client cannot be a relative executable path")
        for path in paths:
            resolved = path.resolve()
            if (not path.is_relative_to(checkout) and not resolved.is_relative_to(checkout)
                    and resolved.is_file() and os.access(resolved, os.X_OK)
                    and (os.name != "nt" or resolved.suffix.lower() == ".exe")):
                self.gh, self._host_cwd = str(resolved), str(resolved.parent)
                return
        raise ValueError("a trusted GitHub client outside the candidate checkout is required")

    def issue_view(self, ref: str | int) -> dict:
        return json.loads(self._gh("issue", "view", str(ref), "--json", ISSUE_FIELDS))

    def issue_create(self, title: str, body: str, labels: Sequence[str] = ()) -> str:
        self._ensure_labels(labels)
        return _last_line(self._gh("issue", "create", "--title", title, *_each("--label", labels), body=body))

    def issue_comment(self, ref: str | int, body: str) -> str:
        return _last_line(self._gh("issue", "comment", str(ref), body=body))

    def issue_add_labels(self, ref: str | int, labels: Sequence[str]) -> None:
        self._ensure_labels(labels)
        self._gh("issue", "edit", str(ref), *_each("--add-label", labels))

    def issue_list(self, label: str) -> list[dict]:
        """The open issues that carry label, oldest first: number, url and author."""
        out = self._gh("issue", "list", "--label", label, "--state", "open", "--json", "number,url,author",
                       "--limit", "200")
        return sorted(json.loads(out), key=lambda issue: issue["number"])

    def issue_label_actor(self, ref: str | int, label: str) -> str | None:
        """Who put label on the issue: the actor of its last `labeled` event, None when an `unlabeled` event came
        after it, the label was never put on, or GitHub names no actor. Label names ignore case."""
        number = str(ref).rstrip("/").rsplit("/", 1)[-1].lstrip("#")
        out = self._gh("api", "--paginate", f"repos/{self.repo}/issues/{number}/events", "--jq", ".[]")
        actor = None
        for line in out.splitlines():
            event = json.loads(line)
            if str((event.get("label") or {}).get("name", "")).lower() != label.lower():
                continue
            if event.get("event") == "labeled":
                actor = (event.get("actor") or {}).get("login")
            elif event.get("event") == "unlabeled":
                actor = None
        return actor

    def pr_create(self, head: str, base: str, title: str, body: str) -> str:
        return _last_line(self._gh("pr", "create", "--head", head, "--base", base, "--title", title, body=body))

    def pr_edit(self, ref: str | int, body: str) -> None:
        """Replace the PR body (the receipt must match what verify last proved)."""
        self._gh("pr", "edit", str(ref), body=body)

    def pr_view(self, ref: str | int) -> dict:
        return json.loads(self._gh("pr", "view", str(ref), "--json", PR_FIELDS))

    def _release_api(self, endpoint: str, *args: str):
        return json.loads(self._gh("api", "--hostname", "github.com", f"repos/{_release_repo(self.repo)}/{endpoint}",
                                   *args))

    def _bend_api(self, endpoint: str, *args: str, paginate: bool = False, merge: bool = False,
                  missing_ok: bool = False):
        """Only gh's --include status line is HTTP metadata. Never expose stderr, headers or response text."""
        op = "merge" if merge else "lookup"
        path = f"repos/{_release_repo(self.repo)}" + (f"/{endpoint}" if endpoint else "")
        proc, _ = self._run_gh("api", "--hostname", "github.com", "--include", path,
                               *(["--paginate"] if paginate else []), *args, bend=True)
        # With --include, gh frames each page separately (no --slurp). Decode the JSON to its exact end:
        # splitting on status-looking lines in the response body could turn untrusted text into a rejection.
        text = proc.stdout
        pages, pos = [], 0
        decoder = json.JSONDecoder(object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
        while True:
            line = _STATUS_LINE.match(text, pos)
            if not line:
                reason = "transport failed" if proc.returncode else "protocol failure: no HTTP status"
                raise GhError(f"GitHub Bend {op}: {reason}")
            status = int(line[1])
            headers = _HEADERS.match(text, line.end())
            if not headers:
                raise GhError(f"GitHub Bend {op} protocol failure (HTTP {status}): invalid response headers")
            if missing_ok and status == 404:
                return None
            if merge and status in (405, 409, 422):
                raise GhMergeRejected(f"GitHub Bend merge rejected (HTTP {status})")
            if status != 200:
                reason = "permission failed" if status in (401, 403) else "failed"
                raise GhError(f"GitHub Bend {op} {reason} (HTTP {status})")
            if not paginate and proc.returncode:
                raise GhError(f"GitHub Bend {op} transport failed (HTTP {status})")
            try:
                start = _JSON_SPACE.match(text, headers.end()).end()
                page, end = decoder.raw_decode(text, start)
            except (ValueError, RecursionError):
                raise _protocol("invalid JSON response") from None
            if _BAD_UTF8.search(text, start, end):
                raise _protocol("unreadable response body")
            pages.append(page)
            pos = _JSON_SPACE.match(text, end).end()
            if pos == len(text):
                break
            if not paginate:
                raise _protocol("unexpected trailing data")
        if proc.returncode:
            raise GhError("GitHub Bend lookup failed before pagination completed")
        return pages if paginate else pages[0]

    def merge_bend_pr(self, number: int, head: str) -> None:
        """One synchronous head-pinned squash. A queue, message or uncertain outcome is not a merge."""
        if self.token is None:
            raise GhError("GitHub Bend merge permission failed: a host App token is required")
        if not _positive_id(number):
            raise ValueError("expected a positive PR number")
        result = self._bend_api(f"pulls/{number}/merge", "--method", "PUT", "-f", f"sha={_oid(head)}",
                                "-f", "merge_method=squash", merge=True)
        if not isinstance(result, dict) or result.get("merged") is not True or not _hex(result.get("sha"), 40):
            raise _protocol("Bend merge was not explicitly confirmed")

    def _release_rows(self, endpoint: str) -> Iterator[dict]:
        pages = self._release_api(endpoint, "--paginate", "--slurp")
        if not isinstance(pages, list) or not pages or not all(isinstance(page, list) for page in pages):
            raise GhError("invalid paginated GitHub release response")
        for page in pages:
            for row in page:
                if not isinstance(row, dict):
                    raise GhError("invalid row in paginated GitHub release response")
                yield row

    def release_pr(self, ref: str | int) -> dict:
        """Only same-repository GitHub.com PRs. Never mistake an open PR's test merge for a released commit."""
        repo = _release_repo(self.repo)
        prefix = f"https://github.com/{repo}/pull/"
        match = re.fullmatch(rf"(?:#|{re.escape(prefix)})?([1-9][0-9]*)/?", str(ref), flags=re.ASCII | re.I)
        if not match:
            raise ValueError("release requires a PR number or URL from the selected repository")
        n = int(match[1])
        pr = _obj(self._release_api(f"pulls/{n}"))
        result = _pr_identity(pr, repo, n)
        merged = pr.get("merged")
        if type(merged) is not bool or (merged and result["state"] != "closed"):
            raise GhError("inconsistent GitHub release PR merge state")
        return {**result, "merged": merged, "merge_sha": _oid(pr.get("merge_commit_sha")) if merged else None}

    def find_release_pr(self, head_ref: str, base_ref: str) -> int | None:
        """Recover an interrupted create. Only a successful empty search means absent; uncertainty raises."""
        owner = _release_repo(self.repo).split("/")[0]
        query = urlencode({"state": "open", "head": f"{owner}:{_release_branch(head_ref)}",
                           "base": _release_branch(base_ref), "per_page": 100})
        rows = list(self._release_rows(f"pulls?{query}"))
        if not rows:
            return None
        if len(rows) != 1:
            raise GhError("ambiguous open release PR")
        found = _pr_identity(rows[0], self.repo, rows[0].get("number"))
        if (found["state"], found["head_ref"], found["base_ref"]) != ("open", head_ref, base_ref):
            raise GhError("release PR search returned another branch or a closed PR")
        view = self.release_pr(found["number"])
        if view["merged"] or any(view[k] != v for k, v in found.items()):
            raise GhError("release PR changed during recovery")
        return found["number"]

    def branch_head(self, branch: str, *, missing_ok=False) -> str | None:
        endpoint = f"branches/{quote(_release_branch(branch), safe='')}"
        data = self._bend_api(endpoint, missing_ok=True) if missing_ok else self._release_api(endpoint)
        if missing_ok and data is None:
            return None
        data = _obj(data)
        commit = _obj(data.get("commit"))
        sha = _oid(commit.get("sha"))
        if data.get("name") != branch or not _same_name(
                commit.get("url"), f"https://api.github.com/repos/{self.repo}/commits/{sha}"):
            raise GhError("branch lookup did not return the selected repository and branch")
        return sha

    def branch_contains(self, branch: str, sha: str) -> bool:
        """Only an already-published ancestor of this repository's branch can anchor a qualification log."""
        sha = _oid(sha)
        tip = self.branch_head(branch, missing_ok=True)
        if tip is None or tip == sha:
            return tip == sha
        endpoint = f"compare/{sha}...{tip}"
        comparison = self._bend_api(endpoint + "?per_page=1", missing_ok=True)
        if comparison is None:
            return False
        base = _obj(_obj(comparison).get("merge_base_commit"))
        common = _oid(base.get("sha"))
        root = f"https://api.github.com/repos/{self.repo}/"
        if (not _same_name(comparison.get("url"), root + endpoint)
                or not _same_name(base.get("url"), root + f"commits/{common}")):
            raise _protocol("log comparison did not return the selected repository and heads")
        return common == sha

    def release_review(self, ref: str | int, head: str, *, reviewers: Collection[int], merged_review: int | None = None) -> dict | None:
        """Reduce chronological REST review pages to each account's last decisive review, not its last comment."""
        if not _hex(head, 40) or not reviewers or not all(_positive_id(uid) for uid in reviewers):
            return None
        pr = self.release_pr(ref)
        if (pr["head_sha"] != head or (merged_review is None and pr["state"] != "open")
                or (merged_review is not None and (not _positive_id(merged_review) or not pr["merged"]))):
            return None
        endpoint = f"pulls/{pr['number']}"
        latest, seen = {}, set()
        for row in self._release_rows(f"{endpoint}/reviews?per_page=100"):
            rid, state = row.get("id"), row.get("state")
            if (not _positive_id(rid) or rid in seen or not _same_name(
                    row.get("pull_request_url"), f"https://api.github.com/repos/{self.repo}/{endpoint}")):
                return None
            seen.add(rid)
            if state in ("COMMENTED", "PENDING"):
                continue
            uid = _obj(row.get("user")).get("id")
            if not _positive_id(uid) or state not in ("APPROVED", "DISMISSED", "CHANGES_REQUESTED"):
                return None
            latest[uid] = row
        if any(row["state"] == "CHANGES_REQUESTED" for row in latest.values()):
            return None
        for uid, row in latest.items():
            user = row["user"]
            login = user.get("login")
            if (row["state"] == "APPROVED" and uid in reviewers and uid != pr["author_id"]
                    and (merged_review is None or row["id"] == merged_review)
                    and row.get("commit_id") == head and user.get("type") == "User"
                    and isinstance(login, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", login)):
                if self.release_pr(pr["number"]) == pr:
                    return {"id": row["id"], "user_id": uid, "login": login, "commit": head}
                break
        return None

    def bend_private_pilot(self, base_branch: str, repository_id: int) -> bool:
        """Confirm a pinned private sandbox, never infer an exception from missing rules or a 403."""
        if not _positive_id(repository_id):
            return False
        branch = _release_branch(base_branch)
        data = _fields(self._bend_api(""), id=int, full_name=str, url=str, private=bool, visibility=str,
                       archived=bool, disabled=bool, default_branch=str)
        return (data["id"] == repository_id and _same_name(data["full_name"], self.repo)
                and _same_name(data["url"], f"https://api.github.com/repos/{self.repo}")
                and data["private"] and data["visibility"] == "private"
                and not data["archived"] and not data["disabled"]
                and _release_branch(data["default_branch"]) != branch)

    def bend_branch_protected(self, base_branch: str, app_id: int) -> bool:
        """Read-only preflight; a URL, branch `protected` bit or green status is not a protection policy.

        Accept a complete classic policy enforced on admins with explicit empty user/team/app bypass lists,
        or one active repository ruleset targeting this single literal ref, with a visible empty bypass list
        and matching effective rules. Both must forbid deletion/force-push, require an approving review,
        stale dismissal, last-push approval and the strict, named App check. Do not combine partial policies
        or infer no bypass from redacted fields. Human account/commit identity still needs release_review.
        False means insufficient policy; unreadable or unavailable evidence raises GhError.
        """
        if not _positive_id(app_id):
            return False
        try:
            branch = quote(_release_branch(base_branch), safe="")
        except ValueError:
            return False
        groups = {}
        for page in self._bend_api(f"rules/branches/{branch}?per_page=100", paginate=True):
            for row in _items(page, dict):
                _fields(row, ruleset_id=int, type=str, ruleset_source_type=str, ruleset_source=str)
                rid, source_type = row["ruleset_id"], row["ruleset_source_type"]
                if rid <= 0 or source_type not in ("Repository", "Organization", "Enterprise"):
                    raise _protocol("invalid effective ruleset identity")
                if source_type == "Repository":
                    if not _same_name(row["ruleset_source"], self.repo):
                        return False
                    groups.setdefault(rid, []).append(row)
        for rid, rows in groups.items():
            if not _protective_rules(rows, app_id):
                continue
            policy = _fields(self._bend_api(f"rulesets/{rid}?includes_parents=false"), id=int, source=str, enforcement=str)
            _fields(policy, optional=True, target=str, source_type=str, current_user_can_bypass=str,
                    conditions=(dict, type(None)))
            _items(policy.get("bypass_actors", []), dict)
            conditions = policy.get("conditions") or {}
            if "ref_name" in conditions:
                refs = _fields(conditions["ref_name"], include=list, exclude=list)
                for key in ("include", "exclude"):
                    _items(refs[key], str)
            rules_required = _protective_rules(policy.get("rules", []), app_id)
            if (policy["id"] == rid and policy.get("target") == "branch" and policy.get("source_type") == "Repository"
                    and _same_name(policy["source"], self.repo) and policy["enforcement"] == "active"
                    and policy.get("bypass_actors") == [] and policy.get("current_user_can_bypass", "never") == "never"
                    and conditions == {"ref_name": {"include": [f"refs/heads/{base_branch}"], "exclude": []}}
                    and rules_required):
                return True
        return _classic_protects(self._bend_api(f"branches/{branch}/protection"), self.repo, base_branch, app_id)

    def _bend_check_identity(self, run, head, rid, app_id):
        return (_positive_id(rid) and _positive_id(run.get("id")) and run["id"] == rid
                and _same_name(run.get("url"), f"https://api.github.com/repos/{self.repo}/check-runs/{rid}")
                and run.get("head_sha") == head and run.get("name") == BEND_CHECK
                and _positive_id(_obj(run.get("app")).get("id")) and run["app"]["id"] == app_id)

    def start_bend_check(self, head: str, app_id: int) -> int:
        """A new attempt starts pending, so a failed repeat is not represented by an older green check."""
        if self.token is None:
            raise GhError("publishing Bend release evidence requires a host App token")
        if not _hex(head, 40) or not _positive_id(app_id):
            raise ValueError("expected an exact commit and App ID")
        run = _obj(self._release_api("check-runs", "--method", "POST", "-f", f"name={BEND_CHECK}",
                                     "-f", f"head_sha={head}", "-f", "status=in_progress"))
        rid = run.get("id")
        if not self._bend_check_identity(run, head, rid, app_id) or run.get("status") != "in_progress":
            raise GhError("GitHub did not start the expected Bend App check")
        return rid

    def finish_bend_check(self, head: str, run_id: int, app_id: int, ci_sha256: str | None) -> None:
        if self.token is None:
            raise GhError("publishing Bend release evidence requires a host App token")
        if (not _hex(head, 40) or not _positive_id(run_id) or not _positive_id(app_id)
                or (ci_sha256 is not None and not _hex(ci_sha256, 64))):
            raise ValueError("invalid Bend check completion pins")
        verdict = "failure" if ci_sha256 is None else "success"
        pin = [] if ci_sha256 is None else ["-f", f"external_id={ci_sha256}"]
        run = _obj(self._release_api(f"check-runs/{run_id}", "--method", "PATCH", "-f", "status=completed",
                                     "-f", f"conclusion={verdict}", *pin))
        if (not self._bend_check_identity(run, head, run_id, app_id) or run.get("status") != "completed"
                or run.get("conclusion") != verdict or (ci_sha256 is not None and run.get("external_id") != ci_sha256)):
            raise GhError("GitHub check completion did not match the host verdict")

    def bend_check_matches(self, head: str, run_id: int, app_id: int, ci_sha256: str) -> bool:
        """Match both the pinned run and the latest named App run. Lookup/protocol failure is not a mismatch."""
        if not (_positive_id(run_id) and _positive_id(app_id) and _hex(head, 40) and _hex(ci_sha256, 64)):
            return False

        def accepted(row):
            _fields(row, id=int, url=str, head_sha=str, name=str, status=str, conclusion=(str, type(None)),
                    app=(dict, type(None)), external_id=(str, type(None)))
            if (not _positive_id(row["id"]) or not _hex(row["head_sha"], 40) or
                    (row["app"] is not None and not _positive_id(_fields(row["app"], id=int)["id"]))):
                raise _protocol("invalid check run identity")
            if row["status"] not in _CHECK_STATUSES or row["conclusion"] not in _CHECK_CONCLUSIONS:
                raise _protocol("invalid check run state")
            return (self._bend_check_identity(row, head, run_id, app_id) and row.get("external_id") == ci_sha256
                    and row.get("status") == "completed" and row.get("conclusion") == "success")

        if not accepted(self._bend_api(f"check-runs/{run_id}")):
            return False
        query = urlencode({"check_name": BEND_CHECK, "app_id": app_id, "filter": "latest", "per_page": 2})
        latest = _fields(self._bend_api(f"commits/{head}/check-runs?{query}"), total_count=int, check_runs=list)
        rows = latest["check_runs"]
        if len(rows) != min(latest["total_count"], 2):
            raise _protocol("inconsistent latest check run count")
        return [accepted(row) for row in rows] == [True]

    def pr_checks_wait(self, ref: str | int, timeout_s: float = 1800, poll_s: float = 30,
                       head: str | None = None) -> tuple[bool | None, list]:
        """Poll pr_view until an Actions check run exists and every check has a conclusion, on the PR head
        `head` when one is given, or until timeout_s passes. Returns (passed, the checks without
        RECORD_CONTEXTS statuses), with passed None when the wait timed out: no verdict, not a failed round.

        A PR with no check run yet keeps polling: CI that has not registered must never read as green, and
        neither may a status the factory posted itself, or the finished checks of the head before a push.
        """
        deadline = monotonic() + timeout_s
        while True:
            view = self.pr_view(ref)
            checks = [c for c in view.get("statusCheckRollup") or []
                      if not str(c.get("context") or "").startswith(RECORD_CONTEXTS)]
            ran = any(c.get("__typename") == "CheckRun" for c in checks)
            done = ran and not any(_outcome(c) in PENDING for c in checks)
            if done and head in (None, view.get("headRefOid")):
                return all(_outcome(c) in PASSED for c in checks), checks
            if monotonic() >= deadline:
                return None, checks
            sleep(poll_s)

    def status(self, sha: str, context: str, description: str, state: str = "success", *, github_com=False) -> None:
        """Post a commit status on sha. GitHub keeps every status and has no endpoint to delete one."""
        self._gh("api", *(("--hostname", "github.com") if github_com else ()), "--method", "POST",
                 f"repos/{self.repo}/statuses/{sha}", "-f", f"state={state}",
                 "-f", f"context={context}", "-f", f"description={description}")

    def check_run(self, sha: str, conclusion: str, title: str, summary: str, name: str = CHECK_RUN) -> None:
        """Post a completed check run on sha. GitHub takes check runs from an App only, so this needs the token."""
        if conclusion not in CONCLUSIONS:
            raise ValueError(f"conclusion must be one of {CONCLUSIONS}, got {conclusion!r}")
        self._gh("api", "--method", "POST", f"repos/{self.repo}/check-runs", "-f", f"name={name}",
                 "-f", f"head_sha={sha}", "-f", "status=completed", "-f", f"conclusion={conclusion}",
                 "-f", f"output[title]={title}", "-f", f"output[summary]={summary}")

    def git_env(self) -> dict[str, str] | None:
        """The environment for a git push as the App: an Authorization header for https://github.com/ set through
        GIT_CONFIG_*, never argv, with no credential helper or prompt to fall back on. None without a token."""
        if self.token is None:
            return None
        basic = base64.b64encode(f"x-access-token:{self._token()}".encode()).decode()
        return {**os.environ, "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}", "GIT_CONFIG_KEY_1": "credential.helper",
                "GIT_CONFIG_VALUE_1": "", "GIT_TERMINAL_PROMPT": "0"}

    def pr_comment(self, ref: str | int, body: str) -> str:
        return _last_line(self._gh("pr", "comment", str(ref), body=body))

    def pr_merge(self, ref: str | int, method: str = "squash", delete_branch: bool = True,
                 match_head_commit: str | None = None) -> None:
        """Merge; with match_head_commit, gh refuses when the PR head moved past that commit."""
        if method not in MERGE_METHODS:
            raise ValueError(f"merge method must be one of {MERGE_METHODS}, got {method!r}")
        self._gh("pr", "merge", str(ref), f"--{method}", *(["--delete-branch"] if delete_branch else []),
                 *(["--match-head-commit", match_head_commit] if match_head_commit else []))

    def _ensure_labels(self, labels: Sequence[str]) -> None:
        if not labels:
            return
        listed = json.loads(self._gh("label", "list", "--json", "name", "--limit", "1000"))
        existing = {label["name"].lower() for label in listed}  # GitHub label names ignore case
        for label in labels:
            if label.lower() not in existing:
                self._gh("label", "create", label)
                existing.add(label.lower())

    def _gh(self, *args: str, body: str | None = None) -> str:
        proc, shown = self._run_gh(*args, body=body)
        if proc.returncode != 0:
            raise GhError(f"{shown} exited {proc.returncode}: {proc.stderr.strip()[-500:]}")
        return proc.stdout

    def _run_gh(self, *args: str, body: str | None = None, bend: bool = False):
        with _body_file(body) as path:
            scope = [] if args[0] == "api" else ["--repo", self.repo]  # gh api names the repo in its endpoint
            argv = [self.gh, *args, *scope, *(["--body-file", path] if path else [])]
            entry = {"argv": ["<body>" if a == path else a for a in argv], "returncode": None}
            self.calls.append(entry)
            shown = " ".join(entry["argv"])
            env = None
            if self.token is not None:
                # AppToken is minted for github.com. A user's Enterprise CLI preference must not redirect it.
                env = {**os.environ, "GH_TOKEN": self._token(shown, bend=bend), "GH_HOST": "github.com",
                       "GH_PROMPT_DISABLED": "1"}
                env.pop("GH_DEBUG", None)
            try:
                proc = subprocess.run(
                    argv, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                    errors="surrogateescape" if bend else "replace",
                    timeout=GH_TIMEOUT_S, env=env, cwd=self._host_cwd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                if bend:
                    raise GhError("GitHub Bend lookup/transport failed: gh did not complete") from None
                raise GhError(f"{shown}: {exc}") from exc
        entry["returncode"] = proc.returncode
        return proc, shown

    def _token(self, shown: str = "git push", *, bend: bool = False) -> str:
        try:
            token = self.token()
            if bend and (not isinstance(token, str) or not re.fullmatch("[!-~]+", token)):
                raise ValueError("invalid App installation token")
            return token
        except Exception as exc:
            if bend:
                status = f" (HTTP {exc.code})" if isinstance(exc, HTTPError) and type(exc.code) is int else ""
                raise GhError(f"GitHub Bend permission failed: no App installation token{status}") from None
            if not isinstance(exc, (OSError, ValueError, KeyError)):
                raise
            raise GhError(f"{shown}: no App installation token: {type(exc).__name__}: {exc}") from exc


@contextmanager
def _body_file(body: str | None) -> Iterator[str | None]:
    """Write body to a temp file for --body-file so it never travels in argv; delete it afterwards."""
    if body is None:
        yield None
        return
    fd, path = tempfile.mkstemp(prefix="ontofactory-gh-", suffix=".md")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body.encode("utf-8"))
        yield path
    finally:
        os.unlink(path)


def _each(flag: str, values: Sequence[str]) -> list[str]:
    return [part for value in values for part in (flag, value)]


def _outcome(check: dict) -> str:
    return str(check.get("conclusion") or check.get("state") or "").upper()


def _last_line(out: str) -> str:
    return out.strip().rsplit("\n", 1)[-1]
