"""The factory's App token (engine/app.py): the RS256 JSON Web Token verifies with OpenSSL, and AppToken keeps one
installation token, scoped to one repository, until shortly before it ends."""

import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ontofactory.engine import app

OPENSSL = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"  # Git for Windows ships one


@pytest.fixture(scope="module")
def key(tmp_path_factory):
    if not Path(OPENSSL).is_file():
        pytest.skip("no openssl to make a key and check the signature")
    tmp = tmp_path_factory.mktemp("app-key")
    run = [OPENSSL, "genrsa", "-traditional", "-out", str(tmp / "key.pem"), "2048"]  # PKCS#1, as GitHub gives
    subprocess.run(run, check=True, capture_output=True)
    subprocess.run([OPENSSL, "rsa", "-in", str(tmp / "key.pem"), "-pubout", "-out", str(tmp / "pub.pem")],
                   check=True, capture_output=True)
    return tmp


def unb64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def verifies(key: Path, message: bytes, signature: bytes) -> bool:
    (key / "message").write_bytes(message)
    (key / "signature").write_bytes(signature)
    out = subprocess.run([OPENSSL, "dgst", "-sha256", "-verify", str(key / "pub.pem"), "-signature",
                          str(key / "signature"), str(key / "message")], capture_output=True, text=True)
    return out.returncode == 0 and "Verified OK" in out.stdout


def test_the_jwt_names_the_app_for_nine_minutes_and_openssl_verifies_its_signature(key):
    token = app.jwt(12345, (key / "key.pem").read_text(), now=1_000_000)
    head, claims, signature = token.split(".")
    assert json.loads(unb64(head)) == {"alg": "RS256", "typ": "JWT"}
    assert json.loads(unb64(claims)) == {"iat": 999_940, "exp": 1_000_540, "iss": "12345"}
    assert verifies(key, f"{head}.{claims}".encode(), unb64(signature))
    assert not verifies(key, f"{head}.{claims}x".encode(), unb64(signature))


def test_a_key_in_another_form_is_refused():
    with pytest.raises(ValueError, match="PKCS#1"):
        app.private_key("-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n")


def test_app_token_mints_once_for_the_one_repository_and_again_near_the_end(key, tmp_path):
    (tmp_path / "app.json").write_text(json.dumps({"app_id": 7, "slug": "s", "key": str(key / "key.pem")}))
    now, calls = [1_000_000.0], []

    def api(method, path, bearer, body=None):
        calls.append((method, path, body, json.loads(unb64(bearer.split(".")[1]))["iss"]))
        if method == "GET":
            return {"id": 99}
        return {"token": f"ghs_{len(calls)}", "expires_at": "1970-01-12T14:46:40Z"}  # 1_003_600: an hour on

    token = app.AppToken("acme/larkspur-erp", tmp_path, api=api, clock=lambda: now[0])
    assert token() == "ghs_2"
    assert calls == [("GET", "/repos/acme/larkspur-erp/installation", None, "7"),
                     ("POST", "/app/installations/99/access_tokens", {"repositories": ["larkspur-erp"]}, "7")]
    now[0] = 1_003_600 - app.REFRESH_S - 1
    assert token() == "ghs_2" and len(calls) == 2
    now[0] = 1_003_600 - app.REFRESH_S + 1
    assert token() == "ghs_4" and len(calls) == 4
