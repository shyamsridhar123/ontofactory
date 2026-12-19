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
size. A single upstream message ID is hashed for reconciliation with the runner's event file.
It logs neither the message ID itself nor either body.

The gateway meters every reply, whatever in the cell sent the request: Claude Code, or a script an agent wrote and ran
there. It reads each reply to the end, also after the caller hung up, and logs the reply's token counts (usage) with
their cost at its prices (cost_usd). Once the UTC
day's metered cost reaches its budget, it refuses with 402 and sends nothing upstream. At most INFLIGHT requests go
upstream at once, so the budget can be passed by at most INFLIGHT replies. A gateway that starts reads the day's cost
from its log. The runner counts that cost toward [engine] day_cap_usd (lifecycle/runner.py).

An explicitly provisioned Opus campaign also reserves a conservative per-request amount before forwarding.
That separate ledger survives restarts and midnight. An uncertain response leaves the reservation in place.

    python gateway.py

reads CELL_UPSTREAM (https://<resource>.services.ai.azure.com/anthropic), CELL_DEPLOYMENTS (comma-separated),
CELL_TOKEN_FILE and CELL_LOG_FILE from the environment, and CELL_USD_PER_MTOK (US dollars per million tokens of input,
cache write, cache read and output, comma-separated; empty: no meter) and CELL_BUDGET_USD (0: no budget) when set.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import re
import sqlite3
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
# the token counts of a Messages reply, in the order of the prices (CELL_USD_PER_MTOK, [engine] usd_per_mtok)
KINDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
INFLIGHT = 2  # requests upstream at once: the budget check sees every reply but these

OPUS = "claude-opus-5"
OPUS_RATES = (5, 6.25, 0.5, 25)
CONTEXT = 1_048_576  # conservative upper bound for the standard 1M context


class Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class OpusBudget:
    """One checkout, one durable balance. No rollover and no automatic recovery of uncertain charges."""

    def __init__(self, folder: Path, key: str):
        if not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("invalid campaign key")
        self.key = key
        self.path = folder / f"opus-{key}.sqlite3"

    @contextlib.contextmanager
    def _open(self):
        # mode=rw: restarting a gateway must never silently create another allowance.
        try:
            with contextlib.closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db:
                db.execute("PRAGMA synchronous=FULL")
                with db:
                    yield db
        except sqlite3.Error as exc:
            raise Refused(503, "campaign ledger unavailable") from exc

    def create(self, usd: int):
        if type(usd) is not int or not 1 <= usd <= 20:
            raise ValueError("expected a campaign limit of 1 to 20 whole USD")
        self.path.touch(mode=0o600, exist_ok=False)
        with self._open() as db:
            db.execute("CREATE TABLE budget (id TEXT PRIMARY KEY, cap INTEGER, spent INTEGER, pending INTEGER)")
            db.execute("INSERT INTO budget VALUES (?, ?, 0, 0)", (self.key, usd * 1_000_000))

    def balance(self):
        with self._open() as db:
            row = db.execute("SELECT cap,spent,pending FROM budget WHERE id=?", (self.key,)).fetchone()
            if (not row or any(type(n) is not int or n < 0 for n in row)
                    or not row[1] + row[2] <= row[0] <= 20_000_000):
                raise Refused(503, "invalid campaign ledger")
            return row

    def reserve(self, amount):
        if type(amount) is not int or amount <= 0:
            raise ValueError("a positive reservation is required")
        with self._open() as db:
            updated = db.execute("UPDATE budget SET pending=? WHERE id=? AND pending=0 AND spent>=0"
                                 " AND cap<=20000000 AND spent+?<=cap", (amount, self.key, amount))
            if updated.rowcount != 1:
                raise Refused(402, "campaign cannot cover another request or has an unreconciled charge")

    def settle(self, reserved, actual):
        with self._open() as db:
            if type(actual) is not int or not 0 < actual <= reserved or db.execute(
                    "UPDATE budget SET spent=spent+?,pending=0 WHERE id=? AND pending=?",
                    (actual, self.key, reserved)).rowcount != 1:
                raise Refused(503, "campaign charge requires operator reconciliation")


def _standard_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs) or (obj.get("type") == "ephemeral" and obj.get("ttl", "5m") != "5m"):
        raise ValueError("duplicate key or nonstandard cache lifetime")
    return obj


