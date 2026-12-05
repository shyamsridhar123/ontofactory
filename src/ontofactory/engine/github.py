"""gh CLI wrapper: argument lists only, JSON output, bodies through temp files, every call logged.

With a token (engine/app.py's AppToken), every gh call and every push the runner makes goes as the factory's GitHub
App installation, never as the operator's own sign-in."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from time import monotonic, sleep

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


class GhError(RuntimeError):
    """A gh call failed or could not start. The message has the argv (no bodies) and gh's stderr."""


class GitHub:
    def __init__(self, repo: str, gh: str = "gh", token=None) -> None:
        self.repo = repo
        self.gh = gh
        self.token = token  # None: gh's own sign-in; a callable: the App installation token each call sets as GH_TOKEN
        self.calls: list[dict] = []  # {"argv": [...], "returncode": int | None}, bodies shown as "<body>"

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

    def status(self, sha: str, context: str, description: str, state: str = "success") -> None:
        """Post a commit status on sha. GitHub keeps every status and has no endpoint to delete one."""
        self._gh("api", "--method", "POST", f"repos/{self.repo}/statuses/{sha}", "-f", f"state={state}",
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
        with _body_file(body) as path:
            scope = [] if args[0] == "api" else ["--repo", self.repo]  # gh api names the repo in its endpoint
            argv = [self.gh, *args, *scope, *(["--body-file", path] if path else [])]
            entry = {"argv": ["<body>" if a == path else a for a in argv], "returncode": None}
            self.calls.append(entry)
            shown = " ".join(entry["argv"])
            env = None if self.token is None else {**os.environ, "GH_TOKEN": self._token(shown)}
            try:
                proc = subprocess.run(
                    argv, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                    timeout=GH_TIMEOUT_S, env=env,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise GhError(f"{shown}: {exc}") from exc
        entry["returncode"] = proc.returncode
        if proc.returncode != 0:
            raise GhError(f"{shown} exited {proc.returncode}: {proc.stderr.strip()[-500:]}")
        return proc.stdout


    def _token(self, shown: str = "git push") -> str:
        try:
            return self.token()
        except (OSError, ValueError, KeyError) as exc:  # urllib's errors are OSErrors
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
