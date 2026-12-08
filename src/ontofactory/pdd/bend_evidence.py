"""Version 1 Bend kernel verdicts. Parsing a verdict does not authenticate its producer.

The verifier host owns the digest of the exact evidence bytes it issued. A consumer
needs that digest from a protected source, plus the independently expected identity.
Neither a self-reported digest nor the producer label provides that provenance.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from enum import StrEnum


class BendOutcome(StrEnum):
    KERNEL_ACCEPTED = "kernel-accepted"
    INVALID_OR_INCOMPLETE = "invalid-or-incomplete"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    PROTOCOL_ERROR = "protocol-error"
    STALE = "stale"
    CANCELLED = "cancelled"


def _text(field: str, value: str) -> None:
    if not isinstance(value, str) or not value.isprintable() or not value or value != value.strip():
        raise ValueError(f"{field} must be nonempty, unpadded printable text")


def _digest(field: str, value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"{field} must be a lowercase 64-hex SHA256")


def _laws(field: str, values: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)):
        raise ValueError(f"{field} must be a sequence of law IDs")
    for law in values:
        _text(field, law)
    if len(set(values)) != len(values):
        raise ValueError(f"{field} must not contain duplicate law IDs")
    return tuple(sorted(values))


@dataclass(frozen=True, slots=True, kw_only=True)
class BendIdentity:
    """Manifest subject and entrypoint, approved laws, exact candidate and pinned toolchain."""

    backend: str
    item: str
    subject: str
    entrypoint: str
    approval_sha256: str
    snapshot_sha256: str
    toolchain_sha256: str
    required_laws: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.backend != "bend":
            raise ValueError("backend must be bend")
        for field in ("item", "subject", "entrypoint"):
            _text(field, getattr(self, field))
        if not self.subject.endswith(".bend"):
            raise ValueError("subject must name a .bend source")
        for field in ("approval_sha256", "snapshot_sha256", "toolchain_sha256"):
            _digest(field, getattr(self, field))
        laws = _laws("required_laws", self.required_laws)
        if not laws:
            raise ValueError("required_laws must not be empty")
        object.__setattr__(self, "required_laws", laws)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True, kw_only=True)
class BendEvidence:
    """A reported outcome, not proof of origin, theorem falsity or compiled behavior."""

    version: int
    producer: str
    identity: BendIdentity
    outcome: BendOutcome
    accepted_laws: tuple[str, ...]
    diagnostics_sha256: str

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != 1:
            raise ValueError("version must be integer 1")
        if self.producer != "host-verifier":
            raise ValueError("producer must be host-verifier")
        if not isinstance(self.identity, BendIdentity):
            raise ValueError("identity must be a BendIdentity")
        _digest("diagnostics_sha256", self.diagnostics_sha256)
        try:
            outcome = BendOutcome(self.outcome)
        except ValueError as exc:
            raise ValueError(f"unknown Bend outcome: {self.outcome!r}") from exc
        laws = _laws("accepted_laws", self.accepted_laws)
        if laws != (self.identity.required_laws if outcome is BendOutcome.KERNEL_ACCEPTED else ()):
            raise ValueError("accepted_laws must cover exactly required_laws for kernel-accepted, else be empty")
        object.__setattr__(self, "outcome", outcome)
        object.__setattr__(self, "accepted_laws", laws)

    def to_bytes(self) -> bytes:
        """Stable UTF-8 JSON. The host pins the bytes it actually stores."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes) -> BendEvidence:
        """Decode a closed-schema record. No file reads, verifier execution or trust decision."""
        fields = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
        if not isinstance(fields, dict) or not isinstance(fields.get("identity"), dict):
            raise ValueError("expected a Bend evidence object with an identity object")
        try:
            fields["identity"] = BendIdentity(**fields["identity"])
            return cls(**fields)
        except TypeError as exc:  # unknown or missing constructor fields
            raise ValueError(str(exc)) from exc


def accepted_host_laws(data: bytes, *, expected: BendIdentity, host_record_sha256: str | None) -> tuple[str, ...]:
    """Return all accepted laws or none. Malformed pinned records raise ValueError.

    Supply the pin from the verifier host, never from the presented record. Matching
    historical bytes authenticates no new run and does not check the diagnostic blob.
    """
    if type(data) is not bytes:
        raise TypeError("data must be immutable bytes")
    if host_record_sha256 is None or hashlib.sha256(data).hexdigest() != host_record_sha256:
        return ()
    evidence = BendEvidence.from_bytes(data)
    if evidence.outcome is BendOutcome.KERNEL_ACCEPTED and evidence.identity == expected:
        return evidence.accepted_laws
    return ()