def _reservation(request):
    """Standard global Messages only. No server tools, premium speeds or extended caching."""
    allowed = {"model", "messages", "system", "max_tokens", "stream", "tools", "tool_choice", "metadata",
               "thinking", "output_config", "stop_sequences", "temperature", "top_k", "top_p", "cache_control"}
    # The pinned CLI always sends this non-compacting edit. Do not enable paid server compaction.
    if request.get("context_management") == {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]}:
        allowed.add("context_management")
    limit, tools = request.get("max_tokens"), request.get("tools", [])
    if (request.keys() - allowed or type(limit) is not int or not 1 <= limit <= 128_000
            or not isinstance(tools, list) or any(not isinstance(t, dict) or "input_schema" not in t
                                                 or t.get("type", "custom") != "custom" for t in tools)):
        raise Refused(400, "campaign requires bounded, standard-rate requests with client tools only")
    # Integer microdollars, rounding up. Budget every input as a five-minute cache write,
    # plus the entire requested output, even though both share the same context window.
    return _microdollars(dict(zip(KINDS, (0, CONTEXT, 0, limit))))


def _microdollars(counts):
    # The four fixed prices are exact multiples of a quarter microdollar per token.
    quarters = sum(counts[k] * int(p * 4) for k, p in zip(KINDS, OPUS_RATES))
    return (quarters + 3) // 4


def message_digest(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 256 and value.isascii() and value.isprintable() and not value.isspace():
        return hashlib.sha256(value.encode()).hexdigest()
    return None


def _accounting(reply: bytes, *, campaign=False) -> tuple[dict[str, int], str | None]:
    """A JSON message or SSE stream. Ambiguous IDs must not change how much the budget meter counts."""
    counts: dict[str, int] = {}
    identifiers = []
    ambiguous = False
    events = []
    final_output = False

    def decode_object(pairs):
        # Keep the meter's existing last-value semantics, but never join a reply
        # with duplicate JSON fields to an item's authoring evidence.
        nonlocal ambiguous
        obj = dict(pairs)
        if len(obj) != len(pairs):
            ambiguous = True
        return obj

    for data in [line[5:] for line in reply.splitlines() if line.startswith(b"data:")] or [reply]:
        try:
            event = json.loads(data, object_pairs_hook=decode_object)
        except ValueError:
            if campaign:
                ambiguous = True
            continue
        if not isinstance(event, dict):
            if campaign:
                ambiguous = True
            continue
        message = event.get("message")
        if campaign:
            kind = event.get("type")
            if kind in ("message", "message_start", "message_delta", "message_stop", "error"):
                events.append(kind)
            if kind in ("message", "message_delta"):
                final = event.get("usage")
                final_output = isinstance(final, dict) and type(final.get("output_tokens")) is int
            if kind in ("message", "message_start"):
                source = event if kind == "message" else message
                initial = source.get("usage") if isinstance(source, dict) else None
                if not isinstance(initial, dict) or not set(KINDS[:3]) <= initial.keys():
                    ambiguous = True
        if event.get("type") == "message":
            identifiers.append(message_digest(event.get("id")))
        elif event.get("type") == "message_start":
            identifiers.append(message_digest(message.get("id")) if isinstance(message, dict) else None)
        for found in (event.get("usage"), message.get("usage") if isinstance(message, dict) else None):
            if not isinstance(found, dict):
                continue
            if campaign:
                cache = found.get("cache_creation") or {}
                tools = found.get("server_tool_use") or {}
                if (any(k in found and (type(found[k]) is not int or found[k] < 0) for k in KINDS)
                        or not isinstance(cache, dict) or cache.get("ephemeral_1h_input_tokens")
                        or not isinstance(tools, dict) or any(tools.values()) or found.get("iterations")
                        or found.get("service_tier", "standard") != "standard"
                        or found.get("speed", "standard") != "standard"):
                    ambiguous = True
            for kind in KINDS:
                if isinstance(value := found.get(kind), int) and not isinstance(value, bool):
                    counts[kind] = max(counts.get(kind, 0), value)
    if campaign and (events not in (["message"], ["message_start", "message_delta", "message_stop"])
                     or not final_output or len(counts) != len(KINDS)):
        ambiguous = True
    return counts, identifiers[0] if not ambiguous and len(identifiers) == 1 else None


def usage(reply: bytes) -> dict[str, int]:
    """Largest value per token kind across message_start and message_delta, or {} without usage."""
    return _accounting(reply)[0]


def spent(log_file: Path, day: str) -> float:
    """What the replies the gateway logged on day (UTC, YYYY-MM-DD) cost at its prices; 0 without a log. A log that
    exists and cannot be read raises, so the day cap never reads it as 0."""
    try:
        text = Path(log_file).read_text(encoding="utf-8")
    except FileNotFoundError:
        return 0.0
    total = 0.0
    for line in text.splitlines():  # ponytail: reads the whole log; rotate it by day if reading it ever shows
        try:
            record = json.loads(line)
        except ValueError:  # a line still being written
            continue
        if isinstance(record, dict) and str(record.get("time", "")).startswith(day):
            cost = record.get("cost_usd")
            total += cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else 0.0
    return total


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())  # the date of the log's time field


