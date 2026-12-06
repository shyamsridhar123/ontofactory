import io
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


GOOD = {"model": "microsoft-decision-1.1", "usage": {"input_tokens": 90, "output_tokens": 4},
        "answers": {"lane": {"type": "choice", "choice": "proof", "probabilities": {"proof": 0.9, "test": 0.08, "human": 0.02},
                             "confidence": 0.81},
                    "touches_money_or_access": {"type": "noul", "noul": 0.93}}}


def client(urlopen, api_key=None, run=None, which=lambda name: "C:/az/az.cmd"):
    return Md1Client("https://example.test", "decision-1", api_key=api_key, timeout=7.5,
                     urlopen=urlopen, run=run or FakeRun(), which=which)


def test_api_key_request_shape():
    """The Decision-1.1 request (Microsoft Learn, "Deploy and use Microsoft-Decision-1.1"): a noul question's
    criteria are keyed true and false, a choice question's by its options."""
    fake, run = FakeUrlopen(GOOD), FakeRun()
    reply = client(fake, api_key="k-1", run=run).ask("state text", QUESTIONS)
    got = reply["answers"]
    assert reply["error"] is None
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
    assert body["questions"]["touches_money_or_access"] == {"type": "noul", "instructions": "Money?",
                                                            "criteria": {"true": "y", "false": "n"}}
    assert run.calls == []


def test_a_reply_keeps_the_confidence_and_names_the_model_behind_the_deployment():
    """The request names the deployment; the reply's model field names the model that answered."""
    reply = client(FakeUrlopen(GOOD), api_key="k").ask("s", QUESTIONS)
    assert reply["model"] == "microsoft-decision-1.1"
    assert reply["confidence"] == {"lane": 0.81}  # a noul answer has a probability and no confidence
    assert json.loads(json.dumps(reply)) == reply  # it goes on the route line as it is


def test_a_non_2xx_reply_names_the_service_error_code_and_never_the_credential(capsys, caplog):
    """The service says why it refused in the response body (401: a missing or expired credential, 403: no
    access to the deployment). Its code is logged and kept; the message, which may echo a header, is not."""
    body = json.dumps({"error": {"code": "PermissionDenied", "message": f"principal with Bearer {TOKEN} lacks access"}})
    http = urllib.error.HTTPError("https://example.test", 403, "Forbidden", {}, io.BytesIO(body.encode()))
    with caplog.at_level(logging.DEBUG):
        reply = client(FakeUrlopen(error=http)).ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and reply["error"] == "HTTPError 403 PermissionDenied"
    assert "PermissionDenied" in caplog.text
    assert TOKEN not in capsys.readouterr().out + caplog.text + json.dumps(reply)
    for odd in (json.dumps({"error": {"code": f"Bearer {TOKEN}"}}), "<html>gateway</html>", ""):
        http = urllib.error.HTTPError("https://example.test", 401, "Unauthorized", {}, io.BytesIO(odd.encode()))
        reply = client(FakeUrlopen(error=http)).ask("s", QUESTIONS)
        assert reply["error"] == "HTTPError 401" and TOKEN not in caplog.text  # only a plain code is kept


