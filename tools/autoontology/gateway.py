"""The model gateway of the Auto Ontology harvest (SPEC.md section 3.3). Stdlib only.

The harvest's `ao` container sits on a network with no route out. This gateway is the one service on that network
that also joins a network with egress. It passes three kinds of POST and refuses everything else:

    /openai/v1/chat/completions   to the chat deployment, at temperature 0 with a fixed seed
    /openai/v1/embeddings         to the embedding deployment, without the NVIDIA fields, each vector padded to 2,048
    /openai/v1/rerank             answered here, by cosine over the embedding deployment's vectors

Auto Ontology keeps an `azure/` prefix on model names; the gateway removes it, and a request for any other model is
refused. The gateway sends its own bearer token, read from a file at each call, and ignores the caller's key. It logs
one JSON line per request: time, path, deployment, status, the sha256 of the bodies it sent and received, and the
token usage. It logs no body. Once the spend reaches the budget, it refuses with 402.

    python gateway.py

reads its settings from the environment: AO_GATEWAY_ENDPOINT (https://<resource>.cognitiveservices.azure.com/),
AO_GATEWAY_CHAT, AO_GATEWAY_EMBED, AO_GATEWAY_TOKEN_FILE, AO_GATEWAY_LOG_FILE and AO_GATEWAY_BUDGET_USD.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHAT, EMBED, RERANK = "/openai/v1/chat/completions", "/openai/v1/embeddings", "/openai/v1/rerank"
WIDTH = 2048  # Auto Ontology's pgvector column (vdb/postgres.py:195); zeros keep dot products and norms
SEED = 20261202
EMBED_FIELDS = ("model", "input", "encoding_format", "dimensions", "user")  # the OpenAI API's; the rest are NVIDIA's
# US dollars per million tokens, in and out, at Azure's global standard list prices [assumed]
PRICES = {"chat": (2.00, 8.00), "embed": (0.02, 0.0)}
INFLIGHT = 2  # calls upstream at once: a spend check overshoots by at most this many calls


class Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Gateway:
    def __init__(self, endpoint: str, chat: str, embed: str, token_file: Path, log_file: Path, budget_usd: float):
        self.endpoint, self.chat, self.embed = endpoint.rstrip("/"), chat, embed
        self.token_file, self.log_file, self.budget = Path(token_file), Path(log_file), budget_usd
        self.spent = 0.0
        self.lock, self.slots = threading.Lock(), threading.BoundedSemaphore(INFLIGHT)

    def handle(self, path: str, body: bytes) -> tuple[int, bytes]:
        """The status and response body for one POST, logged."""
        record = {"path": path, "deployment": "", "request_sha256": _sha(body), "usage": {}}
        try:
            status, data = self._route(path, body, record)
        except Refused as exc:
            status, data = exc.status, json.dumps({"error": {"message": str(exc)}}).encode()
        self._log(record | {"status": status, "response_sha256": _sha(data)})
        return status, data

    def _route(self, path: str, body: bytes, record: dict) -> tuple[int, bytes]:
        try:
            request = json.loads(body)
        except ValueError:
            raise Refused(400, "the body is not JSON") from None
        if not isinstance(request, dict):
            raise Refused(400, "the body is not a JSON object")
        model = str(request.get("model") or "").removeprefix("azure/")
        record["deployment"] = model
        if path not in (CHAT, EMBED, RERANK):
            raise Refused(404, f"the gateway passes only {CHAT}, {EMBED} and {RERANK}")
        if model != (self.chat if path == CHAT else self.embed):
            raise Refused(403, f"{path} passes only the deployment {self.chat if path == CHAT else self.embed}")
        if path == CHAT:
            if request.get("stream"):
                raise Refused(400, "the gateway does not stream")
            return self._forward(CHAT, request | {"model": model, "temperature": 0, "seed": SEED}, record)
        if path == EMBED:
            sent = {k: request[k] for k in EMBED_FIELDS if k in request} | {"model": model, "encoding_format": "float"}
            status, data = self._forward(EMBED, sent, record)
            if status != 200:
                return status, data
            out = json.loads(data)
            for item in out["data"]:
                item["embedding"] = item["embedding"] + [0.0] * (WIDTH - len(item["embedding"]))
            return 200, json.dumps(out).encode()
        query, documents = request.get("query"), request.get("documents")
        if not (isinstance(query, str) and isinstance(documents, list) and all(isinstance(d, str) for d in documents)):
            raise Refused(400, "a rerank needs a query string and a list of document strings")
        status, data = self._forward(EMBED, {"model": model, "input": [query, *documents], "encoding_format": "float"},
                                     record)
        if status != 200:
            return status, data
        vectors = [d["embedding"] for d in sorted(json.loads(data)["data"], key=lambda d: d["index"])]
        scores = [_cosine(vectors[0], v) for v in vectors[1:]]
        order = sorted(range(len(scores)), key=lambda n: -scores[n])[:request.get("top_n") or len(scores)]
        return 200, json.dumps({"results": [{"index": n, "relevance_score": scores[n]} for n in order]}).encode()

    def _forward(self, path: str, request: dict, record: dict) -> tuple[int, bytes]:
        body = json.dumps(request).encode()
        record["request_sha256"] = _sha(body)
        with self.lock:
            if self.spent >= self.budget:
                raise Refused(402, f"the harvest spent {self.spent:.4f} USD, the budget is {self.budget} USD")
        token = self.token_file.read_text(encoding="utf-8").strip() if self.token_file.is_file() else ""
        if not token:
            raise Refused(503, "the gateway has no token")
        req = urllib.request.Request(self.endpoint + path, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with self.slots:
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    status, data = resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                status, data = exc.code, exc.read()
            except OSError as exc:
                raise Refused(502, f"the upstream call failed: {type(exc).__name__}") from None
        if status == 200:
            usage = json.loads(data).get("usage") or {}
            record["usage"] = {k: int(usage.get(k) or 0) for k in ("prompt_tokens", "completion_tokens",
                                                                   "total_tokens")}
            price_in, price_out = PRICES["chat" if path == CHAT else "embed"]
            with self.lock:
                self.spent += (record["usage"]["prompt_tokens"] * price_in
                               + record["usage"]["completion_tokens"] * price_out) / 1e6
        return status, data

    def _log(self, record: dict) -> None:
        record["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.lock, self.log_file.open("a", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(record, sort_keys=True) + "\n")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cosine(a: list[float], b: list[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def serve(gateway: Gateway, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            status, data = gateway.handle(self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # the JSONL log is the record; no request line goes to stderr
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def main() -> int:
    env = os.environ
    gateway = Gateway(env["AO_GATEWAY_ENDPOINT"], env["AO_GATEWAY_CHAT"], env["AO_GATEWAY_EMBED"],
                      Path(env["AO_GATEWAY_TOKEN_FILE"]), Path(env["AO_GATEWAY_LOG_FILE"]),
                      float(env["AO_GATEWAY_BUDGET_USD"]))
    print(f"gateway: {gateway.chat} and {gateway.embed}, budget {gateway.budget} USD", file=sys.stderr, flush=True)
    serve(gateway, "0.0.0.0", 8080).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
