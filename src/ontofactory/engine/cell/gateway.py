"""The agent cell's model gateway (engine/claude.py, cell mode). Stdlib only.

The agent cell's containers sit on a Docker network with no route out. This gateway is the one service on that
network that also joins a network with egress, as in the Auto Ontology harvest (tools/autoontology/gateway.py). It
passes one kind of request and refuses everything else:

    POST /anthropic/v1/messages    to the Foundry resource's Anthropic endpoint, for the allowed deployments only

It drops the caller's headers except Content-Type, Accept and the anthropic-* ones, sends its own bearer token, read
from a file at each request, and streams the reply back as it arrives. So the cell holds no credential: Claude Code
there runs with this gateway's address as ANTHROPIC_FOUNDRY_BASE_URL and CLAUDE_CODE_SKIP_FOUNDRY_AUTH set. The engine
writes the token only while a call runs, so between calls every request gets 503. The gateway logs one JSON line per
request: time, method, path, deployment, status, the sha256 of the request body and of the reply, and the reply's
size. It logs no body.

    python gateway.py

reads CELL_UPSTREAM (https://<resource>.services.ai.azure.com/anthropic), CELL_DEPLOYMENTS (comma-separated),
CELL_TOKEN_FILE and CELL_LOG_FILE from the environment.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PATH = "/anthropic/v1/messages"
KEEP = ("content-type", "accept")  # and every anthropic-* header; the caller's credentials and the rest are dropped
MAX_BODY = 64 * 1024 * 1024  # a request larger than this is refused unread
CHUNK = 65536
UPSTREAM_TIMEOUT_S = 600  # between two reads of the reply, not for the whole stream


class Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Gateway:
    def __init__(self, upstream: str, deployments, token_file: Path, log_file: Path) -> None:
        self.upstream, self.deployments = upstream.rstrip("/"), frozenset(deployments)
        self.token_file, self.log_file = Path(token_file), Path(log_file)
        self.lock = threading.Lock()

    def request(self, target: str, body: bytes) -> tuple[str, dict]:
        """The upstream URL and the parsed request for a POST to target, or Refused."""
        url = urllib.parse.urlsplit(target)
        if not target.startswith("/") or url.path != PATH:
            raise Refused(404, f"the gateway passes only POST {PATH}")
        try:
            request = json.loads(body)
        except ValueError:
            raise Refused(400, "the body is not JSON") from None
        if not isinstance(request, dict):
            raise Refused(400, "the body is not a JSON object")
        if not isinstance(model := request.get("model"), str) or model not in self.deployments:
            raise Refused(403, f"{PATH} passes only the deployments {', '.join(sorted(self.deployments))}")
        return self.upstream + "/v1/messages" + (f"?{url.query}" if url.query else ""), request

    def token(self) -> str:
        token = self.token_file.read_text(encoding="utf-8").strip() if self.token_file.is_file() else ""
        if not token:
            raise Refused(503, "the gateway has no token: no agent call is running")
        return token

    def log(self, record: dict) -> None:
        record["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.lock, self.log_file.open("a", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(record, sort_keys=True) + "\n")


def serve(gateway: Gateway, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            record = {"method": "POST", "path": urllib.parse.urlsplit(self.path).path, "deployment": "",
                      "request_sha256": "", "response_sha256": "", "response_bytes": 0}
            try:
                length = (self.headers.get("Content-Length") or "0").strip()
                if not (length.isascii() and length.isdigit()):  # int() takes "-1", and read(-1) reads to the end
                    raise Refused(400, "the Content-Length is not a number of bytes")
                size = int(length)
                if size > MAX_BODY:
                    raise Refused(413, f"the body is larger than {MAX_BODY} bytes")
                body = self.rfile.read(size)
                record["request_sha256"] = hashlib.sha256(body).hexdigest()
                url, request = gateway.request(self.path, body)
                record["deployment"] = request["model"]
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() in KEEP or k.lower().startswith("anthropic-")}
                headers["Authorization"] = f"Bearer {gateway.token()}"
                self.relay(urllib.request.Request(url, data=body, method="POST", headers=headers), record)
            except Refused as exc:
                return self.refuse(exc, record)
            except OSError as exc:  # the upstream or the caller hung up during the reply
                record["error"] = type(exc).__name__
            gateway.log(record)

        def relay(self, req: urllib.request.Request, record: dict) -> None:
            try:
                resp = urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT_S)
            except urllib.error.HTTPError as exc:  # an error reply goes back as it came, so the caller's retries work
                resp = exc
            except OSError as exc:
                raise Refused(502, f"the upstream call failed: {type(exc).__name__}") from None
            digest = hashlib.sha256()
            with resp:
                record["status"] = resp.getcode()
                self.send_response(record["status"])
                self.send_header("Content-Type", resp.headers.get("Content-Type") or "application/json")
                self.end_headers()  # HTTP/1.0 and no Content-Length: the reply ends when the connection closes
                read = getattr(resp, "read1", resp.read)
                while chunk := read(CHUNK):
                    digest.update(chunk)
                    record["response_bytes"] += len(chunk)
                    self.wfile.write(chunk)
                    self.wfile.flush()
            record["response_sha256"] = digest.hexdigest()

        def refuse(self, exc: Refused, record: dict) -> None:
            """Log the refusal, then answer it: the log line exists before the caller can read the reply."""
            data = json.dumps({"type": "error", "error": {"type": "gateway_refused", "message": str(exc)}}).encode()
            record.update(status=exc.status, response_sha256=hashlib.sha256(data).hexdigest(),
                          response_bytes=len(data))
            gateway.log(record)
            self.send_response(exc.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def refuse_method(self):
            record = {"method": self.command, "path": urllib.parse.urlsplit(self.path).path, "deployment": "",
                      "request_sha256": "", "response_sha256": "", "response_bytes": 0}
            self.refuse(Refused(405, f"the gateway passes only POST {PATH}"), record)

        do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_CONNECT = do_TRACE = refuse_method

        def log_message(self, *args):  # the JSONL log is the record; no request line goes to stderr
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def main() -> int:
    env = os.environ
    gateway = Gateway(env["CELL_UPSTREAM"], [d for d in env["CELL_DEPLOYMENTS"].split(",") if d],
                      Path(env["CELL_TOKEN_FILE"]), Path(env["CELL_LOG_FILE"]))
    print(f"gateway: {PATH} for {', '.join(sorted(gateway.deployments))}", file=sys.stderr, flush=True)
    serve(gateway, "0.0.0.0", 8080).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
