"""Microsoft-Decision-1.1 `systemone` backend: one POST per work item, whose answers decide its route.

The request and reply follow Microsoft Learn's "Deploy and use Microsoft-Decision-1.1 in Microsoft Foundry":
`model` is the deployment name, `state` is text or JSON (policy.route sends state.routing_state as a JSON object), a
noul question's criteria are keyed true and false, a noul answer is a probability under `noul`, a choice answer has
`probabilities` over its options and a `confidence`, and the reply's own `model` names the model behind the
deployment. policy.route decides each question this reply answers usably, and stops the route when it names an error.

Auth is an `api-key` header when ONTOFACTORY_DECISION_API_KEY is set, else an Entra bearer
token from `az account get-access-token`, for the tenant ONTOFACTORY_DECISION_TENANT names when it is set
(`--tenant`), else for az's default. The credential is never logged, printed or put in
an error message, and never follows a redirect: the endpoint must be https and a 3xx reply
is a failure. Any failure, or a missing or malformed answer, yields None for that question.
The error ask() returns names only the exception type, the HTTP status and the service's own error
code from a non-2xx body; the details go to the log with every form of the secret redacted.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ..engine.claude import on_path
from .contract import CHOICE, Question

log = logging.getLogger(__name__)

ROUTE = "/providers/microsoft/v1/systemone"
RESOURCE = "https://cognitiveservices.azure.com"
DEFAULT_TIMEOUT = 20.0
AZ_TIMEOUT = 60.0
ENV_ENDPOINT = "ONTOFACTORY_DECISION_ENDPOINT"
ENV_DEPLOYMENT = "ONTOFACTORY_DECISION_DEPLOYMENT"
ENV_API_KEY = "ONTOFACTORY_DECISION_API_KEY"
ENV_TIMEOUT = "ONTOFACTORY_DECISION_TIMEOUT"
ENV_TENANT = "ONTOFACTORY_DECISION_TENANT"  # the Entra tenant az gets the token for (--tenant); unset: az's default
NOUL_KEYS = {"yes": "true", "no": "false"}  # Decision-1.1 keys a noul question's criteria true and false
_CODE = re.compile(r"[A-Za-z][\w.-]{0,63}")  # a service error code such as PermissionDenied, never free text
_TENANT = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")  # a tenant id or domain, never anything az reads as an option


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None  # the 3xx surfaces as an HTTPError, so the credential header goes nowhere else


_OPEN = urllib.request.build_opener(_NoRedirect).open


class Md1Error(Exception):
    """A failure reaching the decision service. Messages never carry a credential."""


def _prob(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if 0.0 <= value <= 1.0 else None  # NaN fails both comparisons


def parse_answer(question: Question, raw: object) -> dict[str, float] | None:
    """Normalised probabilities for one question, or None when the answer is unusable.

    A choice answer needs `probabilities` over the question's labels (the `choice` field is
    not trusted on its own because thresholds need probabilities). A noul answer needs
    `noul` = p_yes in [0, 1].
    """
    if not isinstance(raw, dict):
        return None
    if question.type != CHOICE:
        p = _prob(raw.get("noul"))
        return None if p is None else {"yes": p, "no": 1.0 - p}
    probs = raw.get("probabilities")
    if not isinstance(probs, dict) or not probs:
        return None
    probs = {str(k).strip().lower(): v for k, v in probs.items()}
    if set(probs) - set(question.labels):
        return None
    vals = {label: _prob(probs.get(label, 0.0)) for label in question.labels}
    if None in vals.values():
        return None
    total = sum(vals.values())
    return {label: p / total for label, p in vals.items()} if total > 0 else None


@dataclass
class Md1Client:
    endpoint: str
    deployment: str
    api_key: str | None = None
    timeout: float = DEFAULT_TIMEOUT
    urlopen: Callable = _OPEN
    run: Callable = subprocess.run
    which: Callable = on_path  # PATH only: shutil.which looks in the working folder first on Windows
    tenant: str | None = None  # az's --tenant; None leaves the choice to az

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kw) -> Md1Client | None:
        """Client from ONTOFACTORY_DECISION_* variables, or None when no endpoint is set."""
        env = os.environ if env is None else env
        endpoint = (env.get(ENV_ENDPOINT) or "").strip()
        if not endpoint:
            return None
        if not endpoint.lower().startswith("https://"):
            raise ValueError(f"{ENV_ENDPOINT} must be an https:// URL: the credential never travels in clear text")
        deployment = (env.get(ENV_DEPLOYMENT) or "").strip()
        if not deployment:
            raise ValueError(f"{ENV_ENDPOINT} is set but {ENV_DEPLOYMENT} is not")
        key = (env.get(ENV_API_KEY) or "").strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
            raise ValueError(f"{ENV_API_KEY} contains a control character")  # never the key itself
        tenant = (env.get(ENV_TENANT) or "").strip()
        if tenant and not _TENANT.fullmatch(tenant):
            raise ValueError(f"{ENV_TENANT} must be a tenant id or domain name")
        timeout = float(env.get(ENV_TIMEOUT) or DEFAULT_TIMEOUT)
        return cls(endpoint.rstrip("/"), deployment, key or None, timeout, tenant=tenant or None, **kw)

    def _credential(self) -> tuple[str, str]:
        """(header name, secret). The secret stays in this call chain only."""
        if self.api_key:
            return "api-key", self.api_key
        az = self.which("az")
        if not az:
            raise Md1Error(f"Azure CLI 'az' not found and {ENV_API_KEY} is not set")
        tenant = ["--tenant", self.tenant] if self.tenant else []
        try:
            proc = self.run([az, "account", "get-access-token", "--resource", RESOURCE,
                             "--query", "accessToken", "-o", "tsv", *tenant],
                            capture_output=True, text=True, timeout=AZ_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as e:
            raise Md1Error(f"az get-access-token failed: {type(e).__name__}") from None
        token = (proc.stdout or "").strip()
        if proc.returncode != 0 or not token:
            first = ((proc.stderr or "").strip().splitlines() or ["no token on stdout"])[0]
            log.warning("az get-access-token: %s", first[:200])  # az's own words stay in the local log
            raise Md1Error(f"az get-access-token exited {proc.returncode}")
        return "Authorization", token

    def payload(self, state: str | dict, questions: Sequence[Question]) -> dict:
        return {"model": self.deployment, "state": state,
                "questions": {q.name: {"type": q.type, "instructions": q.instructions,
                                       "criteria": {k if q.type == CHOICE else NOUL_KEYS.get(k, k): v
                                                    for k, v in q.criteria.items()}} for q in questions}}

    def ask(self, state: str | dict, questions: Sequence[Question]) -> dict:
        """The reply as the route line keeps it: "answers", probabilities per question name (None where unusable);
        "confidence", the service's confidence per question that gave one; "model", the model the reply names;
        and "error", what failed (None when the call worked), never holding the credential."""
        reply: dict = {"answers": {q.name: None for q in questions}, "confidence": {}, "model": None, "error": None}
        secret = ""
        try:
            header, secret = self._credential()
            value = f"Bearer {secret}" if header == "Authorization" else secret
            req = urllib.request.Request(
                self.endpoint + ROUTE, method="POST",
                data=json.dumps(self.payload(state, questions)).encode("utf-8"),
                headers={"Content-Type": "application/json", header: value})
            with self.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 - every failure leaves the answers empty and names the error
            code = _service_code(e, secret)
            log.warning("md1 call failed: %s%s", _redact(f"{type(e).__name__}: {e}", secret)[:300],
                        f"; service error code {code}" if code else "")
            reply["error"] = _brief(e) + (f" {code}" if code else "")
            return reply
        if isinstance(body, dict) and isinstance(body.get("model"), str):
            reply["model"] = body["model"]
        answers = body.get("answers") if isinstance(body, dict) else None
        if not isinstance(answers, dict):
            reply["error"] = "md1 response has no 'answers' object"
            return reply
        for q in questions:
            raw = answers.get(q.name)
            reply["answers"][q.name] = parse_answer(q, raw)
            confidence = _prob(raw.get("confidence")) if isinstance(raw, dict) else None
            if confidence is not None:
                reply["confidence"][q.name] = confidence
        return reply


def _service_code(e: BaseException, secret: str) -> str | None:
    """The service's own error code from a non-2xx body ({"error": {"code": ...}} or a top-level code), when it is
    a plain token. Never the message, which can echo a request header, and never anything that held the secret."""
    if not isinstance(e, urllib.error.HTTPError):
        return None
    try:
        body = json.loads(e.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - no body, or not JSON
        return None
    err = body.get("error") if isinstance(body, dict) else None
    code = (err if isinstance(err, dict) else body if isinstance(body, dict) else {}).get("code")
    code = _redact(code, secret) if isinstance(code, str) else ""
    return code if _CODE.fullmatch(code) else None


def _brief(e: BaseException) -> str:
    """What failed, without any text the exception carries: the type, the HTTP status, or our own
    Md1Error message (which never holds a secret or az output)."""
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTPError {e.code}"
    return f"Md1Error: {e}" if isinstance(e, Md1Error) else type(e).__name__


def _redact(text: str, secret: str) -> str:
    """text with the secret removed in each form an error message may show it: as given, stripped,
    and escaped the way a str or bytes repr prints it ('KEY\\n' for a trailing newline)."""
    if not secret:
        return text
    forms = {secret, secret.strip(), repr(secret)[1:-1], repr(secret.encode("utf-8", "replace"))[2:-1]}
    for form in sorted(filter(None, forms), key=len, reverse=True):
        text = text.replace(form, "***")
    return text
