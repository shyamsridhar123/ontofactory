"""Verify an immutable copy of an enrolled item's declared Bend inputs.

The caller supplies the previously approved native digest and a trusted Linux
image ID, not a command, mutable tag, candidate-controlled receipt or agent log.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .bend_app_snapshot import _FILTER_KEYS, _git_command, _require_no_filters
from .bend_cell import run_bend_cell
from .bend_evidence import BendEvidence, BendIdentity, BendOutcome
from .bend_manifest import BendManifest, load_manifest


@dataclass(frozen=True)
class BendCheck:
    evidence: BendEvidence
    diagnostics: bytes


def _git(repo: Path, *args: str) -> bytes:
    timeout = 30
    if args and args[0] == "status":
        started = time.monotonic()
        _require_no_filters(_git(repo, *_FILTER_KEYS))
        timeout = max(0, timeout - (time.monotonic() - started))
    try:
        command, env = _git_command(repo, *args)
    except FileNotFoundError as exc:
        raise ValueError("a trusted Git client is required") from exc
    proc = subprocess.run(command,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False,
                          env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError("cannot read the selected Git candidate: " + proc.stderr[:250].decode(errors="replace"))
    return proc.stdout


def _copy_blobs(repo: Path, revision: str, files: tuple[str, ...], work: Path) -> None:
    """Read immutable regular blobs only; no checkout, working-tree files, filters, links or archive attributes."""
    records = _git(repo, "ls-tree", "-r", "-z", revision, "--", *files)
    remaining = set(files)
    for line in records.split(b"\0"):
        if not line:
            continue
        meta, name = line.split(b"\t", 1)
        mode, kind, oid = meta.split()
        rel = name.decode("utf-8")
        if rel not in remaining or kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("candidate path is not a declared regular Git blob")
        remaining.remove(rel)
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(_git(repo, "cat-file", "blob", oid.decode("ascii")))
    if remaining:
        raise ValueError("missing declared file at selected commit: " + ", ".join(sorted(remaining)))


def check_bend(root: Path, manifest: BendManifest, *, revision: str, expected_approval: str, image: str,
               cell=run_bend_cell) -> BendCheck:
    """Check the selected HEAD commit, never uncommitted working files. Recheck HEAD before accepting."""
    digest = image.removeprefix("sha256:")
    if not re.fullmatch("sha256:[0-9a-f]{64}", image) or not re.fullmatch("[0-9a-f]{64}", expected_approval):
        raise ValueError("trusted image ID and approval digest must be SHA256")
    if not re.fullmatch("[0-9a-f]{40}", revision) or _git(root, "cat-file", "-t", revision) != b"commit\n":
        raise ValueError("a full Git commit is required")
    log = [{"commit": revision}]
    with tempfile.TemporaryDirectory(prefix="ontofactory-bend-") as temp:
        # The outer 0700 directory protects the host snapshot. The mounted inner
        # directory must be traversable by the non-root UID in the Linux cell.
        work = Path(temp) / "snapshot"
        work.mkdir()
        # All files, including the glue/test bytes used for identity, originate in the
        # same copy. Only declared Bend sources are legal proof dependencies.
        files = (*manifest.approved_files, *manifest.candidate_files)
        _copy_blobs(root, revision, files, work)
        committed = load_manifest(work, manifest.spec.rsplit("/", 1)[0], manifest.item)
        if manifest != committed:
            raise ValueError("supplied manifest differs from the selected commit")
        identity = BendIdentity(backend="bend", item=manifest.item, subject=manifest.subject,
                                entrypoint=manifest.entrypoint, approval_sha256=manifest.approval_digest(work),
                                snapshot_sha256=manifest.candidate_digest(work), toolchain_sha256=digest,
                                required_laws=manifest.required_laws)

        def finish(outcome):
            notes = json.dumps(log, separators=(",", ":"), sort_keys=True).encode()
            return BendCheck(BendEvidence(version=1, producer="host-verifier", identity=identity, outcome=outcome,
                                         accepted_laws=identity.required_laws if outcome == BendOutcome.KERNEL_ACCEPTED
                                         else (), diagnostics_sha256=hashlib.sha256(notes).hexdigest()), notes)

        def at_head():
            return _git(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip() == revision

        if identity.approval_sha256 != expected_approval or not at_head():
            return finish(BendOutcome.STALE)
        law = f"{manifest.spec}/LAWS.bend"
        request = {"laws": law, "proof": manifest.proof, "required": list(identity.required_laws),
                   "subject": manifest.subject, "entrypoint": manifest.entrypoint,
                   "allowed": [p for p in files if p.endswith(".bend")],
                   "production": [p for p in manifest.candidate_files
                                  if p.endswith(".bend") and not p.startswith("proofs/")],
                   "lawHelpers": [p for p in manifest.approved_files if p.endswith(".bend") and p != law]}
        # 'x' refuses collisions with candidate paths; candidate bytes are never
        # interpreted as instructions to set flags or select the verifier binary.
        with (work / "CHECK.bend").open("x", encoding="utf-8", newline="\n") as f:
            f.write(f"import ./{law} as Laws\nimport ./{manifest.proof} as Proof\n")
        with (work / "verify-input.json").open("x", encoding="utf-8") as f:
            json.dump(request, f)
        if os.name != "nt":
            work.chmod(0o755)
            for path in work.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
        for action in ("inspect", "verdict"):
            result = cell(work, image, action)
            log.append({"action": action, "returncode": result.returncode, "error": result.error,
                        "stdout": base64.b64encode(result.stdout).decode(),
                        "stderr": base64.b64encode(result.stderr).decode()})
            if result.error:
                errors = {"timeout": BendOutcome.TIMEOUT, "unavailable": BendOutcome.UNAVAILABLE,
                          "cancelled": BendOutcome.CANCELLED, "protocol-error": BendOutcome.PROTOCOL_ERROR}
                return finish(errors.get(result.error, BendOutcome.PROTOCOL_ERROR))
            if result.returncode != 0:
                if action == "verdict" and result.stderr.startswith(b"Error: BendTT infrastructure:"):
                    return finish(BendOutcome.UNAVAILABLE)
                marker = b"BEND INPUT REJECTED:" if action == "inspect" else b"SOME PROOFS FAIL"
                if result.returncode == 1 and not result.stdout and result.stderr.startswith(marker):
                    return finish(BendOutcome.INVALID_OR_INCOMPLETE)
                return finish(BendOutcome.PROTOCOL_ERROR)
            expected = (json.dumps({"version": 1, "laws": list(identity.required_laws)},
                                   separators=(",", ":")).encode() if action == "inspect" else b"ALL PROOFS CHECK")
            if result.stderr or result.stdout not in (expected + b"\n", expected + b"\r\n"):
                return finish(BendOutcome.PROTOCOL_ERROR)
        if not at_head():
            return finish(BendOutcome.STALE)
        return finish(BendOutcome.KERNEL_ACCEPTED)
