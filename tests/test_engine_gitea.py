"""The client for the local Gitea server (engine/gitea.py): each request goes to the one fixed host with no redirect
and no proxy, a call carries the token header and its record holds no secret, the client refuses a merge path and a
status path, and a push runs git by URL with the header in git's environment. No test opens a connection or starts
git: FakeOpen stands in for the opener and FakePopen for the git process."""

import ast
import base64
import http.client
import inspect
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from ontofactory import cli
from ontofactory.engine import gitea
from ontofactory.engine.gitea import Gitea, GiteaError
from ontofactory.lifecycle.model import STAGES
from ontofactory.lifecycle.runner import Runner

TOKEN = "0a1b2c3d" * 5  # 40 hex characters, built from pieces so that this file holds no token
BASIC = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
API = "http://127.0.0.1:3900/api/v1"
REPO = "/repos/ontofactory/demo"
SRC = Path(__file__).resolve().parents[1] / "src"


class FakeReply:
    """One answer as the opener hands it back. A body that is an error is raised by read()."""

    def __init__(self, status, body=b""):
        self.status, self.body = status, body

    def read(self):
        if isinstance(self.body, BaseException):
            raise self.body
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpen:
    """Stands in for gitea._OPEN: records each (request, timeout) and plays its answers in order. An answer is
    (status, body), or an error to raise: an HTTPError for an error status, a URLError when nothing answers."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, req, timeout=None):
        self.calls.append((req, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return FakeReply(*answer)


class FakePopen:
    """Stands in for subprocess.Popen in the module: records each launch, writes text to the file that takes git's
    output, and ends with code. With hang, its first wait raises TimeoutExpired, as a git that runs to the limit."""

    def __init__(self, text="", code=0, hang=False):
        self.text, self.code, self.hang = text, code, hang
        self.calls, self.events = [], []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        kwargs["stdout"].write(self.text if isinstance(self.text, bytes) else self.text.encode("utf-8"))
        return self

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        if self.hang:
            self.hang = False
            raise subprocess.TimeoutExpired("git", timeout)
        return self.code

    def kill(self):
        self.events.append(("kill",))


class Stalled(io.BytesIO):
    """The body of a reply whose read runs into the socket's time limit."""

    def read(self, *args):
        raise TimeoutError("the read timed out")


@pytest.fixture
def fake_open(monkeypatch):
    def install(*answers):
        fake = FakeOpen(*answers)
        monkeypatch.setattr(gitea, "_OPEN", fake)
        return fake

    return install


