"""The agent cell's model gateway (engine/cell/gateway.py): what it passes, how it rewrites a request, what it refuses
and what it logs. A stub server on 127.0.0.1 stands in for the Foundry resource, so no model runs."""

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ontofactory.engine.cell import gateway

TOKEN = "a-test-bearer-token"
SECRET = "Ask about Cedar Ridge order 501"  # request text that must never reach the log
DEPLOYMENT = "claude-opus-5"
SSE = [b"event: message_start\ndata: {\"type\":\"message_start\"}\n\n",
       b"event: content_block_delta\ndata: {\"type\":\"content_block_delta\"}\n\n",
       b"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n"]


class Upstream:
    """Records each request and answers with the SSE chunks, or with status and body when set."""

    def __init__(self):
        self.requests, self.status, self.body = [], 200, None
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                upstream.requests.append((self.path, dict(self.headers), data))
                self.send_response(upstream.status)
                if upstream.body is not None:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(upstream.body)))
                    self.end_headers()
                    self.wfile.write(upstream.body)
                    return
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in SSE:
                    self.wfile.write(chunk)
                    self.wfile.flush()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/anthropic"


@pytest.fixture
def cell(tmp_path):
    upstream = Upstream()
    token = tmp_path / "secret" / "token"
    token.parent.mkdir()
    token.write_text(TOKEN + "\n")
    gw = gateway.Gateway(upstream.url, [DEPLOYMENT], token, tmp_path / "gateway.jsonl")
    server = gateway.serve(gw, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, upstream, gw, token
    server.shutdown()
    upstream.server.shutdown()


def call(url, body=None, method="POST", headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json",
                                                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def messages(model=DEPLOYMENT):
    return {"model": model, "max_tokens": 16, "stream": True, "messages": [{"role": "user", "content": SECRET}]}


def logged(gw):
    return [json.loads(line) for line in gw.log_file.read_text(encoding="utf-8").splitlines()]


def test_a_messages_call_for_the_deployment_goes_upstream_with_the_gateways_token_and_streams_back(cell):
    base, upstream, gw, _ = cell
    status, data, headers = call(f"{base}/anthropic/v1/messages?beta=true", messages(), headers={
        "x-api-key": "sk-ant-caller-key", "Authorization": "Bearer caller-token", "anthropic-version": "2023-06-01",
        "anthropic-beta": "interleaved-thinking-2025-05-14", "api-key": "caller-azure-key", "x-ms-routing": "elsewhere"})
    assert status == 200 and data == b"".join(SSE) and headers["Content-Type"] == "text/event-stream"
    (path, sent, body), = upstream.requests
    assert path == "/anthropic/v1/messages?beta=true"
    assert json.loads(body) == messages()
    lowered = {k.lower(): v for k, v in sent.items()}
    assert lowered["authorization"] == f"Bearer {TOKEN}"
    assert lowered["anthropic-version"] == "2023-06-01" and lowered["anthropic-beta"].startswith("interleaved")
    assert not {"x-api-key", "api-key", "x-ms-routing"} & set(lowered)
    (line,) = logged(gw)
    assert (line["path"], line["deployment"], line["status"]) == ("/anthropic/v1/messages", DEPLOYMENT, 200)
    assert line["response_bytes"] == len(b"".join(SSE))


@pytest.mark.parametrize("model", ["claude-sonnet-5", "", "azure/claude-opus-5", None, [DEPLOYMENT]])
def test_another_deployment_is_refused_and_never_goes_upstream(cell, model):
    base, upstream, gw, _ = cell
    status, _, _ = call(f"{base}/anthropic/v1/messages", messages(model))
    assert status == 403 and upstream.requests == [] and logged(gw)[-1]["status"] == 403


@pytest.mark.parametrize("length", ["-1", "abc"])
def test_a_content_length_that_is_not_a_byte_count_is_refused_and_logged(cell, length):
    """A negative length would read the body to the end of the stream, past the MAX_BODY limit."""
    import socket

    base, upstream, gw, _ = cell
    body = json.dumps(messages()).encode()
    with socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])), timeout=30) as sock:
        sock.sendall(b"POST /anthropic/v1/messages HTTP/1.0\r\nContent-Type: application/json\r\n"
                     + f"Content-Length: {length}\r\n\r\n".encode() + body)
        sock.shutdown(socket.SHUT_WR)
        reply = sock.recv(200)
    assert reply.startswith(b"HTTP/1.0 400") and upstream.requests == [] and logged(gw)[-1]["status"] == 400


@pytest.mark.parametrize("path", ["/anthropic/v1/models", "/v1/messages", "/anthropic/v1/messages/count_tokens",
                                  "/anthropic/../openai/v1/chat/completions", "/http://pypi.org/simple/"])
def test_another_path_is_refused(cell, path):
    base, upstream, _, _ = cell
    status, _, _ = call(f"{base}{path}", messages())
    assert status == 404 and upstream.requests == []


def test_a_proxy_style_request_for_another_host_is_refused(cell):
    """An absolute URL as the request target, as a client sends to a forward proxy, names no path of the gateway."""
    import socket

    base, upstream, _, _ = cell
    body = json.dumps(messages()).encode()
    with socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])), timeout=30) as sock:
        sock.sendall(b"POST http://pypi.org/anthropic/v1/messages HTTP/1.0\r\nContent-Type: application/json\r\n"
                     + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        reply = sock.recv(200)
    assert reply.startswith(b"HTTP/1.0 404") and upstream.requests == []


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH"])
def test_other_methods_are_refused_and_logged(cell, method):
    base, upstream, gw, _ = cell
    status, _, _ = call(f"{base}/anthropic/v1/messages", None if method == "GET" else messages(), method=method)
    assert status == 405 and upstream.requests == [] and logged(gw)[0]["status"] == 405


def test_no_token_file_means_no_call(cell):
    base, upstream, _, token = cell
    token.unlink()
    status, _, _ = call(f"{base}/anthropic/v1/messages", messages())
    assert status == 503 and upstream.requests == []


def test_an_upstream_error_is_passed_back_as_it_came(cell):
    base, upstream, _, _ = cell
    upstream.status, upstream.body = 429, b'{"error":{"type":"rate_limit_error"}}'
    status, data, _ = call(f"{base}/anthropic/v1/messages", messages())
    assert (status, data) == (429, upstream.body)


def test_a_body_that_is_not_a_json_object_is_refused(cell):
    base, upstream, _, _ = cell
    req = urllib.request.Request(f"{base}/anthropic/v1/messages", data=b"[1, 2]", method="POST")
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=30)
    assert exc.value.code == 400 and upstream.requests == []


def test_the_log_holds_no_body_and_no_token(cell):
    base, _, gw, _ = cell
    call(f"{base}/anthropic/v1/messages", messages())
    call(f"{base}/anthropic/v1/messages", messages("claude-sonnet-5"))
    text = gw.log_file.read_text(encoding="utf-8")
    assert SECRET not in text and TOKEN not in text and "message_start" not in text
    assert [line["status"] for line in logged(gw)] == [200, 403]
