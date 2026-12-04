"""The Auto Ontology harvest's model gateway (tools/autoontology/gateway.py, SPEC section 3.3): what it forwards, how it
rewrites a request, what it refuses, what it logs and when it stops spending. A stub server on 127.0.0.1 stands in for
the Azure resource, so no model runs."""

import hashlib
import importlib.util
import json
import math
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools" / "autoontology"
spec = importlib.util.spec_from_file_location("ao_gateway", TOOLS / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)

TOKEN = "a-test-bearer-token"
SECRET = "Ask about Cedar Ridge order 501"  # request text that must never reach the log


def vector(text: str) -> list[float]:
    """A unit 1,536-wide vector that points one way for 'near' and the query, and another way for 'far'."""
    v = [0.0] * 1536
    v[1 if "far" in text else 0] = 1.0
    return v


class Upstream(BaseHTTPRequestHandler):
    """The stub Azure resource: it records each request and answers as the v1 API does."""

    seen: list = []
    status = 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Upstream.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.path.endswith("/embeddings"):
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            out = {"data": [{"index": n, "embedding": vector(t), "object": "embedding"} for n, t in enumerate(texts)],
                   "usage": {"prompt_tokens": 7, "total_tokens": 7}}
        else:
            out = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "{}"}}],
                   "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}}
        data = json.dumps(out).encode()
        self.send_response(Upstream.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def run(tmp_path):
    """Yields start(budget), which runs a gateway in front of the stub and returns post(path, body) -> (status, json),
    and the gateway's log path."""
    Upstream.seen, Upstream.status = [], 200
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=upstream.serve_forever, args=(0.05,), daemon=True).start()
    (tmp_path / "token").write_text(TOKEN + "\n", encoding="utf-8")
    log = tmp_path / "gateway.jsonl"
    servers = [upstream]

    def start(budget: float = 1.0):
        gw = gateway.Gateway(f"http://127.0.0.1:{upstream.server_port}/", "gpt-4.1", "text-embedding-3-small",
                             tmp_path / "token", log, budget)
        server = gateway.serve(gw, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        servers.append(server)

        def post(path: str, body) -> tuple[int, dict]:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", data=data, method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": "Bearer what-the-client-sent"})
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read() or b"{}")

        return post

    yield start, log
    for server in servers:
        server.shutdown()
        server.server_close()


def lines(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_a_chat_call_goes_to_the_deployment_at_temperature_0_with_a_seed_and_the_file_token(run):
    start, log = run
    post = start()
    body = {"model": "azure/gpt-4.1", "messages": [{"role": "user", "content": SECRET}],
            "response_format": {"type": "json_object"}, "max_completion_tokens": 50}
    status, out = post("/openai/v1/chat/completions", body)
    assert status == 200 and out["usage"]["completion_tokens"] == 100
    path, auth, sent = Upstream.seen[0]
    assert path == "/openai/v1/chat/completions" and auth == f"Bearer {TOKEN}"
    assert sent == {**body, "model": "gpt-4.1", "temperature": 0, "seed": gateway.SEED}
    [line] = lines(log)
    assert set(line) == {"time", "path", "deployment", "status", "request_sha256", "response_sha256", "usage"}
    assert (line["path"], line["deployment"], line["status"]) == ("/openai/v1/chat/completions", "gpt-4.1", 200)
    assert line["usage"] == {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}
    assert line["request_sha256"] == hashlib.sha256(json.dumps(sent).encode()).hexdigest()
    assert SECRET not in log.read_text(encoding="utf-8") and TOKEN not in log.read_text(encoding="utf-8")


def test_an_embedding_call_loses_the_nvidia_fields_and_comes_back_2048_wide(run):
    start, log = run
    post = start()
    status, out = post("/openai/v1/embeddings", {
        "model": "azure/text-embedding-3-small", "input": ["near", "far"], "encoding_format": "float",
        "input_type": "passage", "truncate": "END", "modality": "text"})
    assert status == 200
    assert Upstream.seen[0][2] == {"model": "text-embedding-3-small", "input": ["near", "far"],
                                   "encoding_format": "float"}
    for item in out["data"]:
        assert len(item["embedding"]) == gateway.WIDTH
        assert item["embedding"][:1536] == vector(["near", "far"][item["index"]])
        assert not any(item["embedding"][1536:])
    assert lines(log)[0]["deployment"] == "text-embedding-3-small"


def test_rerank_is_answered_by_cosine_over_the_embedding_deployment(run):
    start, log = run
    post = start()
    status, out = post("/openai/v1/rerank", {"model": "azure/text-embedding-3-small", "query": "the query",
                                             "documents": ["far away", "near by", "far off"], "top_n": 2})
    assert status == 200
    assert [r["index"] for r in out["results"]] == [1, 0]
    assert math.isclose(out["results"][0]["relevance_score"], 1.0)
    assert out["results"][1]["relevance_score"] == pytest.approx(0.0)
    [(path, _, sent)] = Upstream.seen
    assert path == "/openai/v1/embeddings" and sent["input"] == ["the query", "far away", "near by", "far off"]
    [line] = lines(log)
    assert (line["path"], line["deployment"]) == ("/openai/v1/rerank", "text-embedding-3-small")


@pytest.mark.parametrize("path, body, status", [
    ("/openai/v1/responses", {"model": "azure/gpt-4.1", "input": "x"}, 404),
    ("/v1/ranking", {"model": "nvidia/nemotron-3.5-rerank-8b", "query": {"text": "x"}, "passages": []}, 404),
    ("/openai/v1/chat/completions", {"model": "nvidia/nemotron-3.5-lightning-30b-a3b", "messages": []}, 403),
    ("/openai/v1/chat/completions", {"model": "azure/gpt-4.1", "messages": [], "stream": True}, 400),
    ("/openai/v1/embeddings", {"model": "azure/gpt-4.1", "input": ["x"]}, 403),
    ("/openai/v1/rerank", {"model": "azure/text-embedding-3-small", "query": "x", "documents": "y"}, 400),
    ("/openai/v1/chat/completions", b"not json", 400),
])
def test_anything_else_is_refused_logged_and_never_forwarded(run, path, body, status):
    start, log = run
    post = start()
    assert post(path, body)[0] == status
    assert Upstream.seen == []
    [line] = lines(log)
    assert (line["path"], line["status"], line["usage"]) == (path, status, {})


def test_an_upstream_error_passes_through_and_is_logged(run):
    start, log = run
    post = start()
    Upstream.status = 429
    assert post("/openai/v1/chat/completions", {"model": "azure/gpt-4.1", "messages": []})[0] == 429
    assert lines(log)[0]["status"] == 429


def test_it_stops_spending_at_the_budget(run):
    start, log = run
    post = start(budget=0.0025)  # one chat call above costs 1000 x 2 + 100 x 8 = 2800 micro-dollars
    body = {"model": "azure/gpt-4.1", "messages": []}
    assert post("/openai/v1/chat/completions", body)[0] == 200
    assert post("/openai/v1/chat/completions", body)[0] == 402
    assert post("/openai/v1/embeddings", {"model": "text-embedding-3-small", "input": ["x"]})[0] == 402
    assert len(Upstream.seen) == 1
    assert [line["status"] for line in lines(log)] == [200, 402, 402]
