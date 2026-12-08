"""Host-side transport for the two pinned Bend checker actions. No verdict parsing here."""
from __future__ import annotations

import csv
import io
import logging
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from ..engine.claude import host_env

_ACTIONS = {
    "inspect": ("/opt/bend/bin/inspect", "/work/verify-input.json"),
    "verdict": ("/opt/bend/bin/bend", "/work/CHECK.bend", "--verdict"),
}
_CID = re.compile(rb"[0-9a-f]{64}")
_PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")
_CLIENT_SETTINGS = ("DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CERT_PATH",
                    "DOCKER_TLS", "DOCKER_TLS_VERIFY", "XDG_RUNTIME_DIR")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CellResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    error: str | None


def _failure(result: CellResult, error: str, limit: int) -> CellResult:
    out = result.stdout[:limit]
    return CellResult(result.returncode, out, result.stderr[:limit - len(out)], error)


def _outside_inputs(path: Path, snapshot: Path) -> bool:
    cwd = Path.cwd()
    return not path.is_relative_to(snapshot) and not (cwd != cwd.parent and path.is_relative_to(cwd))


def _docker_cli(snapshot: Path, folders: list[Path]) -> Path | None:
    # Windows may execute batch files via a shell even with shell=False. Only use docker.exe.
    name = "docker.exe" if os.name == "nt" else "docker"
    for folder in folders:
        executable = (folder / name).resolve()
        if _outside_inputs(executable, snapshot) and executable.is_file() and os.access(executable, os.X_OK):
            return executable
    return None


def _argv(docker: Path, cidfile: Path, label: str, snapshot: Path, image: str, action: str) -> list[str]:
    # --mount parses CSV *after* argv parsing. A comma or quote in a literal host path isn't a mount option.
    record = io.StringIO(newline="")
    csv.writer(record).writerow(("type=bind", f"source={snapshot}", "target=/work", "readonly",
                                "bind-recursive=disabled"))
    executable, *args = _ACTIONS[action]
    env = ["HOME=/tmp", "BENDTT=/opt/bend/bin/bendtt", "BEND_NO_TELEMETRY=1"]
    # Docker implicitly injects upper AND lowercase proxy values from its client's config.json.
    env.extend(key + "=" for p in _PROXIES for key in (p, p.lower()))
    return [
        str(docker), "run", "--rm", "--cidfile", str(cidfile), "--label", label,
        "--platform", "linux/amd64", "--pull", "never", "--network", "none", "--read-only",
        "--user", "65534:65534", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "128", "--memory", "512m", "--memory-swap", "512m", "--cpus", "1",
        "--log-driver", "none", "--no-healthcheck",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", "--workdir", "/tmp",
        "--mount", record.getvalue().removesuffix("\r\n"), *(arg for v in env for arg in ("--env", v)),
        "--entrypoint", executable, image, *args,
    ]


def _capture(argv: list[str], cwd: Path, env: dict[str, str], deadline: float, limit: int) -> CellResult:
    buffers = (bytearray(), bytearray())
    lock = threading.Lock()
    failed = threading.Event()

    def drain(pipe, buf: bytearray) -> None:
        try:
            with pipe:
                while chunk := pipe.read(8192):
                    with lock:
                        room = limit - len(buffers[0]) - len(buffers[1])
                        buf.extend(chunk[:room])
                        if len(chunk) > room:
                            failed.set()
                            return
        except OSError:
            failed.set()

    proc = None
    readers = []
    error = None
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, shell=False, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                creationflags=_NO_WINDOW, start_new_session=os.name != "nt")
        for pipe, buf in zip((proc.stdout, proc.stderr), buffers):
            t = threading.Thread(target=drain, args=(pipe, buf), daemon=True)
            t.start()
            readers.append(t)
        while True:
            done = proc.poll() is not None and not any(t.is_alive() for t in readers)
            if failed.is_set():
                error = "protocol-error"
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                error = "timeout"
                break
            if done:
                break
            failed.wait(min(remaining, 0.02))
    except KeyboardInterrupt:
        error = "cancelled"
    except OSError:
        error = "unavailable"
    finally:
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                _LOG.warning("Could not confirm Docker client exit (pid %d)", proc.pid)
                error = error or "unavailable"
            for t in readers:
                t.join(timeout=0.25)
    with lock:
        return CellResult(None if proc is None else proc.returncode, bytes(buffers[0]), bytes(buffers[1]), error)


def _owned_id(cidfile: Path) -> str | None:
    try:
        with cidfile.open("rb") as f:
            raw = f.read(67)
    except FileNotFoundError:
        return None
    except OSError:
        _LOG.warning("Could not read the Bend container ID; checking its owner label instead")
        return None
    cid = raw.rstrip(b"\r\n")
    return cid.decode("ascii") if len(raw) < 67 and _CID.fullmatch(cid) else None


