"""The factory's GitHub App: an installation token for one repository, minted from the App's key with the stdlib.

tools/github_app.py creates the App and saves app.json and the key under APP_DIR, outside every repository. A
token is a JSON Web Token signed RS256 with the key (RSASSA-PKCS1-v1_5 over SHA-256, RFC 8017 section 8.2),
traded for an installation token scoped to the one repository (GitHub's "Authenticating as a GitHub App
installation"). Tokens live an hour; AppToken keeps one until REFRESH_S before it ends.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path

APP_DIR = Path.home() / ".ontofactory" / "github-app"
API = "https://api.github.com"
REFRESH_S = 300
# DER DigestInfo prefix for SHA-256 (RFC 8017 section 9.2, note 1)
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def _der(data: bytes, at: int) -> tuple[int, int, int]:
    """(tag, start of the value, end of the value) of the DER element at data[at]."""
    tag, size, at = data[at], data[at + 1], at + 2
    if size & 0x80:
        count = size & 0x7F
        size, at = int.from_bytes(data[at:at + count], "big"), at + count
    return tag, at, at + size


def private_key(pem: str) -> tuple[int, int]:
    """(n, d) of a PKCS#1 RSA private key, the BEGIN RSA PRIVATE KEY form GitHub hands out."""
    if "BEGIN RSA PRIVATE KEY" not in pem:
        raise ValueError("expected a PKCS#1 key (BEGIN RSA PRIVATE KEY), as GitHub gives an App")
    body = "".join(line for line in pem.strip().splitlines() if not line.startswith("-----"))
    data = base64.b64decode(body)
    tag, at, end = _der(data, 0)
    ints = []
    while at < end and len(ints) < 4:  # version, n, e, d
        tag, start, at = _der(data, at)
        if tag != 0x02:
            raise ValueError("not an RSA private key: expected INTEGERs in the key's SEQUENCE")
        ints.append(int.from_bytes(data[start:at], "big"))
    return ints[1], ints[3]


def sign(message: bytes, n: int, d: int) -> bytes:
    """RSASSA-PKCS1-v1_5 with SHA-256."""
    k = (n.bit_length() + 7) // 8
    digest = SHA256_PREFIX + hashlib.sha256(message).digest()
    em = b"\x00\x01" + b"\xff" * (k - 3 - len(digest)) + b"\x00" + digest
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt(app_id: int | str, pem: str, now: float | None = None) -> str:
    """The App's JSON Web Token: issued 60 s back for clock drift, ending 9 minutes on (GitHub allows 10)."""
    now = int(time.time() if now is None else now)
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}, separators=(",", ":")).encode())
    n, d = private_key(pem)
    return f"{head}.{claims}.{_b64(sign(f'{head}.{claims}'.encode(), n, d))}"


def _api(method: str, path: str, bearer: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {bearer}",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ontofactory"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


class AppToken:
    """A callable that returns an installation token for repo (owner/name), scoped to that repository only."""

    def __init__(self, repo: str, app_dir: Path | None = None, api=_api, clock=time.time) -> None:
        meta = json.loads(((app_dir or APP_DIR) / "app.json").read_text(encoding="utf-8"))
        self.repo, self.app_id, self.key = repo, meta["app_id"], Path(meta["key"])
        self._api, self._clock = api, clock
        self._token, self._ends = "", 0.0

    def __call__(self) -> str:
        if self._clock() < self._ends - REFRESH_S:
            return self._token
        bearer = jwt(self.app_id, self.key.read_text(encoding="ascii"), self._clock())
        installation = self._api("GET", f"/repos/{self.repo}/installation", bearer)["id"]
        reply = self._api("POST", f"/app/installations/{installation}/access_tokens", bearer,
                          {"repositories": [self.repo.split("/", 1)[1]]})
        self._token = reply["token"]
        self._ends = datetime.fromisoformat(reply["expires_at"].replace("Z", "+00:00")).timestamp()
        return self._token
