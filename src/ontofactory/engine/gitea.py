"""Client for the local Gitea server: a token header to http://127.0.0.1:3900 only, paged lists, push by URL.

request() is the one function of this module that opens a connection, and it asks for URL + path only. It refuses a
full URL, takes no URL from a reply, follows no redirect and uses no proxy of the environment, so the token header
reaches no second host. A Gitea object holds one account's token for its life. Its call() refuses a merge path and a
status path, its pages() reads a list to the first empty page, and its push() runs one `git push` to the repository's
URL with the header in git's environment, so the token is in no argument list and the clone gets no remote. That git
process opens a connection of its own, to the same URL.

One module of the package imports this one: lifecycle/crew.py, the card program. tools/gitea_setup.py uses it too,
and the two time limits are set for that tool: the card program sets a shorter one for its calls (Gitea.timeout).
HTTP_TIMEOUT_S limits each socket operation, not a whole call, and a reply has no size limit. A push that
reaches PUSH_TIMEOUT_S returns None for its exit code after git is killed. A helper process of git can go on and
finish that push, so None does not show that nothing arrived. While the server is down, another local process can
listen on the port and get the header.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request

from .claude import on_path

URL = "http://127.0.0.1:3900"
PORT = 3900
ORG = "ontofactory"
BRANCH = "main"
ROLES = ("crew-board", "crew-sync", "crew-author", "crew-review-diff")
STAGE_LABEL = "stage/"  # a label whose name starts with this is the card program's (lifecycle/crew.py)
PERSON_LABEL = "needs/person"
# the 13 labels of a board. The stage names are a copy of STAGES in lifecycle/model.py, which this module does not
# import; a test keeps the two in step
LABELS = tuple(STAGE_LABEL + name for name in (
    "intake", "route", "plan", "decide", "implement", "verify", "pr", "ci", "approve", "merge", "deploy", "smoke",
)) + (PERSON_LABEL,)
# a copy of the list in Runner._git_proc (lifecycle/runner.py), which is local there; a test keeps the two in step
HARDENED = ["-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
            "-c", "maintenance.auto=false", "-c", "gc.auto=0"]
CONFIG_FILES = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")  # git_env() keeps these
HTTP_TIMEOUT_S = 60  # the value of engine/app.py
PUSH_TIMEOUT_S = 600  # a first push sends a whole history


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def http_error_302(self, *args):  # noqa: ANN002
        return None  # no Location is read: the 3xx surfaces as an HTTPError, so the token header goes nowhere else

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302  # the base class binds its own

    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None  # for a status that a later urllib gives to the base class: that one is not followed either


# the empty ProxyHandler keeps a proxy of the environment out of the path
_OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open


class GiteaError(RuntimeError):
    """The server gave no answer or one that cannot be used, or git is missing. The text never holds a header."""

    def __init__(self, text: str, status: int | None = None) -> None:
        super().__init__(text)
        self.status = status  # None: the server gave no answer


def request(method: str, path: str, authorization: str | None = None,
            body: dict | None = None, timeout: float = HTTP_TIMEOUT_S) -> tuple[int, object]:
    """One request for URL + path. Returns (status, data) for each answer of the server, an error status and a
    redirect status included: data is the parsed JSON, else the text, else None for an empty body. Raises GiteaError
    with status None when the server gives no answer or one that ends early. timeout limits each socket operation."""
    # no #: urllib sends nothing after it, so a query that follows it would not reach the server
    if not path.startswith("/") or re.search(r"[\s#\x00-\x1f\x7f-\x9f]", path):
        raise ValueError("a request path starts with / and holds no white space, no control character and no #: "
                         f"{path!r}")
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if authorization:
        headers["Authorization"] = authorization
    req = urllib.request.Request(URL + path, method=method, data=data, headers=headers)
    try:
        try:
            with _OPEN(req, timeout=timeout) as reply:
                status, raw = reply.status, reply.read()
        except urllib.error.HTTPError as exc:  # an error status, or the redirect that the opener does not follow
            status, raw = exc.code, exc.read()
    # a URLError and a timeout are OSErrors too. An answer that ends early is an HTTPException, which is not one
    except (OSError, http.client.HTTPException) as exc:
        reason = str(getattr(exc, "reason", exc))
        if authorization:
            # an error text can echo the header, or its credential alone: the part after the scheme
            for secret in (authorization, authorization.partition(" ")[2]):
                if secret:
                    reason = reason.replace(secret, "***")
        raise GiteaError(f"{method} {path}: no answer from {URL}: {reason}") from None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw)
    except (ValueError, RecursionError):
        return status, raw.decode("utf-8", "replace")


def git_env() -> dict[str, str]:
    """The environment for a git process that must act on the folder it runs in: the factory's, without each
    variable that starts with GIT_, except the three of CONFIG_FILES. GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE name
    another repository, work tree or index, and git follows them before its working directory. The three that stay
    choose the config files that git reads: without them git would read a file that the caller switched off."""
    return {name: value for name, value in os.environ.items()
            if not name.upper().startswith("GIT_") or name.upper() in CONFIG_FILES}


class Gitea:
    """The calls and pushes of one account. The token stays in memory for the life of the object."""

    timeout: float = HTTP_TIMEOUT_S  # of each socket operation of a call; the card program sets a shorter one

    def __init__(self, token: str) -> None:
        if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{40}", token):
            raise ValueError("a Gitea token is 40 lower-case hex characters")  # never the value
        self._token = token
        # the pair of a Basic header and of git's header: Gitea reads its password part as the token
        self._basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        self.calls: list[dict] = []  # {"method", "path", "status"} for each call and each push, never a header

    def call(self, method: str, path: str, body: dict | None = None, basic: bool = False) -> tuple[int, object]:
        """One API call under /api/v1 with the token header, or with the Basic pair, which the token routes need.
        Returns what request() returns: a status such as 401, 404 or 422 is a value, and the caller decides."""
        # the server drops a last slash and a doubled slash before it routes, so an empty segment is no segment
        parts = [part for part in re.split("[?#]", path, maxsplit=1)[0].split("/") if part]
        if ("statuses" in parts or parts[-1:] == ["status"]
                or any(pair == ("pulls", "merge") for pair in zip(parts, parts[2:]))):
            raise ValueError(f"{method} {path}: this client sends no merge call and no status call")
        entry = {"method": method, "path": path, "status": None}
        self.calls.append(entry)  # the status stays None when request raises
        authorization = f"Basic {self._basic}" if basic else f"token {self._token}"
        status, data = request(method, "/api/v1" + path, authorization, body, self.timeout)
        entry["status"] = status
        return status, data

    def pages(self, path: str, basic: bool = False) -> list:
        """Each row of a paged list: GET with limit=50 for page 1, 2, 3 and so on, up to the first empty page."""
        rows, last, page, joint = [], None, 1, "&" if "?" in path else "?"
        while True:
            status, data = self.call("GET", f"{path}{joint}limit=50&page={page}", basic=basic)
            if status != 200 or not isinstance(data, list):
                raise GiteaError(f"GET {path} page {page}: not status 200 with a list (status {status})", status)
            if not data:
                return rows
            if data == last:  # a route that does not read `page` would never send an empty page
                raise GiteaError(f"GET {path} page {page}: the same rows as page {page - 1}", status)
            rows += data
            last, page = data, page + 1

    def push(self, clone, repository: str, refspec: str, options: tuple[str, ...] = ()) -> tuple[int | None, str]:
        """One `git push` of refspec from clone to the repository's URL, with no remote added. Returns (git's exit
        code, the last 2,000 characters of its output with the token masked). The code is None when git ran to
        PUSH_TIMEOUT_S and was killed, which does not show that the push did not arrive."""
        if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", repository) or refspec.startswith("-")
                or re.search(r"\s", refspec) or any(re.search(r"[\r\n]", option) for option in options)):
            raise ValueError("push takes a repository name, a refspec with no white space that is no option, and "
                             "push options with no line break")
        git = on_path("git")
        if not git:
            raise GiteaError("git is not on PATH, so nothing was pushed")
        argv = [git, *HARDENED, "push", *("--push-option=" + option for option in options),
                f"{URL}/{ORG}/{repository}.git", refspec]
        # the header pair and the empty helper of GitHub.git_env for this URL, on git_env() in place of os.environ,
        # and an empty proxy for it: a proxy of the environment or of http.proxy gets no header. A proxy key for a
        # longer URL in a config file that git reads would still win, and trace2 keys there can write the header out
        env = {**git_env(), "GIT_CONFIG_COUNT": "3",
               "GIT_CONFIG_KEY_0": f"http.{URL}/.extraheader",
               "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {self._basic}",
               "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": "",
               "GIT_CONFIG_KEY_2": f"http.{URL}/.proxy", "GIT_CONFIG_VALUE_2": "",
               "GIT_TERMINAL_PROMPT": "0",
               "GIT_ASKPASS": ""}  # empty: git then starts no askpass program, also none of SSH_ASKPASS or core.askPass
        with tempfile.TemporaryFile() as out:  # a file, not a pipe: a process that git started can hold a pipe open
            proc = subprocess.Popen(argv, cwd=clone, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                code = proc.wait(timeout=PUSH_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                code = None
            out.seek(0)
            text = out.read().decode("utf-8", "replace")
        for secret in (self._token, self._basic):  # before the cut: a token that crosses it would stay in part
            text = text.replace(secret, "***")
        self.calls.append({"method": "PUSH", "path": f"{repository} {refspec}", "status": code})
        return code, text[-2000:]
