"""The agent cell's model gateway (engine/cell/gateway.py): what it passes, how it rewrites a request, what it refuses
and what it logs. A stub server on 127.0.0.1 stands in for the Foundry resource, so no model runs."""

import json
import os
import socket
import struct
import threading
import time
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
# a stream that carries token counts: message_start the input counts, message_delta the final output count
METERED = [b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":1000,'
           b'"cache_creation_input_tokens":2000,"cache_read_input_tokens":30000,"output_tokens":1}}}\n\n',
           b'event: content_block_delta\ndata: {"type":"content_block_delta"}\n\n',
           b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":400}}\n\n',
           b'event: message_stop\ndata: {"type":"message_stop"}\n\n']
COUNTS = {"input_tokens": 1000, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 30000,
          "output_tokens": 400}
PRICES = (5.0, 6.25, 0.5, 25.0)  # US dollars per million tokens: input, cache write, cache read, output
COST = (1000 * 5.0 + 2000 * 6.25 + 30000 * 0.5 + 400 * 25.0) / 1e6  # 0.0425 USD


class Upstream:
    """Records each request and answers with the SSE chunks, or with status and body when set. pause: seconds before
    the reply and after each chunk. cut: the chunks go chunked, and the connection closes after the first."""

    def __init__(self):
        self.requests, self.status, self.body, self.chunks, self.pause, self.cut = [], 200, None, SSE, 0.0, False
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                upstream.requests.append((self.path, dict(self.headers), data))
                time.sleep(upstream.pause)  # the model generates
                self.send_response(upstream.status)
                if upstream.body is not None:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(upstream.body)))
                    self.end_headers()
                    self.wfile.write(upstream.body)
                    return
                self.send_header("Content-Type", "text/event-stream")
                if upstream.cut:  # no last chunk: the reply ends short
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(upstream.chunks[0]), upstream.chunks[0]))
                    return
                self.end_headers()
                for chunk in upstream.chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    time.sleep(upstream.pause)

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


@pytest.mark.parametrize("stream", [False, True])
def test_meter_can_match_a_reply_without_logging_message_ids_or_content(metered, stream):
    import hashlib
    base, upstream, gw = metered
    ident = "msg_private_observation"
    if stream:
        upstream.chunks = [METERED[0].replace(b'"message":{', b'"message":{"id":"' + ident.encode() + b'",'),
                           *METERED[1:]]
    else:
        upstream.body = json.dumps(dict(type="message", id=ident, usage=COUNTS, content=SECRET)).encode()
    assert call(f"{base}/anthropic/v1/messages", messages())[0] == 200
    row, = logged(gw)
    assert row["message_id_sha256"] == hashlib.sha256(ident.encode()).hexdigest()
    assert row["usage"] == COUNTS and row["cost_usd"] == pytest.approx(COST)
    assert not any(value in gw.log_file.read_text(encoding="utf-8") for value in (ident, SECRET, TOKEN))


def test_ambiguous_ids_do_not_change_usage_or_identify_a_reply():
    a = METERED[0].replace(b'"message":{', b'"message":{"id":"first",')
    b = a.replace(b"first", b"second")
    for data in (a + b, a + a, a.replace(b'"first"', b'123'), a.replace(b'"first"', b'"\\ud800"')):
        assert gateway._accounting(data + b"".join(METERED[1:])) == (COUNTS, None)


@pytest.mark.parametrize("stream", [False, True])
def test_duplicate_identity_fields_still_charge_the_budget_without_attributing_a_reply(metered, stream):
    base, upstream, gw = metered
    ids = b'"id":"first","\\u0069d":"second",'
    if stream:
        upstream.chunks = [METERED[0].replace(b'"message":{', b'"message":{' + ids), *METERED[1:]]
    else:
        upstream.body = b'{"type":"message",' + ids + b'"usage":' + json.dumps(COUNTS).encode() + b'}'
    assert call(f"{base}/anthropic/v1/messages", messages())[0] == 200
    row, = logged(gw)
    assert row.get("message_id_sha256") is None
    assert row["usage"] == COUNTS and row["cost_usd"] == pytest.approx(COST)


def test_duplicate_message_envelopes_and_event_types_do_not_select_an_identity():
    start = METERED[0].replace(b'"message":{', b'"message":{"id":"first",')
    for prefix in (b'"message":{"id":"other"},', b'"type":"message_delta",'):
        reply = start.replace(b'"message":{', prefix + b'"message":{') + b"".join(METERED[1:])
        assert gateway._accounting(reply) == (COUNTS, None)