class Gateway:
    def __init__(self, upstream: str, deployments, token_file: Path, log_file: Path, prices=(),
                 budget_usd: float = 0.0, *, campaign="") -> None:
        self.upstream, self.deployments = upstream.rstrip("/"), frozenset(deployments)
        self.token_file, self.log_file = Path(token_file), Path(log_file)
        self.prices, self.budget_usd = tuple(prices), budget_usd  # no prices: no meter; budget 0: no refusal
        self.campaign = OpusBudget(self.log_file.parent, campaign) if campaign else None
        if self.campaign and (self.deployments != {OPUS} or self.prices != OPUS_RATES
                              or self.campaign.balance()[0] != budget_usd * 1_000_000):
            raise ValueError("campaign deployment, rates or limit changed")
        self.lock, self.slots = threading.Lock(), threading.BoundedSemaphore(1 if self.campaign else INFLIGHT)
        self.day = _today()
        self.metered = spent(self.log_file, self.day)  # the UTC day's cost so far, at the prices

    def _roll(self) -> None:
        """A new UTC day starts the meter again. Call it holding the lock."""
        if (today := _today()) != self.day:
            self.day, self.metered = today, 0.0

    def check_budget(self) -> None:
        """Refused (402) once the UTC day's metered cost reached the budget."""
        with self.lock:
            self._roll()
            if self.budget_usd and self.metered >= self.budget_usd:
                raise Refused(402, f"the cell's model calls of {self.day} (UTC) cost {self.metered:.4f} USD at the "
                                   f"gateway's prices, its budget of {self.budget_usd:g} USD: no call passes")

    def charge(self, counts: dict[str, int]) -> float | None:
        """The cost of a reply's token counts at the prices, added to the day's meter; None without prices."""
        if not self.prices:
            return None
        cost = round(sum(counts.get(kind, 0) * price for kind, price in zip(KINDS, self.prices)) / 1e6, 6)
        with self.lock:
            self._roll()
            self.metered += cost
        return cost

    def request(self, target: str, body: bytes) -> tuple[str, dict]:
        """The upstream URL and the parsed request for a POST to target, or Refused."""
        url = urllib.parse.urlsplit(target)
        if not target.startswith("/") or url.path != PATH:
            raise Refused(404, f"the gateway passes only POST {PATH}")
        try:
            request = json.loads(body, object_pairs_hook=_standard_object if self.campaign else None)
        except ValueError:
            raise Refused(400, "the body is not supported JSON") from None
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
                with gateway.slots:
                    gateway.check_budget()
                    headers["Authorization"] = f"Bearer {gateway.token()}"
                    if gateway.campaign:
                        reserved = _reservation(request)
                        gateway.campaign.reserve(reserved)
                    self.relay(urllib.request.Request(url, data=body, method="POST", headers=headers), record)
                    if gateway.campaign:
                        # No second HTTP response after the upstream reply. On uncertainty
                        # keep the committed reservation and block every later request.
                        usage = record["usage"]
                        if (record["status"] != 200 or not record.get("message_id_sha256")
                                or usage["output_tokens"] > request["max_tokens"]
                                or sum(usage[k] for k in KINDS[:3]) > CONTEXT):
                            record["error"] = "campaign charge unconfirmed"
                        gateway.log(record)
                        if "error" not in record:
                            try:
                                gateway.campaign.settle(reserved, _microdollars(usage))
                            except Refused:
                                print("campaign settlement failed; reconcile before resuming", file=sys.stderr, flush=True)
                        return
            except Refused as exc:
                return self.refuse(exc, record)
            except (OSError, http.client.HTTPException) as exc:  # the upstream or the caller hung up during the reply
                record["error"] = type(exc).__name__
            gateway.log(record)

        def relay(self, req: urllib.request.Request, record: dict) -> None:
            try:
                resp = urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT_S)
            except urllib.error.HTTPError as exc:  # an error reply goes back as it came, so the caller's retries work
                resp = exc
            except (OSError, http.client.HTTPException) as exc:
                raise Refused(502, f"the upstream call failed: {type(exc).__name__}") from None
            digest, reply, hung_up = hashlib.sha256(), bytearray(), None
            try:
                with resp:
                    record["status"] = resp.getcode()
                    self.send_response(record["status"])
                    self.send_header("Content-Type", resp.headers.get("Content-Type") or "application/json")
                    try:
                        self.end_headers()  # HTTP/1.0 and no Content-Length: the reply ends when the connection closes
                    except OSError as exc:
                        hung_up = exc
                    read = getattr(resp, "read1", resp.read)
                    while chunk := read(CHUNK):  # to the end, also for a caller that hung up: the upstream bills it all
                        digest.update(chunk)
                        reply += chunk
                        record["response_bytes"] += len(chunk)
                        if hung_up is None:
                            try:
                                self.wfile.write(chunk)
                                self.wfile.flush()
                            except OSError as exc:
                                hung_up = exc
            finally:  # a reply cut short is metered as far as it came
                record["usage"], message_pin = _accounting(bytes(reply), campaign=bool(gateway.campaign))
                if message_pin is not None:
                    record["message_id_sha256"] = message_pin
                record["cost_usd"] = gateway.charge(record["usage"])
                record["response_sha256"] = digest.hexdigest()
            if hung_up is not None:
                raise hung_up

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
    prices = tuple(float(p) for p in env.get("CELL_USD_PER_MTOK", "").split(",") if p.strip())
    if prices and len(prices) != len(KINDS):
        raise SystemExit(f"CELL_USD_PER_MTOK needs {len(KINDS)} prices ({', '.join(KINDS)}), got {len(prices)}")
    gateway = Gateway(env["CELL_UPSTREAM"], [d for d in env["CELL_DEPLOYMENTS"].split(",") if d],
                      Path(env["CELL_TOKEN_FILE"]), Path(env["CELL_LOG_FILE"]), prices,
                      float(env.get("CELL_BUDGET_USD") or 0), campaign=env.get("CELL_OPUS_CAMPAIGN", ""))
    print(f"gateway: {PATH} for {', '.join(sorted(gateway.deployments))}; "
          f"metered {gateway.metered:.4f} USD of a {gateway.budget_usd:g} USD budget on {gateway.day}",
          file=sys.stderr, flush=True)
    serve(gateway, "0.0.0.0", 8080).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