@pytest.fixture
def fake_git(monkeypatch):
    def install(text="", code=0, hang=False):
        proc = FakePopen(text, code, hang)
        monkeypatch.setattr(gitea, "on_path", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(gitea.subprocess, "Popen", proc)
        return proc

    return install


def answer(data=None, status=200):
    """A (status, body) answer with data as its JSON body, or with an empty body for None."""
    return status, b"" if data is None else json.dumps(data).encode("utf-8")


def refusal(status, body=b""):
    """What urllib raises for an error status, and for a redirect that the opener does not follow."""
    return urllib.error.HTTPError(gitea.URL, status, "refused", {}, io.BytesIO(body))


def paths(fake):
    return [req.full_url.removeprefix(API) for req, _ in fake.calls]


def fresh_python(code, *args):
    """Run code in a new Python process, which gets this checkout's src folder as its first argument."""
    return subprocess.run([sys.executable, "-I", "-B", "-c", code, str(SRC), *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_request_goes_to_the_fixed_host(fake_open):
    """The host and the port are constants of the module, and a path cannot move a request off them: a second host
    in a path stays a part of the path."""
    fake = fake_open(answer({}), answer({}), answer([]), answer({}), answer({}))
    client = Gitea(TOKEN)
    gitea.request("GET", "/api/healthz")
    client.call("POST", "/orgs", {"username": "ontofactory"})
    client.pages("/orgs/ontofactory/teams")
    gitea.request("GET", "//example.invalid/api/v1/version")
    gitea.request("GET", "/@example.invalid/api/v1/version")
    assert gitea.URL == f"http://127.0.0.1:{gitea.PORT}" == "http://127.0.0.1:3900"
    assert len(fake.calls) == 5 and fake.calls[0][0].get_header("Authorization") is None  # none given, none sent
    for req, timeout in fake.calls:
        assert req.full_url.startswith("http://127.0.0.1:3900/") and req.host == "127.0.0.1:3900"
        assert timeout == gitea.HTTP_TIMEOUT_S == 60


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_the_opener_follows_no_redirect_and_uses_no_proxy(monkeypatch, status):
    """The real opener, which no fake has replaced here. Its one redirect handler reads no Location and follows
    nothing, so each 3xx comes back as its status and the token header goes to no second URL, also when the Location
    is no URL that urllib can parse. The handler also gives no request for a redirect, which holds for a status that
    a later urllib gives to the base class. The opener holds no proxy handler."""
    opener = gitea._OPEN.__self__
    monkeypatch.setattr(opener, "open", lambda *args, **kwargs: pytest.fail("the opener followed a redirect"))
    req = urllib.request.Request(gitea.URL + "/user/login")
    for location in ("http://example.invalid/stolen", "http://[bad"):
        with pytest.raises(urllib.error.HTTPError) as raised:  # what request() turns into (status, data)
            opener.error("http", req, io.BytesIO(b""), status, "Moved", {"location": location})
        assert raised.value.code == status
    handlers = opener.handlers
    assert gitea._NoRedirect().redirect_request(req, None, status, "Moved", {}, "http://example.invalid/") is None
    assert [type(h) for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler)] == [gitea._NoRedirect]
    assert not any(isinstance(h, urllib.request.ProxyHandler) for h in handlers)


PROXY_CHILD = """
import sys, urllib.request
sys.path.insert(0, sys.argv[1])
from ontofactory.engine import gitea

def proxied(opener):
    return any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers)

print(proxied(urllib.request.build_opener()), proxied(gitea._OPEN.__self__))
"""


def test_a_proxy_in_the_environment_stays_out_of_the_opener(monkeypatch):
    """On a machine with no proxy set, urllib leaves its own proxy handler out of every opener, so the test above
    passes with and without the empty ProxyHandler. A new process with http_proxy set shows the rule: urllib's
    default opener there has a proxy handler, and the client's has none. Neither opener is used."""
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    proc = fresh_python(PROXY_CHILD)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True", "False"]


@pytest.mark.parametrize("path", [
    "http://127.0.0.1:3900/api/v1/version",  # a full URL
    "api/v1/version",  # no first slash
    "/api/v1/repos/a b",  # a space
    "/api/v1/version\nHost: example.invalid",  # a line break
    "/api/v1/version\x00",  # a control character that is no white space
    "/api/v1/version\x7f",
    "/api/v1/users/crew-admin/tokens#top",  # urllib would send no query after the #
    "",
])
def test_request_refuses_a_path_that_is_not_a_path(fake_open, path):
    fake = fake_open(answer({}))
    with pytest.raises(ValueError, match="request path"):
        gitea.request("GET", path, f"token {TOKEN}")
    assert fake.calls == []


def test_request_returns_an_error_status_as_a_value(fake_open):
    """urllib raises HTTPError for an error status and for the redirect that the opener does not follow. Each comes
    back as (status, data), where data is the parsed JSON, else the text, else None for an empty body."""
    fake_open(refusal(404, b'{"message": "The target couldn\'t be found."}'), refusal(302),
              refusal(502, b"<html>bad gateway</html>"), answer(None, 204), (200, b"\xff is no JSON"),
              (200, b"[" * 100_000))
    assert gitea.request("GET", "/api/v1/users/crew-board") == (404, {"message": "The target couldn't be found."})
    assert gitea.request("GET", "/explore/repos") == (302, None)
    assert gitea.request("GET", "/api/v1/version") == (502, "<html>bad gateway</html>")
    assert gitea.request("DELETE", "/api/v1/users/crew-admin/tokens/3") == (204, None)
    assert gitea.request("GET", "/api/healthz") == (200, "\ufffd is no JSON")
    assert gitea.request("GET", "/api/v1/version") == (200, "[" * 100_000)  # nested too deep for the JSON parser


def test_request_raises_when_the_server_does_not_answer(fake_open):
    """No answer is a GiteaError with status None that names the method, the path and the reason: a refused
    connection, a time limit before the answer, a time limit in the body of an answer or of an error status, a
    connection that the server resets before the answer or in its body, another OSError, and an answer that ends
    before its length, which is no OSError.
    The text never holds the header, in the token form and in the Basic form, also when the reason echoes it, and a
    printed traceback shows no earlier error that holds it."""
    token, basic = f"token {TOKEN}", f"Basic {BASIC}"
    for header, problem, reason in (
            (token, urllib.error.URLError(ConnectionRefusedError(10061, "actively refused")), "actively refused"),
            (token, TimeoutError("timed out"), "timed out"),
            (token, (200, TimeoutError("the read timed out")), "the read timed out"),
            (token, urllib.error.HTTPError(gitea.URL, 502, "Bad Gateway", {}, Stalled()), "the read timed out"),
            (token, ConnectionResetError(10054, "reset by the server"), "reset by the server"),
            (token, (200, ConnectionResetError(10054, "reset in the body")), "reset in the body"),
            (token, OSError("a plain OSError"), "a plain OSError"),
            (token, (200, http.client.IncompleteRead(b"half", 96)), "IncompleteRead(4 bytes read, 96 more expected)"),
            (token, http.client.RemoteDisconnected("closed with no answer"), "closed with no answer"),
            (token, urllib.error.URLError(f"echo of Authorization: {token}"), "echo of Authorization: ***"),
            (basic, urllib.error.URLError(f"echo of Authorization: {basic}"), "echo of Authorization: ***")):
        fake_open(problem)
        with pytest.raises(GiteaError) as raised:
            gitea.request("POST", "/api/v1/orgs", header, {"username": "ontofactory"})
        text = str(raised.value)
        assert raised.value.status is None and "POST /api/v1/orgs" in text and reason in text
        assert header not in text and TOKEN not in text and BASIC not in text
        assert isinstance(raised.value, RuntimeError)
        printed = "".join(traceback.format_exception(raised.value))
        assert TOKEN not in printed and BASIC not in printed


def test_the_reason_of_a_call_with_no_answer_holds_no_bare_token_and_no_bare_pair(fake_open):
    """The reason can hold text that the server sent, such as a status line that http.client could not read. So after
    the whole value of the header, its credential part is masked too, the text after its first space: the bare token
    of a token header and the bare pair of a Basic header. Each occurrence is masked: a reason can hold the bare
    token or the bare pair two times. A header with no space has no such part, and a call with no credential leaves
    the reason as it is."""
    for header, sent, masked in (
            (f"token {TOKEN}", f"{TOKEN} and token {TOKEN}", "*** and ***"),
            (f"Basic {BASIC}", f"{BASIC} and Basic {BASIC}", "*** and ***"),
            (f"token {TOKEN}", f"{TOKEN} and {TOKEN}", "*** and ***"),
            (f"Basic {BASIC}", f"{BASIC} and {BASIC}", "*** and ***"),
            ("opaque", "opaque and more", "*** and more"),
            (None, f"{TOKEN} and more", f"{TOKEN} and more")):
        fake_open(http.client.BadStatusLine(f"the server sent {sent}"))
        with pytest.raises(GiteaError) as raised:
            gitea.request("GET", "/api/v1/version", header)
        text = f"GET /api/v1/version: no answer from http://127.0.0.1:3900: the server sent {masked}"
        assert str(raised.value) == text and raised.value.status is None


def test_a_client_gives_each_request_its_time_limit_and_a_subclass_sets_another(fake_open):
    """Gitea.timeout limits each socket operation of a call. It is 60 s, the default of request(), so the calls of
    the setup tool keep their limit. The client of the card program is a subclass with a shorter one, and each of its
    requests reaches the opener with that value, the pages of a list too."""
    class Short(Gitea):
        timeout = 10

    fake = fake_open(*[answer({}), answer([{"id": 1}]), answer([])] * 2, answer({}), answer({}))
    for client in (Gitea(TOKEN), Short(TOKEN)):
        client.call("GET", "/version")
        client.pages("/orgs/ontofactory/teams")
    gitea.request("GET", "/api/healthz")
    gitea.request("GET", "/api/healthz", timeout=5)
    assert [timeout for _, timeout in fake.calls] == [60, 60, 60, 10, 10, 10, 60, 5]
    assert Gitea.timeout == gitea.HTTP_TIMEOUT_S == 60


def test_gitea_refuses_a_token_that_is_not_40_hex():
    """A Gitea token is 20 random bytes in lower-case hex. The error never holds the value, which can be a real
    token with a line break after it, as a token file has."""
    for value in (TOKEN[:39], TOKEN + "0", TOKEN.upper(), "g" + TOKEN[1:], TOKEN + "\n", f"token {TOKEN}", None,
                  TOKEN.encode()):
        with pytest.raises(ValueError) as raised:
            Gitea(value)
        assert TOKEN[:8] not in str(raised.value).lower()
    assert Gitea(TOKEN)._token == TOKEN


def test_call_sends_the_token_header_under_api_v1(fake_open):
    fake = fake_open(answer({"version": "28.5.0"}), answer({"id": 7}, 201), answer({}))
    client = Gitea(TOKEN)
    assert client.call("GET", "/version") == (200, {"version": "28.5.0"})
    assert client.call("POST", "/orgs", {"username": "ontofactory"}) == (201, {"id": 7})
    assert client.call("PATCH", REPO, {}) == (200, {})
    get, post, patch = (req for req, _ in fake.calls)
    assert get.full_url == "http://127.0.0.1:3900/api/v1/version" and get.get_method() == "GET"
    assert get.get_header("Authorization") == f"token {TOKEN}" and get.get_header("Accept") == "application/json"
    assert get.data is None and get.get_header("Content-type") is None
    assert post.full_url == "http://127.0.0.1:3900/api/v1/orgs" and post.get_method() == "POST"
    assert json.loads(post.data.decode("utf-8")) == {"username": "ontofactory"}
    assert post.get_header("Content-type") == "application/json"
    assert post.get_header("Authorization") == f"token {TOKEN}"
    assert patch.data == b"{}" and patch.get_header("Content-type") == "application/json"  # an empty object is a body


def test_call_with_basic_sends_the_basic_pair(fake_open):
    """The token routes take a Basic header only. Gitea reads the password part of the pair as a token."""
    fake = fake_open(answer([{"id": 3, "name": "setup"}]), answer([]), answer(None, 204))
    client = Gitea(TOKEN)
    assert client.pages("/users/crew-admin/tokens", basic=True) == [{"id": 3, "name": "setup"}]
    assert client.call("DELETE", "/users/crew-admin/tokens/3", basic=True) == (204, None)
    assert [req.get_header("Authorization") for req, _ in fake.calls] == [f"Basic {BASIC}"] * 3
    assert [req.get_method() for req, _ in fake.calls] == ["GET", "GET", "DELETE"]


@pytest.mark.parametrize("path, refused", [
    (REPO + "/pulls/7/merge", True),
    (REPO + "/statuses/c0ffee", True),
    (REPO + "/commits/c0ffee/statuses?limit=50&page=1", True),
    (REPO + "/commits/c0ffee/status", True),
    # the server drops a last slash and a doubled slash before it routes, and urllib sends no fragment
    (REPO + "/pulls/7/merge/", True),
    (REPO + "/pulls//7//merge", True),
    (REPO + "/commits/c0ffee/status/", True),
    (REPO + "/pulls/7/merge#", True),
    (REPO + "/pulls/7/merge?x=1", True),
    # no merge path and no status path: a pull request, its reviews, a name that only starts so, and a query string
    (REPO + "/pulls/7", False),
    (REPO + "/pulls/7/reviews", False),
    (REPO + "/branches/merge-status", False),
    ("/repos/ontofactory/statuses-demo", False),
    (REPO + "/issues?q=pulls/7/merge&labels=statuses/status", False),
    # the same words in another place: a branch named merge, and a repository named status with a segment after it
    (REPO + "/branches/merge", False),
    ("/repos/ontofactory/status/branches", False),
])
def test_call_refuses_a_merge_path_and_a_status_path_before_any_request(fake_open, path, refused):
    """The client has no merge call and no status call: a segment `merge` right after pulls/<index>, a segment
    `statuses`, or a last segment `status` is refused before any request, with each method: the server routes GET
    and DELETE on the merge path too. The query string is not part of the test."""
    fake = fake_open(answer({}))
    client = Gitea(TOKEN)
    if refused:
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            with pytest.raises(ValueError, match="no merge call and no status call"):
                client.call(method, path, {"do": "merge"})
        assert client.calls == [] and fake.calls == []
    else:
        assert client.call("POST", path, {"do": "merge"}) == (200, {})
        assert paths(fake) == [path]


def test_calls_record_method_path_and_status_and_no_token(fake_open):
    """One record for each call: the method, the path and the status, and no header and no body. A call that got no
    answer keeps status None, and the error goes on to the caller."""
    fake_open(answer({"version": "28.5.0"}), refusal(404, b'{"message": "not found"}'),
              urllib.error.URLError(ConnectionRefusedError(10061, "actively refused")))
    client = Gitea(TOKEN)
    client.call("GET", "/version")
    client.call("GET", "/users/crew-board", basic=True)
    with pytest.raises(GiteaError):
        client.call("POST", "/orgs", {"username": "ontofactory", "note": TOKEN})
    assert client.calls == [{"method": "GET", "path": "/version", "status": 200},
                            {"method": "GET", "path": "/users/crew-board", "status": 404},
                            {"method": "POST", "path": "/orgs", "status": None}]
    assert TOKEN not in repr(client.calls) and BASIC not in repr(client.calls)


def test_pages_reads_until_an_empty_page(fake_open):
    rows = [{"id": n} for n in range(53)]
    fake = fake_open(answer(rows[:50]), answer(rows[50:]), answer([]), answer([{"number": 1}]), answer([]))
    client = Gitea(TOKEN)
    assert client.pages("/orgs/ontofactory/teams") == rows
    assert client.pages(REPO + "/pulls?state=open") == [{"number": 1}]
    assert paths(fake) == ["/orgs/ontofactory/teams?limit=50&page=1", "/orgs/ontofactory/teams?limit=50&page=2",
                           "/orgs/ontofactory/teams?limit=50&page=3",
                           REPO + "/pulls?state=open&limit=50&page=1", REPO + "/pulls?state=open&limit=50&page=2"]
    assert all(req.get_method() == "GET" and req.get_header("Authorization") == f"token {TOKEN}"
               for req, _ in fake.calls)
    assert [call["status"] for call in client.calls] == [200] * 5


def test_pages_raises_on_a_bad_page_and_on_a_repeated_page(fake_open):
    """A page with another status than 200, or with no list, ends the read with that status. So does a page equal to
    the page before it, also when that is not page 1: a route that does not read `page` would never send an empty
    page. The error holds no row, since a row of a token list holds the last 8 characters of a token."""
    rows, more = [{"id": 1, "token_last_eight": TOKEN[-8:]}], [{"id": 2, "token_last_eight": TOKEN[-8:]}]
    for answers, status, words in (
            ((answer(rows), refusal(403, json.dumps({"message": TOKEN[-8:]}).encode())), 403, "page 2: not status 200"),
            ((answer(rows), refusal(500, b"[]")), 500, "page 2: not status 200"),
            ((answer({"rows": rows}),), 200, "page 1: not status 200"),
            ((answer(rows), answer(rows)), 200, "page 2: the same rows as page 1"),
            ((answer(rows), answer(more), answer(more)), 200, "page 3: the same rows as page 2")):
        fake = fake_open(*answers)
        client = Gitea(TOKEN)
        with pytest.raises(GiteaError) as raised:
            client.pages("/users/crew-board/tokens", basic=True)
        assert raised.value.status == status and words in str(raised.value) and TOKEN[-8:] not in str(raised.value)
        assert fake.answers == [] and len(client.calls) == len(answers)


def test_push_runs_git_as_the_runner_does(fake_git, monkeypatch, tmp_path):
    """One git process in the clone, with the runner's four flags, closed stdin and no window, and the repository by
    its URL, so the clone gets no remote. The header is in git's environment through GIT_CONFIG_*, never in the
    command, with no credential helper, no prompt, no askpass program and an empty proxy for this URL. A variable of
    the environment that starts with GIT_ does not reach git: GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE would name
    another repository than the clone. The three variables that choose git's config files do reach it: without
    them git would read a config file that the caller's shell switched off."""
    for name in gitea.CONFIG_FILES:
        monkeypatch.setenv(name, f"the caller's {name}")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "7")
    monkeypatch.setenv("GIT_CONFIG_KEY_5", "url.http://example.invalid/.insteadOf")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_ASKPASS"):
        monkeypatch.setenv(name, str(tmp_path / "another"))
    monkeypatch.setenv("CREW_TEST_MARK", "kept")
    proc = fake_git("To http://127.0.0.1:3900/ontofactory/demo.git\n")
    client = Gitea(TOKEN)
    result = client.push(tmp_path, "demo", "c0ffee:refs/heads/main", ("topic=check-a", "title=check a"))
    assert result == (0, "To http://127.0.0.1:3900/ontofactory/demo.git\n")
    ((argv, kwargs),) = proc.calls
    assert argv == ["/usr/bin/git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
                    "-c", "maintenance.auto=false", "-c", "gc.auto=0", "push", "--push-option=topic=check-a",
                    "--push-option=title=check a", "http://127.0.0.1:3900/ontofactory/demo.git",
                    "c0ffee:refs/heads/main"]
    assert "remote" not in argv and TOKEN not in " ".join(argv) and BASIC not in " ".join(argv)
    assert kwargs["cwd"] == tmp_path and kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert kwargs["stderr"] is subprocess.STDOUT and kwargs["stdout"].closed  # one file for both, closed at the end
    env = kwargs["env"]
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert pairs == {"http.http://127.0.0.1:3900/.extraheader": f"AUTHORIZATION: basic {BASIC}",
                     "credential.helper": "", "http.http://127.0.0.1:3900/.proxy": ""}
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["CREW_TEST_MARK"] == "kept"
    assert env["GIT_ASKPASS"] == ""  # set and empty: git then asks no program of SSH_ASKPASS or core.askPass either
    assert gitea.CONFIG_FILES == ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")
    assert all(env[name] == f"the caller's {name}" for name in gitea.CONFIG_FILES)
    assert sorted(name for name in env if name.upper().startswith("GIT_")) == sorted(
        ["GIT_CONFIG_COUNT", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS", *gitea.CONFIG_FILES,
         *(f"GIT_CONFIG_{kind}_{i}" for kind in ("KEY", "VALUE") for i in range(3))])
    assert [name for name, value in env.items() if TOKEN in value or BASIC in value] == ["GIT_CONFIG_VALUE_0"]
    assert proc.events == [("wait", gitea.PUSH_TIMEOUT_S)]
    assert client.calls == [{"method": "PUSH", "path": "demo c0ffee:refs/heads/main", "status": 0}]


def test_hardened_flags_are_the_runners_flags():
    """HARDENED is a copy of the list in Runner._git_proc, which is local there, so this test keeps the two in step:
    the two sources assign the same expression, so a flag that only one of them gets fails here. The first value is
    core.hooksPath=nul on Windows and core.hooksPath=/dev/null on Linux."""
    def assigned(source, name):
        return [ast.unparse(node.value) for node in ast.walk(ast.parse(textwrap.dedent(source)))
                if isinstance(node, ast.Assign) and [getattr(target, "id", None) for target in node.targets] == [name]]

    in_runner = assigned(inspect.getsource(Runner._git_proc), "hardened")
    assert len(in_runner) == 1 and in_runner == assigned(inspect.getsource(gitea), "HARDENED")
    assert gitea.HARDENED == ["-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
                              "-c", "maintenance.auto=false", "-c", "gc.auto=0"]


def test_the_shared_names_are_fixed():
    """The setup tool and the docs take the organisation, the branch and the four role accounts from this module, or
    name them in words. A test that reads a name from the module follows a slip in it, so the values are here."""
    assert (gitea.ORG, gitea.BRANCH) == ("ontofactory", "main")
    assert gitea.ROLES == ("crew-board", "crew-sync", "crew-author", "crew-review-diff")


def test_the_labels_of_a_board_are_the_twelve_stage_names_and_needs_person():
    """The client holds a copy of the stage names, because it imports nothing from lifecycle. This test keeps the copy
    in step with model.STAGES: one label stage/<name> for each stage, in the order of the stages, and then
    needs/person. The setup tool makes these 13 labels, and the card program puts them on its cards."""
    assert (gitea.STAGE_LABEL, gitea.PERSON_LABEL) == ("stage/", "needs/person")
    assert gitea.LABELS == tuple("stage/" + name for name in STAGES) + ("needs/person",) and len(gitea.LABELS) == 13


@pytest.mark.parametrize("repository, refspec, options", [
    ("ontofactory/demo", "c0ffee:refs/heads/main", ()),  # a second path part
    ("..", "c0ffee:refs/heads/main", ()),
    (".git", "c0ffee:refs/heads/main", ()),
    ("-demo", "c0ffee:refs/heads/main", ()),
    ("demo x", "c0ffee:refs/heads/main", ()),
    ("demo\n", "c0ffee:refs/heads/main", ()),
    ("", "c0ffee:refs/heads/main", ()),
    ("demo", "--mirror", ()),  # git would read it as an option
    ("demo", "c0ffee:refs/heads/main refs/heads/x:refs/heads/main", ()),
    ("demo", "c0ffee:refs/heads/main\n", ()),
    ("demo", "c0ffee:refs/heads/main", ("topic=a\nforce-push",)),
    ("demo", "c0ffee:refs/heads/main", ("title=a", "topic=b\r")),
])
def test_push_refuses_a_bad_repository_refspec_or_option(fake_git, tmp_path, repository, refspec, options):
    proc = fake_git()
    client = Gitea(TOKEN)
    with pytest.raises(ValueError, match="push takes"):
        client.push(tmp_path, repository, refspec, options)
    assert proc.calls == [] and client.calls == []


def test_push_masks_the_token_in_the_tail(fake_git, tmp_path):
    """git can print the header, for example with trace2 keys in a config file that git reads. Each copy of the
    token and of the Basic pair in the whole output is masked before the cut to 2,000 characters: a value that
    starts before the cut and ends after it would otherwise keep its last part. The pair is the value that git
    holds, so the cut is tested with it too."""
    fake_git(f"remote: {TOKEN} and AUTHORIZATION: basic {BASIC}\n" * 2, code=1)
    assert Gitea(TOKEN).push(tmp_path, "demo", "c0ffee:refs/heads/main") == (
        1, "remote: *** and AUTHORIZATION: basic ***\n" * 2)
    for secret in (TOKEN, BASIC):
        fake_git("x" * 100 + secret + "y" * 1980)  # the cut to 2,000 characters falls inside the value
        code, tail = Gitea(TOKEN).push(tmp_path, "demo", "c0ffee:refs/heads/main")
        assert (code, tail) == (0, "x" * 17 + "***" + "y" * 1980) and len(tail) == 2000
        assert not any(secret[i:i + 8] in tail for i in range(len(secret) - 7))
    fake_git(b"caf\xe9 is no UTF-8\n")  # a text of git in another encoding must not end the push with an error
    assert Gitea(TOKEN).push(tmp_path, "demo", "c0ffee:refs/heads/main") == (0, "caf\ufffd is no UTF-8\n")


def test_push_leaves_no_file_with_the_output_of_git(fake_git, monkeypatch, tmp_path):
    """The file that takes git's output holds it before the mask, so it is gone when the push returns."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    fake_git(f"AUTHORIZATION: basic {BASIC}\n")
    assert Gitea(TOKEN).push(tmp_path, "demo", "c0ffee:refs/heads/main") == (0, "AUTHORIZATION: basic ***\n")
    assert list(folder.iterdir()) == [] and list(tmp_path.iterdir()) == [folder]  # and no file in the clone


def test_push_ends_at_the_deadline(fake_git, tmp_path):
    """At PUSH_TIMEOUT_S the push kills git and returns None for the exit code, with what git wrote up to then. It
    waits for the process and never for its output, which a process that git started can hold open for good."""
    proc = fake_git("Enumerating objects: 5, done.\n", code=1, hang=True)
    client = Gitea(TOKEN)
    assert client.push(tmp_path, "demo", "c0ffee:refs/heads/main") == (None, "Enumerating objects: 5, done.\n")
    assert proc.events == [("wait", gitea.PUSH_TIMEOUT_S), ("kill",), ("wait", None)] and gitea.PUSH_TIMEOUT_S == 600
    assert client.calls == [{"method": "PUSH", "path": "demo c0ffee:refs/heads/main", "status": None}]


def test_push_reports_no_git(monkeypatch, tmp_path):
    """git comes from PATH only (on_path). The push runs from a folder that an agent can write, and Windows looks in
    the working folder first, so a git planted there must not start. With no git on PATH the push is a GiteaError."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "git.bat").write_text("@echo planted\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    proc = FakePopen()
    monkeypatch.setattr(gitea.subprocess, "Popen", proc)
    client = Gitea(TOKEN)
    with pytest.raises(GiteaError, match="git is not on PATH") as raised:
        client.push(tmp_path, "demo", "c0ffee:refs/heads/main")
    assert raised.value.status is None and proc.calls == [] and client.calls == []


LOADS_CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import ontofactory.cli, ontofactory.engine, ontofactory.lifecycle, ontofactory.lifecycle.shift
print("ontofactory.lifecycle.runner" in sys.modules, sys.argv[2] in sys.modules)
"""


def test_the_command_line_the_engine_package_the_lifecycle_package_and_the_shift_do_not_load_the_client():
    """One module of the package imports the client: lifecycle/crew.py, the card program. The command line, the
    engine package, the lifecycle package and the shift do not load the client when they load. A new process shows
    it, because this process loads the client for its own tests. The first value shows that the imports did load the
    runner."""
    proc = fresh_python(LOADS_CHILD, gitea.__name__)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True", "False"]


SHIFT_CHILD = """
import subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ontofactory import cli
from ontofactory.lifecycle import runner, shift

folder = Path(sys.argv[2])
shift.LOG, shift.LEASE, runner.STOP_FILE = folder / "shift.log", folder / "shift.lease", folder / "STOP"
shift.shift = lambda repo, config: "the stand-in for the pass"
starts = []

class Child:
    def __init__(self, argv, **kwargs):
        starts.append(argv)
        kwargs["stdout"].write(b"the stand-in for the card program")

    def wait(self, timeout=None):
        return 0

subprocess.Popen = Child
code = cli.main(["shift", "--repo", str(folder / "target")])
print(code, len(starts), *(name in sys.modules for name in sys.argv[3:]))
"""


def test_a_shift_with_crew_repository_set_loads_neither_the_card_program_nor_the_client(monkeypatch, tmp_path):
    """The shift starts the card program as a child process, so the shift process itself loads neither
    lifecycle/crew.py nor the client, also when it runs with the key set. A new process runs `ontofactory shift`
    through cli.main, with a stand-in for the pass and a stand-in for the process start. Its last line holds the exit
    code, the count of process starts, and for the runner, the card program and the client whether the module is
    loaded. The home folder of the process and its shift log are in the test's folder."""
    home, repo = tmp_path / "home", tmp_path / "target"
    home.mkdir()
    (repo / ".ontofactory").mkdir(parents=True)
    (repo / ".ontofactory" / "config.toml").write_text('[engine]\ncell = true\n\n[crew]\nrepository = "widgets"\n',
                                                       encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    proc = fresh_python(SHIFT_CHILD, str(tmp_path), "ontofactory.lifecycle.runner", "ontofactory.lifecycle.crew",
                        gitea.__name__)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["the stand-in for the pass", "crew: the stand-in for the card program",
                                        "0 1 True False False"]


def imports_with(part):
    """Each (file name, imported name) of the package's source files where `part` is one part of the dotted name. The
    client's own file is left out. An import by a string, as importlib makes one, is not seen."""
    found = []
    for path in sorted((SRC / "ontofactory").rglob("*.py")):
        if path.relative_to(SRC).as_posix() == "ontofactory/engine/gitea.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module or ''}.{alias.name}" for alias in node.names]
            found += [(path.name, name) for name in names if part in name.split(".")]
    return found


def test_one_source_file_of_the_package_imports_the_client():
    """The rule on who imports the client, read from the source: the first process above loads about half of the
    package's modules, and neither process sees an import inside a function that it did not run. The package has one
    import of the client and no other: the line `from ..engine import gitea` of lifecycle/crew.py."""
    assert imports_with("gitea") == [("crew.py", "engine.gitea")]


def test_the_package_imports_the_card_program_in_cli_py_only_and_there_inside_cmd_crew():
    """lifecycle/crew.py imports the client, so a module that imports it when it loads would load the client too. The
    package has one import of lifecycle/crew.py: in cli.py, inside cmd_crew. So `ontofactory crew` loads the card
    program, and no other command does."""
    assert imports_with("crew") == [("cli.py", "lifecycle.crew")]
    in_cmd_crew = [ast.unparse(node) for node in ast.walk(ast.parse(inspect.getsource(cli.cmd_crew)))
                   if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert in_cmd_crew == ["from .lifecycle import crew"]


def test_the_client_imports_the_standard_library_and_on_path_only():
    """The client takes on_path from engine/claude.py and nothing else from the package, so nothing from lifecycle,
    pdd, router or config. Each other import is a module of the standard library."""
    nodes = list(ast.walk(ast.parse(inspect.getsource(gitea))))
    plain = {alias.name.partition(".")[0] for node in nodes if isinstance(node, ast.Import) for alias in node.names}
    froms = [(node.level, node.module, [alias.name for alias in node.names])
             for node in nodes if isinstance(node, ast.ImportFrom)]
    assert plain <= sys.stdlib_module_names
    assert froms == [(0, "__future__", ["annotations"]), (1, "claude", ["on_path"])]
