import json
import logging
import subprocess
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ontofactory.router import md1
from ontofactory.router.contract import Question
from ontofactory.router.md1 import Md1Client, Md1Error, parse_answer

TOKEN = "tok-SECRET-123"
LANE = Question("lane", "choice", "Pick a lane.", {"proof": "p", "test": "t", "human": "h"})
MONEY = Question("touches_money_or_access", "noul", "Money?", {"yes": "y", "no": "n"})
QUESTIONS = (LANE, MONEY)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeUrlopen:
    def __init__(self, payload=None, error=None):
        self.payload, self.error, self.calls = payload, error, []

    def __call__(self, req, timeout=None):
        self.calls.append((req, timeout))
        if self.error:
            raise self.error
        return FakeResponse(self.payload)


class FakeRun:
    def __init__(self, stdout=TOKEN + "\n", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr, self.calls = stdout, returncode, stderr, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


GOOD = {"answers": {"lane": {"choice": "proof", "probabilities": {"proof": 0.9, "test": 0.08, "human": 0.02}},
                    "touches_money_or_access": {"noul": 0.93}}}


def client(urlopen, api_key=None, run=None, which=lambda name: "C:/az/az.cmd"):
    return Md1Client("https://example.test", "decision-1", api_key=api_key, timeout=7.5,
                     urlopen=urlopen, run=run or FakeRun(), which=which)


def test_api_key_request_shape():
    fake, run = FakeUrlopen(GOOD), FakeRun()
    got, error = client(fake, api_key="k-1", run=run).ask("state text", QUESTIONS)
    assert error is None
    assert got["lane"] == pytest.approx({"proof": 0.9, "test": 0.08, "human": 0.02})
    assert got["touches_money_or_access"] == pytest.approx({"yes": 0.93, "no": 0.07})
    req, timeout = fake.calls[0]
    assert req.full_url == "https://example.test/providers/microsoft/v1/systemone"
    assert req.get_method() == "POST" and timeout == 7.5
    assert req.get_header("Api-key") == "k-1" and req.get_header("Authorization") is None
    body = json.loads(req.data)
    assert body["model"] == "decision-1" and body["state"] == "state text"
    assert body["questions"]["lane"] == {"type": "choice", "instructions": "Pick a lane.",
                                         "criteria": {"proof": "p", "test": "t", "human": "h"}}
    assert body["questions"]["touches_money_or_access"]["type"] == "noul"
    assert run.calls == []


def test_entra_token_from_az_cli(capsys, caplog):
    fake, run = FakeUrlopen(GOOD), FakeRun()
    with caplog.at_level(logging.DEBUG):
        _, error = client(fake, run=run).ask("s", QUESTIONS)
    assert error is None
    argv, kw = run.calls[0]
    assert argv == ["C:/az/az.cmd", "account", "get-access-token", "--resource",
                    "https://cognitiveservices.azure.com", "--query", "accessToken", "-o", "tsv"]
    assert kw["timeout"] > 0 and kw["capture_output"]
    assert fake.calls[0][0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert TOKEN not in capsys.readouterr().out + caplog.text


def test_failure_never_leaks_the_token(capsys, caplog):
    leaky = RuntimeError(f"proxy echoed header Bearer {TOKEN}")
    with caplog.at_level(logging.DEBUG):
        got, error = client(FakeUrlopen(error=leaky)).ask("s", QUESTIONS)
    assert got == {"lane": None, "touches_money_or_access": None}
    assert error == "RuntimeError"  # the type only: exception text can echo headers
    assert TOKEN not in capsys.readouterr().out + caplog.text
    assert "md1 call failed" in caplog.text and "Bearer ***" in caplog.text


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_a_key_with_a_line_break_never_reaches_the_error_or_the_log_through_real_urllib(capsys, caplog, ending):
    key = "SEKRET-KEY-123"
    real = Md1Client("https://127.0.0.1:9", "dep", api_key=key + ending, timeout=1)  # the real opener
    with caplog.at_level(logging.DEBUG):
        got, error = real.ask("s", QUESTIONS)
    assert set(got.values()) == {None} and error == "ValueError"  # http.client refuses the header
    assert key not in error + capsys.readouterr().err + caplog.text
    assert "Invalid header value" in caplog.text
    with pytest.raises(ValueError, match="control character") as raised:
        Md1Client.from_env({md1.ENV_ENDPOINT: "https://x.test", md1.ENV_DEPLOYMENT: "d",
                            md1.ENV_API_KEY: f"{key}{ending}more"})
    assert key not in str(raised.value)


def test_a_redirect_is_a_failure_and_the_key_stays_with_the_first_host():
    seen = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args):
            pass

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Redirect(Target):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))  # read it all, or the reply races the send
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{target.server_port}/stolen")
            self.send_header("Content-Length", "0")
            self.end_headers()

    first = HTTPServer(("127.0.0.1", 0), Redirect)
    for server in (target, first):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        got, error = Md1Client(f"http://127.0.0.1:{first.server_port}", "dep", api_key="SEKRET-KEY-123",
                               timeout=5).ask("s", QUESTIONS)
    finally:
        for server in (target, first):
            server.shutdown()
            server.server_close()
    assert set(got.values()) == {None} and error == "HTTPError 302"
    assert seen == []


