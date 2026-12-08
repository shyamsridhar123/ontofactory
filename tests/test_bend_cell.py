"""The stand-in is a native Python process, not Docker or a Bend verifier."""
import csv
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ontofactory.pdd import bend_cell as cell


IMAGE = "sha256:" + "ab" * 32
CID = "42" * 32
PYTHON = getattr(sys, "_base_executable", sys.executable)


@pytest.fixture
def snapshot(tmp_path):
    p = tmp_path / ("snapshot with spaces, & --literal" + (' "quoted"' if os.name != "nt" else ""))
    p.mkdir()
    return p


class Client:
    """Record actual argv/options; replace only the executable with a harmless probe."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.processes = []
        self.claim = True
        self.metadata = f"print({IMAGE + ' linux/amd64'!r})"
        self.run = "import sys; sys.exit(0)"
        self.remove = "import sys; sys.exit(0)"
        self.listed = [""]
        self.interrupt = False
        popen = subprocess.Popen
        monkeypatch.setattr(cell, "_docker_cli", lambda *_: Path(PYTHON))

        def launch(argv, **kwargs):
            self.calls.append((argv, kwargs))
            if argv[1] == "image":
                body = self.metadata
            elif argv[1] == "run":
                claim = Path(argv[argv.index("--cidfile") + 1])
                if self.claim:
                    claim.write_bytes(CID.encode())
                body = self.run
            elif argv[1] == "ps":
                listed = self.listed.pop(0) if len(self.listed) > 1 else self.listed[0]
                body = f"print({listed!r})"
            else:
                assert argv[1] == "rm"
                body = self.remove
            proc = popen([PYTHON, "-I", "-S", "-c", body, *argv[1:]], **kwargs)
            self.processes.append(proc)
            if self.interrupt and argv[1] == "run":
                poll = proc.poll

                def cancel_once():
                    proc.poll = poll
                    raise KeyboardInterrupt

                proc.poll = cancel_once
            return proc

        monkeypatch.setattr(subprocess, "Popen", launch)

    @property
    def commands(self):
        return [argv[1:] for argv, _ in self.calls if argv[1] != "image"]


@pytest.fixture
def client(monkeypatch):
    return Client(monkeypatch)


@pytest.mark.parametrize(("action", "exe", "args"), [
    ("inspect", "/opt/bend/bin/inspect", ["/work/verify-input.json"]),
    ("verdict", "/opt/bend/bin/bend", ["/work/CHECK.bend", "--verdict"]),
])
def test_exact_invocation_and_binary_results(client, snapshot, monkeypatch, action, exe, args):
    monkeypatch.setenv("BENDTT", "not-the-kernel")
    monkeypatch.setenv("GH_TOKEN", "operator-secret")
    monkeypatch.setenv("DOCKER_CONTEXT", "operator-context")
    # Check literal argv (including the CSV-encoded bind), working directory, stdin, and
    # absence of a console in the actual native probe, not just in Popen's kwargs.
    client.run = (
        "import csv, ctypes, os, sys\n"
        "assert os.path.samefile(os.path.dirname(sys.argv[sys.argv.index('--cidfile')+1]), os.getcwd())\n"
        f"assert 'source=' + {str(snapshot)!r} in next(csv.reader([sys.argv[sys.argv.index('--mount')+1]]))\n"
        "assert not sys.stdin.buffer.read() and 'GH_TOKEN' not in os.environ\n"
        "assert os.name != 'nt' or not ctypes.windll.kernel32.GetConsoleWindow()\n"
        "sys.stdout.buffer.write(b'\\xffOK\\r\\n'); sys.stderr.buffer.write(b'\\x00bad\\n'); sys.exit(7)"
    )
    result = cell.run_bend_cell(snapshot, IMAGE, action)
    assert (result.returncode, result.stdout, result.stderr, result.error) == (7, b"\xffOK\r\n", b"\x00bad\n", None)
    (inspect, _), (argv, kw) = client.calls
    assert inspect == [str(PYTHON), "image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", IMAGE]
    assert Path(argv[0]) == Path(PYTHON)
    name = argv[argv.index("--label") + 1]
    assert re.fullmatch(r"ontofactory\.bend\.owner=[0-9a-f]{32}", name)
    cidfile = Path(argv[argv.index("--cidfile") + 1])
    assert not cidfile.parent.exists() and not cidfile.is_relative_to(snapshot)
    mount = argv[argv.index("--mount") + 1]
    assert next(csv.reader([mount])) == [
        "type=bind", f"source={snapshot}", "target=/work", "readonly", "bind-recursive=disabled",
    ]
    opts = argv[1:argv.index("--entrypoint")]
    assert opts.pop(0) == "run"
    for flag in ("--rm", "--read-only", "--no-healthcheck"):
        opts.remove(flag)
    proxy = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")
    env = ["HOME=/tmp", "BENDTT=/opt/bend/bin/bendtt", "BEND_NO_TELEMETRY=1",
           *(key + "=" for p in proxy for key in (p, p.lower()))]
    assert sorted(zip(opts[::2], opts[1::2], strict=True)) == sorted([
        ("--platform", "linux/amd64"), ("--pull", "never"), ("--network", "none"),
        ("--user", "65534:65534"), ("--cap-drop", "ALL"), ("--security-opt", "no-new-privileges"),
        ("--workdir", "/tmp"), ("--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"),
        ("--pids-limit", "128"), ("--memory", "512m"), ("--memory-swap", "512m"), ("--cpus", "1"),
        ("--log-driver", "none"), ("--mount", mount), ("--label", name), ("--cidfile", str(cidfile)),
        *(("--env", v) for v in env),
    ])
    assert argv[argv.index("--entrypoint"):] == ["--entrypoint", exe, IMAGE, *args]
    assert kw["env"]["DOCKER_CONTEXT"] == "operator-context"
    assert kw.get("shell", False) is False
    assert kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


@pytest.mark.parametrize("image", ["ubuntu", "trusted:latest", "x@" + IMAGE, IMAGE.upper(),
                                   IMAGE + "\n", IMAGE[:-1], "--help"])
def test_invalid_image_starts_nothing(client, snapshot, image):
    result = cell.run_bend_cell(snapshot, image, "inspect")
    assert (result.error, result.returncode, client.calls) == ("protocol-error", None, [])


@pytest.mark.parametrize("action,options", [("inspect extra", {}), ("verdict", {"timeout_s": float("nan")}),
                                            ("verdict", {"timeout_s": float("inf")}), ("inspect", {"timeout_s": 0}),
                                            ("verdict", {"timeout_s": 10**400}),
                                            ("inspect", {"max_output": -1}), ("inspect", {"max_output": 1.5})])
def test_invalid_action_or_bound_starts_nothing(client, snapshot, action, options):
    assert cell.run_bend_cell(snapshot, IMAGE, action, **options).error == "protocol-error"
    assert not client.calls


def test_missing_snapshot_is_not_created(client, snapshot):
    missing = snapshot / "missing"
    assert cell.run_bend_cell(missing, IMAGE, "inspect").error == "protocol-error"
    assert not missing.exists() and not client.calls


@pytest.mark.parametrize("meta", [IMAGE + " linux/arm64", IMAGE + " windows/amd64", "sha256:" + CID + " linux/amd64"])
def test_wrong_installed_image_or_platform_never_runs(client, snapshot, meta):
    client.metadata = f"print({meta!r})"
    assert cell.run_bend_cell(snapshot, IMAGE, "inspect").error == "unavailable"
    assert [argv[1] for argv, _ in client.calls] == ["image"]


def test_slow_metadata_probe_consumes_deadline_without_creating_a_container(client, snapshot):
    client.metadata = "import time; time.sleep(20)"
    assert cell.run_bend_cell(snapshot, IMAGE, "inspect", timeout_s=0.1).error == "timeout"
    assert [argv[1] for argv, _ in client.calls] == ["image"]
    assert client.processes[0].poll() is not None


@pytest.mark.parametrize("stream", [1, 2])
def test_overflow_stops_a_live_writer_and_removes_only_its_container(client, snapshot, stream):
    client.run = f"import os,time; os.write({stream}, b'x'*8192); time.sleep(20)"
    result = cell.run_bend_cell(snapshot, IMAGE, "verdict", timeout_s=5, max_output=127)
    assert result.error == "protocol-error"
    assert (result.stdout, result.stderr) == ((b"x" * 127, b"") if stream == 1 else (b"", b"x" * 127))
    assert client.commands[1:] == [["rm", "--force", "--volumes", CID]]
    assert all(p.poll() is not None for p in client.processes)


def test_combined_budget_and_exact_boundary(client, snapshot):
    client.run = "import os; os.write(1,b'a'*65); os.write(2,b'b'*63)"
    ok = cell.run_bend_cell(snapshot, IMAGE, "inspect", max_output=128)
    assert (ok.error, ok.returncode, ok.stdout, ok.stderr) == (None, 0, b"a" * 65, b"b" * 63)
    over = cell.run_bend_cell(snapshot, IMAGE, "inspect", max_output=127)
    assert over.error == "protocol-error" and len(over.stdout) + len(over.stderr) == 127
    labels = [cmd[cmd.index("--label") + 1] for cmd in client.commands if cmd[0] == "run"]
    assert len(set(labels)) == 2


@pytest.mark.parametrize("cancel", [False, True])
def test_timeout_or_interrupt_reaps_only_owned_work(client, snapshot, cancel):
    client.interrupt = cancel
    client.run = "import os,time; os.write(2,b'started'); time.sleep(20)"
    then = time.monotonic()
    result = cell.run_bend_cell(snapshot, IMAGE, "inspect", timeout_s=1 if not cancel else 10)
    assert result.error == ("cancelled" if cancel else "timeout")
    if not cancel:
        assert result.stderr == b"started"
    assert time.monotonic() - then < 6
    assert client.commands[1:] == [["rm", "--force", "--volumes", CID]]
    assert all(p.poll() is not None for p in client.processes)
    for _, kw in client.calls:
        assert kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_cancel_before_cidfile_uses_private_owner_label_even_if_creation_is_still_pending(client, snapshot):
    client.claim = False
    client.interrupt = True
    client.listed = ["", CID]
    result = cell.run_bend_cell(snapshot, IMAGE, "inspect")
    run, lookup, retry, cleanup = client.commands
    label = run[run.index("--label") + 1]
    assert lookup == ["ps", "--all", "--quiet", "--no-trunc", "--filter", "label=" + label]
    assert retry == lookup
    assert cleanup == ["rm", "--force", "--volumes", CID]
    assert result.error == "cancelled"


@pytest.mark.parametrize("listed", ["42", CID + "\n" + "0" * 64])
def test_ambiguous_or_partial_id_is_never_used_for_removal(client, snapshot, listed):
    client.claim = False
    client.listed = [listed]
    client.interrupt = True
    assert cell.run_bend_cell(snapshot, IMAGE, "inspect").error == "cancelled"
    assert [cmd[0] for cmd in client.commands] == ["run", "ps"]


def test_interrupt_between_cli_exit_and_reading_id_still_cleans_up(client, snapshot, monkeypatch):
    owned_id = cell._owned_id

    def interrupt_once(path):
        monkeypatch.setattr(cell, "_owned_id", owned_id)
        raise KeyboardInterrupt

    monkeypatch.setattr(cell, "_owned_id", interrupt_once)
    # Do not let an unhandled KeyboardInterrupt abort the entire pytest session.
    try:
        result = cell.run_bend_cell(snapshot, IMAGE, "inspect")
    except KeyboardInterrupt:
        pytest.fail("lost cancellation and the owned container ID")
    assert result.error == "cancelled"
    assert client.commands[1:] == [["rm", "--force", "--volumes", CID]]


def test_cleanup_failure_is_reported_without_hiding_original_error(client, snapshot, caplog):
    client.interrupt = True
    client.remove = "raise SystemExit(1)"
    result = cell.run_bend_cell(snapshot, IMAGE, "inspect")
    assert result.error == "cancelled" and CID in caplog.text


@pytest.mark.parametrize("code,claim,error", [(1, False, "unavailable"), (125, False, "unavailable"),
                                              (127, True, "unavailable"), (0, False, "protocol-error")])
def test_client_failures_cannot_be_checker_success(client, snapshot, code, claim, error):
    client.claim = claim
    client.run = f"import os; os.write(2,b'diagnostic'); raise SystemExit({code})"
    r = cell.run_bend_cell(snapshot, IMAGE, "inspect")
    assert (r.returncode, r.error, r.stderr) == (code, error, b"diagnostic")


def test_missing_client(monkeypatch, snapshot):
    monkeypatch.setattr(cell, "_docker_cli", lambda *_: None)
    assert cell.run_bend_cell(snapshot, IMAGE, "inspect") == cell.CellResult(None, b"", b"", "unavailable")


def test_client_search_ignores_relative_and_snapshot_path_entries(snapshot, monkeypatch):
    name = "docker.exe" if os.name == "nt" else "docker"
    fake = snapshot / name
    fake.touch()
    fake.chmod(0o700)
    monkeypatch.chdir(snapshot)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(snapshot)]))
    assert cell.run_bend_cell(snapshot, IMAGE, "inspect").error == "unavailable"
