"""Transport tests, not evidence that an ERPNext suite passed."""
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.adapters.frappe import frappe_bench_cell as runner
from ontofactory.pdd.bend_cell import CellResult


@pytest.fixture
def inputs(tmp_path):
    tree = tmp_path / "staged app,readonly"
    (tree / "sample").mkdir(parents=True)
    (tree / "sample" / "__init__.py").touch()
    reporter = tmp_path / "reporter"
    reporter.mkdir()
    program = tmp_path / "program"
    program.write_bytes(b"opaque host-issued artifact")
    return dict(app_tree=tree, reporter=reporter, binary=program, app="sample", checkout_roots=(tree,),
                executable_path="/opt/sample/discount", pin_env="SAMPLE_BEND_SHA256",
                executable_sha256=hashlib.sha256(program.read_bytes()).hexdigest())


@pytest.mark.parametrize("override", [
    {"app": "../sample"}, {"app": "class"}, {"app": "frappe"}, {"app": "erpnext"},
    {"executable_path": "/opt/other/discount"}, {"executable_path": "/opt/sample/../sample/discount"},
    {"executable_path": "/opt/sample/discount,readonly=false"}, {"pin_env": "PYTHONPATH"},
    {"pin_env": "OTHER_BEND_SHA256"}, {"executable_sha256": "0" * 64}, {"executable_sha256": "a\n"},
    {"selection": ("samplex.tests", "Orders", "test_one")}, {"selection": ("sample..tests", "Orders", "test_one")},
    {"selection": ("sample", "Orders", "test_one")}, {"selection": ("sample.class", "Orders", "test_one")},
    {"selection": ("sample.tests", "Orders", "__init__")}, {"selection": ("sample.tests", "Orders", "test_x;echo")},
    {"selection": ("sample.tests", "other.Orders", "test_one")}, {"selection": ("sample.tests", "class", "test_one")},
    {"selection": ["sample.tests", "Orders", "test_one"]}, {"selection": ("sample.tests", "test_one")},
])
def test_invalid_inputs_never_stage_or_launch(inputs, override, monkeypatch):
    monkeypatch.setattr(runner.tempfile, "TemporaryDirectory", lambda **kw: pytest.fail("staged invalid inputs"))
    monkeypatch.setattr(runner.cell, "_capture", lambda *a: pytest.fail("launched with invalid inputs"))
    with pytest.raises(ValueError):
        runner.run_site(**(inputs | override))


@pytest.mark.parametrize("bad", ["checkout", "overlap", "credential", "missing", "link"])
def test_unsafe_mount_sources_never_reach_docker(inputs, bad, monkeypatch):
    if bad == "checkout":
        (inputs["app_tree"] / "sample" / ".git").write_text("gitdir: elsewhere")
    elif bad == "overlap":
        inputs["reporter"] = inputs["app_tree"] / "sample"
    elif bad == "credential":
        (inputs["reporter"] / ".ssh").mkdir()
    elif bad == "missing":
        inputs["binary"] = inputs["binary"].with_name("absent")
    else:
        # A hard link requires no elevated Windows symlink privilege.
        (inputs["app_tree"] / "linked").hardlink_to(inputs["binary"])
    monkeypatch.setattr(runner.cell, "_capture", lambda *a: pytest.fail("launched with unsafe mounts"))
    with pytest.raises(ValueError):
        runner.run_site(**inputs)