def _remove_owned(docker: Path, cwd: Path, env: dict[str, str], label: str, cid: str | None) -> None:
    deadline = time.monotonic() + 5
    while cid is None:
        # A cancelled create may still be registering at the daemon. Allow time for removal, too.
        found = _capture([str(docker), "ps", "--all", "--quiet", "--no-trunc", "--filter", f"label={label}"],
                         cwd, env, deadline, 256)
        raw = found.stdout.rstrip(b"\r\n")
        if not (found.returncode or found.error or found.stderr or raw) and time.monotonic() < deadline - 3:
            time.sleep(0.1)
            continue
        if found.error or found.returncode or found.stderr or not _CID.fullmatch(raw):
            _LOG.warning("No confirmed Bend container ID during cleanup (%s)", label)
            return
        cid = raw.decode("ascii")
    removed = _capture([str(docker), "rm", "--force", "--volumes", cid], cwd, env, deadline, 1024)
    if removed.error or removed.returncode:
        # Keep the original nonpassing result. Don't present cleanup diagnostics as checker output.
        _LOG.warning("Could not confirm removal of Bend container %s (%s): %s, exit %s",
                     cid, label, removed.error, removed.returncode)


def run_bend_cell(snapshot: Path, image: str, action: str, *, timeout_s: float = 120,
                  max_output: int = 65536) -> CellResult:
    """Run on a trusted daemon sharing the caller-staged snapshot, using an operator-approved image ID.

    The output budget is shared by stdout and stderr. Overflow is a protocol error, never a
    truncated success. A synchronous KeyboardInterrupt cancels the call. Bounded cleanup after
    the deadline is separate from checker runtime. A normal checker exit (even nonzero) is raw
    evidence, not acceptance. Docker's reserved exits 125 through 127 indicate unavailable tooling.
    The caller owns snapshot isolation, read permissions and contents (including excluding credentials).
    """
    invalid = CellResult(None, b"", b"", "protocol-error")
    unavailable = CellResult(None, b"", b"", "unavailable")
    if (not isinstance(image, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            or not isinstance(action, str) or action not in _ACTIONS
            or type(timeout_s) not in (int, float) or not 0 < timeout_s <= sys.float_info.max
            or type(max_output) is not int or max_output < 0):
        return invalid
    try:
        info = snapshot.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return invalid
        snapshot = snapshot.resolve(strict=True)
        if "\r" in str(snapshot) or "\n" in str(snapshot):
            return invalid
    except (OSError, ValueError):
        return invalid

    try:
        deadline = time.monotonic() + timeout_s
        dirs = (Path(s).resolve() for s in os.get_exec_path() if Path(s).is_absolute())
        folders = [p for p in dirs if _outside_inputs(p, snapshot)]
        docker = _docker_cli(snapshot, folders)
        if docker is None:
            return unavailable
        env = host_env()
        env.update((key, os.environ[key]) for key in _CLIENT_SETTINGS if key in os.environ)
        env["PATH"] = os.pathsep.join(map(str, folders))
        temp = Path(tempfile.gettempdir()).resolve()
        if temp.is_relative_to(snapshot):
            return invalid
        with tempfile.TemporaryDirectory(prefix="ontofactory-bend-", dir=temp) as private:
            cwd = Path(private)
            # Check the locally installed image itself, not just the requested --platform.
            meta = _capture([str(docker), "image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", image],
                            cwd, env, deadline, max(256, max_output))
            expected = (image + " linux/amd64").encode("ascii")
            if meta.error or meta.returncode or meta.stderr or meta.stdout not in (expected + b"\n", expected + b"\r\n"):
                return _failure(meta, meta.error or "unavailable", max_output)
            if time.monotonic() >= deadline:
                return CellResult(None, b"", b"", "timeout")
            cidfile = cwd / "cid"
            label = "ontofactory.bend.owner=" + uuid.uuid4().hex
            cmd = _argv(docker, cidfile, label, snapshot, image, action)
            result = unavailable
            try:
                result = _capture(cmd, cwd, env, deadline, max_output)
                cid = _owned_id(cidfile)
                if result.error is None:
                    if cid and result.returncode not in (125, 126, 127):
                        return result
                    result = replace(result, error="unavailable" if result.returncode else "protocol-error")
            except KeyboardInterrupt:
                result = replace(result, error="cancelled")
                cid = _owned_id(cidfile)
            if cid or result.error != "unavailable" or result.returncode is not None:
                _remove_owned(docker, cwd, env, label, cid)
            return result
    except OSError:
        return unavailable
    except KeyboardInterrupt:
        return CellResult(None, b"", b"", "cancelled")