def test_the_token_counts_of_a_reply_are_read_from_a_stream_or_from_one_json_object():
    assert gateway.usage(b"".join(METERED)) == COUNTS
    assert gateway.usage(json.dumps({"type": "message", "usage": COUNTS}).encode()) == COUNTS
    assert gateway.usage(b"".join(METERED).replace(b"\n", b"\r\n")) == COUNTS
    assert gateway.usage(b"".join(SSE)) == {} and gateway.usage(b"not json") == {} and gateway.usage(b"[1]") == {}


def test_the_gateway_meters_each_reply_and_refuses_once_the_days_budget_is_spent(cell, tmp_path):
    """Whatever in the cell calls the gateway, Claude Code or a script an agent wrote, the gateway reads the token
    counts in each reply and logs them with their cost at its prices. Once the UTC day's metered cost reaches its
    budget, it refuses with 402 and sends nothing upstream. A gateway that starts again reads the day's cost from its
    log."""
    _, upstream, _, token = cell
    upstream.chunks = METERED
    gw = gateway.Gateway(upstream.url, [DEPLOYMENT], token, tmp_path / "metered.jsonl", prices=PRICES, budget_usd=0.08)
    server = gateway.serve(gw, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert [call(f"{base}/anthropic/v1/messages", messages())[0] for _ in range(3)] == [200, 200, 402]
    finally:
        server.shutdown()
    assert len(upstream.requests) == 2
    first, second, refused = logged(gw)
    assert first["usage"] == second["usage"] == COUNTS and refused["status"] == 402
    assert first["cost_usd"] == pytest.approx(COST) and second["cost_usd"] == pytest.approx(COST)
    assert gateway.spent(gw.log_file, first["time"][:10]) == pytest.approx(2 * COST)
    again = gateway.Gateway(upstream.url, [DEPLOYMENT], token, gw.log_file, prices=PRICES, budget_usd=0.08)
    with pytest.raises(gateway.Refused) as refusal:
        again.check_budget()
    assert refusal.value.status == 402


@pytest.fixture
def metered(cell, tmp_path):
    """The cell's upstream behind a gateway that meters at PRICES, with a budget no test reaches."""
    _, upstream, _, token = cell
    gw = gateway.Gateway(upstream.url, [DEPLOYMENT], token, tmp_path / "metered.jsonl", prices=PRICES, budget_usd=1.0)
    server = gateway.serve(gw, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", upstream, gw
    server.shutdown()


def hang_up(base, upstream, after=b""):
    """A caller that sends a Messages call, reads the reply until it holds `after`, then resets the connection."""
    body = json.dumps(messages()).encode()
    sock = socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])), timeout=30)
    sock.sendall(b"POST /anthropic/v1/messages HTTP/1.0\r\nContent-Type: application/json\r\n"
                 + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    for _ in range(1000):  # the gateway has read the request once the upstream has it
        if upstream.requests:
            break
        time.sleep(0.01)
    got = b""
    while after not in got:
        data = sock.recv(65536)
        assert data, "the reply ended before the caller hung up"
        got += data
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
    sock.close()


def first_line(gw):
    """The gateway's first log line, once it is written: a caller that hung up does not wait for it."""
    for _ in range(200):
        try:
            return logged(gw)[0]
        except (FileNotFoundError, IndexError, ValueError):
            time.sleep(0.05)
    raise AssertionError("the gateway logged nothing in 10 s")


@pytest.mark.parametrize("reply, after", [("one JSON object", b""), ("a stream", b"message_start")])
def test_a_caller_that_hangs_up_is_metered_for_the_whole_reply(metered, reply, after):
    """The upstream bills the whole reply, so the gateway reads it to the end and meters it, also when the caller hung
    up before the reply came or part way through a stream. Otherwise a script could call and hang up at once."""
    base, upstream, gw = metered
    upstream.pause = 0.2
    if reply == "a stream":
        upstream.chunks = METERED
    else:
        upstream.body = json.dumps({"type": "message", "content": [{"type": "text", "text": "x" * 200_000}],
                                    "usage": COUNTS}).encode()
    hang_up(base, upstream, after)
    line = first_line(gw)
    assert line["usage"] == COUNTS and line["cost_usd"] == pytest.approx(COST) and line["error"]
    assert gw.metered == pytest.approx(COST)


def test_a_reply_the_upstream_cuts_short_is_logged_and_metered_as_far_as_it_came(metered):
    base, upstream, gw = metered
    upstream.chunks, upstream.cut = METERED, True
    call(f"{base}/anthropic/v1/messages", messages())
    assert gw.log_file.exists(), "the gateway logged no line for the reply"
    (line,) = logged(gw)
    assert line["error"] == "IncompleteRead" and line["usage"] == dict(COUNTS, output_tokens=1)
    assert line["cost_usd"] == pytest.approx(gw.metered) and gw.metered > 0