def test_http_error_and_timeout_fall_back():
    http = urllib.error.HTTPError("https://example.test", 401, "Unauthorized", {}, None)
    got, error = client(FakeUrlopen(error=http), api_key="k").ask("s", QUESTIONS)
    assert set(got.values()) == {None} and error == "HTTPError 401"
    got, error = client(FakeUrlopen(error=TimeoutError("timed out")), api_key="k").ask("s", QUESTIONS)
    assert set(got.values()) == {None} and error == "TimeoutError"


def test_az_missing_or_failing(caplog):
    got, error = client(FakeUrlopen(GOOD), which=lambda name: None).ask("s", QUESTIONS)
    assert set(got.values()) == {None} and "az" in error
    run = FakeRun(stdout="", returncode=1, stderr="ERROR: Please run 'az login' to setup account.\nmore")
    with caplog.at_level(logging.WARNING):
        got, error = client(FakeUrlopen(GOOD), run=run).ask("s", QUESTIONS)
    assert set(got.values()) == {None} and error == "Md1Error: az get-access-token exited 1"
    assert "az login" in caplog.text and "more" not in caplog.text  # az's words stay in the local log


def test_credential_errors_are_md1_errors():
    with pytest.raises(Md1Error):
        client(FakeUrlopen(GOOD), which=lambda name: None)._credential()


def test_missing_and_malformed_answers_are_none():
    payload = {"answers": {"lane": {"choice": "proof"}}}
    got, error = client(FakeUrlopen(payload), api_key="k").ask("s", QUESTIONS)
    assert error is None and got == {"lane": None, "touches_money_or_access": None}
    got, error = client(FakeUrlopen({"nothing": 1}), api_key="k").ask("s", QUESTIONS)
    assert set(got.values()) == {None} and "answers" in error


@pytest.mark.parametrize("raw", [
    None, "proof", {"probabilities": {}}, {"probabilities": {"proof": 1.2}},
    {"probabilities": {"proof": 0.5, "other": 0.5}}, {"probabilities": {"proof": 0.0, "test": 0.0}},
    {"probabilities": {"proof": "high"}}, {"probabilities": {"proof": float("nan")}},
])
def test_parse_choice_rejects(raw):
    assert parse_answer(LANE, raw) is None


@pytest.mark.parametrize("raw", [None, {"noul": "yes"}, {"noul": True}, {"noul": 1.5}, {"noul": -0.1}, {}])
def test_parse_noul_rejects(raw):
    assert parse_answer(MONEY, raw) is None


def test_parse_normalises_and_folds_case():
    got = parse_answer(LANE, {"probabilities": {"Proof": 0.6, "TEST": 0.3, "human": 0.3}})
    assert got == pytest.approx({"proof": 0.5, "test": 0.25, "human": 0.25})
    assert parse_answer(LANE, {"probabilities": {"test": 0.4}}) == pytest.approx({"proof": 0.0, "test": 1.0, "human": 0.0})
    assert parse_answer(MONEY, {"noul": 0}) == {"yes": 0.0, "no": 1.0}


def test_from_env():
    assert Md1Client.from_env({}) is None
    with pytest.raises(ValueError):
        Md1Client.from_env({md1.ENV_ENDPOINT: "https://x.test"})
    with pytest.raises(ValueError, match="https"):
        Md1Client.from_env({md1.ENV_ENDPOINT: "http://x.test", md1.ENV_DEPLOYMENT: "dep"})
    c = Md1Client.from_env({md1.ENV_ENDPOINT: "https://x.test/ ", md1.ENV_DEPLOYMENT: "dep",
                            md1.ENV_API_KEY: " k\n", md1.ENV_TIMEOUT: "3"})
    assert (c.endpoint, c.deployment, c.api_key, c.timeout) == ("https://x.test", "dep", "k", 3.0)
    c = Md1Client.from_env({md1.ENV_ENDPOINT: "https://x.test", md1.ENV_DEPLOYMENT: "dep"})
    assert c.api_key is None and c.timeout == md1.DEFAULT_TIMEOUT