class Daemon:
    """Model the CLI boundary, including resources created before a lost create reply."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.labels = {}
        self.created = {}
        self.xml = b'<testsuite><testcase name="test_one"/></testsuite>\n'
        self.exit = 0
        self.fault = ""
        self.network = ""
        self.env = None
        monkeypatch.setattr(runner.cell, "_docker_cli", lambda *a: Path("/operator/docker.exe"))
        monkeypatch.setattr(runner.cell, "_capture", self.capture)

    def capture(self, argv, cwd, env, deadline, limit):
        assert Path(env["DOCKER_CONFIG"]).is_dir() and not (Path(env["DOCKER_CONFIG"]) / "config.json").exists()
        assert Path(cwd).is_dir() and deadline > 0 and 0 < limit <= 16 * 1024**2
        self.env = env
        a = argv[1:]
        self.calls.append(a)
        out, err, rc, error = b"", b"", 0, None
        if a[:2] == ["image", "inspect"]:
            out = b"linux/amd64\n" if self.fault != "platform" else b"linux/arm64\n"
        elif a[:2] == ["network", "create"] or a[0] == "create":
            label = a[a.index("--label") + 1]
            cid = f"{len(self.created) + 1:064x}"
            self.created[cid] = a
            self.labels[label] = cid
            if a[0] == "network":
                self.network = a[-1]
            out = cid.encode() + b"\n"
            if self.fault == "lost-create" and len(self.created) == 3:
                error = "timeout"
        elif a[:2] == ["network", "inspect"] or a[0] == "inspect":
            cid = a[-1]
            args = self.created[cid]
            key, owner = args[args.index("--label") + 1].split("=")
            if a[0] == "network":
                data = dict(Id=cid, Internal=self.fault != "network", EnableIPv6=False, Driver="bridge",
                            Options={"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}, Labels={key: owner})
            else:
                mounts = []
                for i, flag in enumerate(args):
                    if flag == "--mount":
                        fields = next(csv.reader([args[i + 1]]))
                        dest, = [v[7:] for v in fields if v.startswith("target=")]
                        mounts.append(dict(Type="bind", Destination=dest, RW="readonly" not in fields))
                if self.fault == "foreign-volume":
                    mounts.append(dict(Type="volume", Destination="/surprise", RW=True))
                user, = [v[7:] for v in args if v.startswith("--user=")]
                data = dict(Id=cid, Mounts=mounts, Config=dict(Labels={key: owner}, User=user),
                            NetworkSettings=dict(Networks={self.network: {}}),
                            HostConfig=dict(Privileged=False, ReadonlyRootfs=True, PortBindings={}, PublishAllPorts=False))
            out = json.dumps([data]).encode()
        elif a[0] == "start":
            out = a[-1].encode() + b"\n"
        elif a[0] == "exec":
            if "redis-cli" in a:
                out = b"PONG\n"
            elif "new-site" in a and self.fault == "install":
                rc, err = 1, b"secret diagnostic must not leave the cell"
            elif "run-tests" in a:
                if self.fault == "interrupt":
                    raise KeyboardInterrupt
                rc, out = self.exit, b"<not-the-report/>"
            elif "-c" in a and any(v.endswith(".xml") for v in a):
                out = self.xml
        elif a[0] == "ps" or a[:2] == ["network", "ls"]:
            label = a[a.index("--filter") + 1].removeprefix("label=")
            out = self.labels.get(label, "").encode()
            if self.fault == "ambiguous" and a[0] == "ps":
                out += b"\n" + b"f" * 64
        elif a[0] == "rm" or a[:2] == ["network", "rm"]:
            cid = a[-1]
            assert cid in self.created and cid in self.labels.values()
            self.labels = {k: v for k, v in self.labels.items() if v != cid}
        else:
            pytest.fail(f"unexpected Docker operation: {a[:2]}")
        return CellResult(rc, out, err, error)


@pytest.fixture
def daemon(monkeypatch):
    return Daemon(monkeypatch)


@pytest.mark.parametrize("selected", [False, True])
def test_bench_and_capture_protocol(inputs, daemon, selected, monkeypatch):
    for key in ("DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_CONFIG", "GH_TOKEN", "HTTP_PROXY"):
        monkeypatch.setenv(key, "must-not-use")
    if selected:
        inputs["selection"] = ("sample.tests.test_orders", "Orders", "test_one")
        daemon.xml = b'<testsuite><testcase name="test_one"><failure type="AssertionError"/></testcase></testsuite>'
        daemon.exit = 1
    else:
        daemon.xml = (Path(__file__).parent / "fixtures/frappe_bench_categories.xml").read_bytes()
    assert runner.run_site(**inputs) == (daemon.exit, daemon.xml)
    assert not daemon.labels and len(daemon.created) == 4
    removals = [a[-1] for a in daemon.calls if a[0] == "rm" or a[:2] == ["network", "rm"]]
    assert removals == list(reversed(daemon.created))
    assert "must-not-use" not in daemon.env.values() and not Path(daemon.env["DOCKER_CONFIG"]).exists()
    assert daemon.env["DOCKER_HOST"] == ("npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
    net, db, cache, app = daemon.created.values()
    assert "--internal" in net and "com.docker.network.bridge.gateway_mode_ipv4=isolated" in net
    for cmd in (db, cache, app):
        assert {"--pull=never", "--platform=linux/amd64", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--read-only", "--no-healthcheck", "--log-driver=none"} <= set(cmd)
        for prefix in ("--user=", "--pids-limit=", "--cpus=", "--memory=", "--memory-swap="):
            assert any(a.startswith(prefix) and not a.endswith("=0") for a in cmd)
        assert not any(a in ("-p", "-P", "--publish", "--publish-all", "--privileged") for a in cmd)
        assert len([a for a in cmd if re.fullmatch(r"[\w/]+@sha256:[0-9a-f]{64}", a)]) == 1
    assert "--mount" not in db + cache
    assert "SAMPLE_BEND_SHA256=" + inputs["executable_sha256"] in app
    mounts = [next(csv.reader([app[i + 1]])) for i, v in enumerate(app) if v == "--mount"]
    assert {m[1] for m in mounts} == {"source=" + str(inputs[k]) for k in ("app_tree", "reporter", "binary")}
    assert all("readonly" in m and "bind-recursive=disabled" in m for m in mounts)
    assert "target=/opt/sample/discount" in [m[2] for m in mounts]
    bench = [a[a.index("bench") + 1:] for a in daemon.calls if a[0] == "exec" and "bench" in a]
    assert len(bench) == 4
    assert "new-site" in bench[0] and bench[0][-4:] == ["--install-app", "erpnext", "--install-app", "sample"]
    assert "migrate" in bench[1] and bench[2][-3:] == ["set-config", "allow_tests", "true"]
    args = bench[3]
    assert args[args.index("run-tests") + 1:args.index("--junit-xml-output")] == (
        ["--module", "sample.tests.test_orders", "--case", "Orders", "--test", "test_one"]
        if selected else ["--app", "sample"])
    assert args[-1].startswith("/tmp/") and args[-1].endswith(".xml")


@pytest.mark.parametrize("fault", ["platform", "network", "foreign-volume", "install", "lost-create", "interrupt"])
def test_failure_releases_only_registered_resources(inputs, daemon, fault):
    daemon.fault = fault
    with pytest.raises(KeyboardInterrupt if fault == "interrupt" else RuntimeError) as error:
        runner.run_site(**inputs)
    assert "secret diagnostic" not in str(error.value)
    assert not daemon.labels
    if fault == "platform":
        assert not daemon.created
    if fault == "foreign-volume":
        assert not any(a[0] == "start" for a in daemon.calls)


def test_ambiguous_cleanup_is_not_success_and_never_uses_names_or_first_match(inputs, daemon):
    daemon.fault = "ambiguous"
    with pytest.raises(RuntimeError, match="cleanup"):
        runner.run_site(**inputs)
    assert not any(a[0] == "rm" for a in daemon.calls)


def test_cleanup_retries_late_registration_after_a_lost_create_reply(inputs, daemon, monkeypatch):
    daemon.fault = "lost-create"
    probes = []

    def capture(argv, *args):
        if argv[1] == "ps" and argv[-1].endswith(".redis"):
            probes.append(argv)
            if len(probes) == 1:
                return CellResult(0, b"", b"", None)
        return daemon.capture(argv, *args)

    monkeypatch.setattr(runner.cell, "_capture", capture)
    with pytest.raises(RuntimeError, match="timeout"):
        runner.run_site(**inputs)
    assert len(probes) == 2 and not daemon.labels


@pytest.mark.parametrize("removed", [False, True])
def test_cancel_during_removal_reconciles_then_propagates(inputs, daemon, monkeypatch, removed):
    interrupted = False

    def capture(argv, *args):
        nonlocal interrupted
        if argv[1] == "rm" and not interrupted:
            interrupted = True
            if removed:
                daemon.capture(argv, *args)
            return CellResult(None, b"", b"", "cancelled")
        return daemon.capture(argv, *args)

    monkeypatch.setattr(runner.cell, "_capture", capture)
    with pytest.raises(KeyboardInterrupt):
        runner.run_site(**inputs)
    assert interrupted and not daemon.labels


@pytest.mark.parametrize("xml", [b"", b"  ", b"<incomplete", b"<not-junit/>", b"<testsuite/>",
                                  b'<testsuites><testsuite tests="0"/></testsuites>',
                                  b'<!DOCTYPE testsuite [<!ENTITY x "x">]><testsuite>&x;</testsuite>'])
def test_invalid_junit_is_infrastructure_failure(inputs, daemon, xml):
    daemon.xml = xml
    with pytest.raises(RuntimeError, match="JUnit"):
        runner.run_site(**inputs)
    assert not daemon.labels


def test_oversized_xml_and_reserved_test_exit_are_not_evidence(inputs, daemon, monkeypatch):
    monkeypatch.setattr(runner, "_MAX_XML", 16)
    with pytest.raises(RuntimeError):
        runner.run_site(**inputs)
    daemon.exit = 125
    with pytest.raises(RuntimeError, match="125"):
        runner.run_site(**inputs)
    assert not daemon.labels


@pytest.mark.skipif(os.name != "posix", reason="the report reader runs in the pinned Linux image")
def test_image_reader_uses_one_bounded_regular_file_without_following_links(tmp_path):
    report = tmp_path / "report"
    report.write_bytes(b"<testsuite/>")
    link, fifo = tmp_path / "alias", tmp_path / "fifo"
    link.symlink_to(report)
    os.mkfifo(fifo)

    def read(path, size):
        return subprocess.run([sys.executable, "-I", "-S", "-c", runner._READ_JUNIT, str(path), str(size)],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=5)

    ok = read(report, 12)
    assert (ok.returncode, ok.stdout) == (0, report.read_bytes())
    for path, cap in ((report, 11), (fifo, 12), (link, 12)):
        refused = read(path, cap)
        assert refused.returncode and not refused.stdout
    (tmp_path / "hardlink").hardlink_to(report)
    assert read(report, 12).returncode


def test_original_checkout_docker_path_is_not_considered(tmp_path,inputs,monkeypatch):
    root = tmp_path / 'candidate'; clients = root / 'bin'; clients.mkdir(parents=True)
    exe = clients / ('docker.exe' if os.name == 'nt' else 'docker')
    exe.touch(); exe.chmod(0o755)  # Deliberately empty: selection only, nothing here may execute.
    monkeypatch.setattr(os, 'get_exec_path', lambda: [str(clients)])
    with pytest.raises(RuntimeError, match='trusted Docker client'):
        runner.run_site(**(inputs | {'checkout_roots': (root,)}))