def test_entra_token_from_az_cli(capsys, caplog):
    fake, run = FakeUrlopen(GOOD), FakeRun()
    with caplog.at_level(logging.DEBUG):
        reply = client(fake, run=run).ask("s", QUESTIONS)
    assert reply["error"] is None
    argv, kw = run.calls[0]
    assert argv == ["C:/az/az.cmd", "account", "get-access-token", "--resource",
                    "https://cognitiveservices.azure.com", "--query", "accessToken", "-o", "tsv"]
    assert kw["timeout"] > 0 and kw["capture_output"]
    assert fake.calls[0][0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert TOKEN not in capsys.readouterr().out + caplog.text


def test_failure_never_leaks_the_token(capsys, caplog):
    leaky = RuntimeError(f"proxy echoed header Bearer {TOKEN}")
    with caplog.at_level(logging.DEBUG):
        reply = client(FakeUrlopen(error=leaky)).ask("s", QUESTIONS)
    assert reply == {"answers": {"lane": None, "touches_money_or_access": None}, "confidence": {}, "model": None,
                     "error": "RuntimeError"}  # the type only: exception text can echo headers
    assert TOKEN not in capsys.readouterr().out + caplog.text
    assert "md1 call failed" in caplog.text and "Bearer ***" in caplog.text


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_a_key_with_a_line_break_never_reaches_the_error_or_the_log_through_real_urllib(capsys, caplog, ending):
    key = "SEKRET-KEY-123"
    real = Md1Client("https://127.0.0.1:9", "dep", api_key=key + ending, timeout=1)  # the real opener
    with caplog.at_level(logging.DEBUG):
        reply = real.ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and reply["error"] == "ValueError"  # http.client refuses it
    assert key not in reply["error"] + capsys.readouterr().err + caplog.text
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
        reply = Md1Client(f"http://127.0.0.1:{first.server_port}", "dep", api_key="SEKRET-KEY-123",
                          timeout=5).ask("s", QUESTIONS)
    finally:
        for server in (target, first):
            server.shutdown()
            server.server_close()
    assert set(reply["answers"].values()) == {None} and reply["error"] == "HTTPError 302"
    assert seen == []


def test_http_error_and_timeout_fall_back():
    http = urllib.error.HTTPError("https://example.test", 401, "Unauthorized", {}, None)
    reply = client(FakeUrlopen(error=http), api_key="k").ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and reply["error"] == "HTTPError 401"
    reply = client(FakeUrlopen(error=TimeoutError("timed out")), api_key="k").ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and reply["error"] == "TimeoutError"


def test_az_missing_or_failing(caplog):
    reply = client(FakeUrlopen(GOOD), which=lambda name: None).ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and "az" in reply["error"]
    run = FakeRun(stdout="", returncode=1, stderr="ERROR: Please run 'az login' to setup account.\nmore")
    with caplog.at_level(logging.WARNING):
        reply = client(FakeUrlopen(GOOD), run=run).ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and reply["error"] == "Md1Error: az get-access-token exited 1"
    assert "az login" in caplog.text and "more" not in caplog.text  # az's words stay in the local log


def test_credential_errors_are_md1_errors():
    with pytest.raises(Md1Error):
        client(FakeUrlopen(GOOD), which=lambda name: None)._credential()


def test_missing_and_malformed_answers_are_none():
    payload = {"answers": {"lane": {"choice": "proof"}}}
    reply = client(FakeUrlopen(payload), api_key="k").ask("s", QUESTIONS)
    assert reply["error"] is None and reply["answers"] == {"lane": None, "touches_money_or_access": None}
    reply = client(FakeUrlopen({"nothing": 1}), api_key="k").ask("s", QUESTIONS)
    assert set(reply["answers"].values()) == {None} and "answers" in reply["error"]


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


TENANT = "00000000-0000-4000-8000-000000000001"  # a made-up tenant id


def test_the_decision_tenant_goes_to_az_as_tenant_and_unset_adds_nothing():
    """The Decision deployment can sit in a tenant other than the one az picks by default, and a token of another
    tenant is refused. ONTOFACTORY_DECISION_TENANT, when set, asks az for a token of that tenant with --tenant; unset,
    az is called exactly as before."""
    base = {md1.ENV_ENDPOINT: "https://x.test", md1.ENV_DEPLOYMENT: "dep"}
    az = ["C:/az/az.cmd", "account", "get-access-token", "--resource", "https://cognitiveservices.azure.com",
          "--query", "accessToken", "-o", "tsv"]
    for env, argv in (({**base, md1.ENV_TENANT: f" {TENANT}\n"}, [*az, "--tenant", TENANT]), (base, az)):
        run = FakeRun()
        c = Md1Client.from_env(env, urlopen=FakeUrlopen(GOOD), run=run, which=lambda name: "C:/az/az.cmd")
        assert c.ask("s", QUESTIONS)["error"] is None and run.calls[0][0] == argv


@pytest.mark.parametrize("tenant", ["--subscription", "-t", "contoso.onmicrosoft.com --debug", "tenant\nid"])
def test_a_tenant_that_could_pass_for_an_az_option_is_refused(tenant):
    """The tenant reaches az as an argument of its own, so a value that az could read as an option is refused."""
    with pytest.raises(ValueError, match=md1.ENV_TENANT):
        Md1Client.from_env({md1.ENV_ENDPOINT: "https://x.test", md1.ENV_DEPLOYMENT: "dep", md1.ENV_TENANT: tenant})


def test_az_comes_from_path_never_the_working_folder(monkeypatch, tmp_path):
    """The router runs from the checkout that agents write, and shutil.which looks in the working folder first on
    Windows, so an az.bat planted there would run as the operator (2026-12-05 review)."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "az.bat").write_text("@echo planted\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)  # a shift does not set it
    run = FakeRun()
    with pytest.raises(Md1Error, match="not found"):
        Md1Client("https://example.test", "decision-1", timeout=7.5, urlopen=FakeUrlopen(GOOD), run=run)._credential()
    assert run.calls == []
