"""Local, disposable Bench transport. The caller, not the cell, judges the JUnit evidence."""
from __future__ import annotations

import hashlib
import json
import keyword
import os
import re
import secrets
import stat
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from ...pdd import bend_cell as cell
from ...pdd.bend_app_tests import _mount
from ...pdd.bend_build import _MAX_BINARY
from .frappe_observations import MAX_XML_BYTES as _MAX_XML, junit_documents


ERP_IMAGE = "frappe/erpnext@sha256:e7f76768e57aa7a3b270f1a3689bacc384b1de64c665776cacc4c98308926ce1"
MARIADB_IMAGE = "mariadb@sha256:18a884978dccdcf201eafc7a38d0ca86fec6d37000abf68da951337e1abb4529"
REDIS_IMAGE = "redis@sha256:b2a56a05598dcfe4703818149ede7248ad2f6d1b1112b6ddd462f065b4189dab"
_BENCH = "/home/frappe/frappe-bench"
_PYTHON = _BENCH + "/env/bin/python"
_SITE = "test.localhost"
_ISOLATION = "com.docker.network.bridge.gateway_mode_ipv4"
_OWNER = "ontofactory.frappe.owner"
_MOUNT_DENY = {".git", ".ssh", ".aws", ".azure", ".docker", ".kube", ".gnupg",
               ".env", ".netrc", ".git-credentials", "id_rsa", "id_ed25519"}

# These fixed programs run only inside the pinned ERPNext image. Isolated Python with
# no site initialization keeps candidate modules off the bootstrap and report-reader paths.
_CONFIGURE = """
import hashlib, json, os, sys
from importlib.machinery import PathFinder
from pathlib import Path

app, program, pin_env, mode = sys.argv[1:]
app_root = Path('apps') / app
mounts = [app_root, Path('/test-support')]
if mode == 'native':
    mounts.append(Path(program))
    if not os.access(program, os.X_OK) or hashlib.sha256(Path(program).read_bytes()).hexdigest() != os.environ[pin_env]:
        sys.exit('program binding mismatch')
elif mode != 'python-baseline' or os.path.lexists(program) or pin_env in os.environ:
    sys.exit('unexpected baseline executable or pin')
for target in mounts:
    if not os.statvfs(target).f_flag & os.ST_RDONLY:
        sys.exit('writable input')
for name, root in ((app, app_root), ('xmlrunner', Path('/test-support'))):
    spec = PathFinder.find_spec(name, [str(root.resolve())])
    if not spec or not spec.origin or not Path(spec.origin).resolve().is_relative_to(root.resolve()):
        sys.exit('missing staged package')
if any(row.split()[1] == '00000000' for row in Path('/proc/net/route').read_text().splitlines()[1:]):
    sys.exit('unexpected default route')
sites = Path('sites')
(sites / 'apps.txt').write_text('\\n'.join(('frappe', 'erpnext', app, '')), encoding='utf-8')
config = dict(db_host='db', db_port=3306, redis_cache='redis://redis:6379/0',
              redis_queue='redis://redis:6379/1', redis_socketio='redis://redis:6379/2')
(sites / 'common_site_config.json').write_text(json.dumps(config), encoding='utf-8')
"""

_READ_FILE = """
import os, stat, sys
path, limit = sys.argv[1], int(sys.argv[2])
with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
    s = os.fstat(f.fileno())
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or not 0 < s.st_size <= limit:
        sys.exit('not a bounded regular report')
    data = f.read(s.st_size + 1)
    if len(data) != s.st_size:
        sys.exit('incomplete report')
sys.stdout.buffer.write(data)
"""


def _identifier(value: object) -> bool:
    return (isinstance(value, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,127}", value) is not None
            and not keyword.iskeyword(value))


def _protocol(app, executable_path, pin_env, digest, selection):
    if not _identifier(app) or app.casefold() in {"frappe", "erpnext", "bench", "xmlrunner"}:
        raise ValueError("invalid or reserved Frappe app name")
    if executable_path != f"/opt/{app}/discount" or pin_env != app.upper() + "_BEND_SHA256":
        raise ValueError("unexpected Frappe executable path or pin variable")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("expected a SHA256 executable pin")
    if selection is None:
        return ["--app", app]
    if not isinstance(selection, tuple) or len(selection) != 3:
        raise ValueError("expected a module, class and test method")
    module, class_name, method = selection
    if (not isinstance(module, str) or len(module) > 512 or not module.startswith(app + ".")
            or not all(_identifier(part) for part in module.split("."))
            or not _identifier(class_name) or not _identifier(method) or not method.startswith("test_")):
        raise ValueError("expected a class and test method in a module beneath the Frappe app")
    return ["--module", module, "--case", class_name, "--test", method]


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _inputs(tree, binary, reporter, pin):
    paths = (tree, binary, reporter)
    try:
        for path in paths:
            if (not isinstance(path, Path) or not path.is_absolute() or path.parent == path
                    or str(path).startswith(("\\\\", "//")) or any(c in str(path) for c in "\r\n\0")
                    or any(p == ".." or ":" in p or p.casefold() in _MOUNT_DENY for p in path.parts[1:])
                    or any(_linked(p.lstat()) for p in (*reversed(path.parents), path))):
                raise ValueError("expected local, non-linked staged inputs")
        tree, binary, reporter = (p.resolve(strict=True) for p in paths)
        if (not tree.is_dir() or not reporter.is_dir() or tree.is_relative_to(reporter)
                or reporter.is_relative_to(tree) or binary.is_relative_to(tree) or binary.is_relative_to(reporter)):
            raise ValueError("expected separate staged application, executable and reporter")
        meta = binary.stat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not 0 < meta.st_size <= _MAX_BINARY:
            raise ValueError("expected a regular, bounded executable")
        with binary.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != pin:
                raise ValueError("Frappe executable SHA256 mismatch")
        # A caller accidentally handing us a checkout, linked directory or special file
        # must not turn a reviewed, read-only snapshot into an extra host mount.
        pending = [tree, reporter]
        while pending:
            for p in pending.pop().iterdir():
                info = p.lstat()
                if _linked(info) or p.name.casefold() in _MOUNT_DENY:
                    raise ValueError("unsafe entry in staged Frappe input")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(p)
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("expected only regular staged Frappe files")
    except OSError as exc:
        raise ValueError("unavailable Frappe mount source") from exc
    return tree, binary, reporter


class _Docker:
    def __init__(self, docker, private, env, stack):
        self.exe, self.private, self.env, self.stack = str(docker), private, env, stack
        self.deadline = time.monotonic() + 3600
        self.owner = uuid.uuid4().hex
        self.network = "ontofactory-frappe-" + self.owner

    def call(self, step, *args, codes=(0,), seconds=45, until=None, limit=65536):
        now = time.monotonic()
        deadline = min(now + seconds, self.deadline if until is None else until)
        if deadline <= now:
            raise RuntimeError(f"Frappe {step}: timeout")
        r = cell._capture([self.exe, *args], self.private, self.env, deadline, limit)
        if r.error == "cancelled":
            raise KeyboardInterrupt(f"Frappe {step}: cancelled")
        if r.error or r.returncode not in codes:
            # Bench output can contain private code, test data or disposable passwords.
            raise RuntimeError(f"Frappe {step}: {r.error or f'exit {r.returncode}'}")
        return r

    def create(self, role, *args):
        network = role == "network"
        label = f"{_OWNER}={self.owner}.{role}"
        cid = None

        def cleanup(*, retry=False):
            end = time.monotonic() + 15
            lookup = ["network", "ls"] if network else ["ps", "--all"]
            step = f"cleanup {role} ({label})"
            while True:
                found = self.call(step, *lookup, "--no-trunc", "--quiet", "--filter", "label=" + label,
                                  until=end, limit=1024)
                ids = found.stdout.splitlines()
                if found.stderr or (ids and (len(ids) != 1 or not cell._CID.fullmatch(ids[0]))):
                    raise RuntimeError(f"Frappe {step}: ambiguous owner lookup")
                if ids:
                    target = ids[0].decode("ascii")
                    if cid is not None and target != cid:
                        raise RuntimeError(f"Frappe {step}: owner ID changed")
                    rm = ["network", "rm"] if network else ["rm", "--force", "--volumes"]
                    self.call(step, *rm, target, until=end)
                    return
                if cid is not None:
                    if retry:
                        return  # The interrupted removal can have completed at the daemon.
                    raise RuntimeError(f"Frappe {step}: cannot confirm ownership")
                if time.monotonic() >= end - 12:
                    return  # Failed create with no registered resource.
                time.sleep(0.1)

        # The daemon can create a resource even if its CLI reply is lost on timeout/cancel.
        def release():
            try:
                cleanup()
            except KeyboardInterrupt:
                cleanup(retry=True)
                raise

        self.stack.callback(release)
        create = ["network", "create"] if network else ["create"]
        r = self.call(f"create {role} ({label})", *create, "--label", label, *args)
        raw = r.stdout.rstrip(b"\r\n")
        if not cell._CID.fullmatch(raw):
            raise RuntimeError("Frappe create returned an invalid ID")
        cid = raw.decode("ascii")
        return cid

    def inspect(self, cid, role):
        network = role == "network"
        operation = ["network", "inspect"] if network else ["inspect", "--type", "container"]
        try:
            data, = json.loads(self.call("inspect " + role, *operation, cid).stdout)
            labels = data["Labels"] if network else data["Config"]["Labels"]
            if data["Id"] == cid and labels.get(_OWNER) == self.owner + "." + role:
                return data
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        raise RuntimeError("Frappe resource inspection did not confirm ownership: " + role)

    def service(self, role, image, user, memory, tmpfs, binds, options, command):
        env = [v for k in cell._PROXIES for name in (k, k.lower()) for v in ("--env", name + "=")]
        cid = self.create(role, "--platform=linux/amd64", "--pull=never", "--network", self.network,
                          "--network-alias", role, "--dns=127.0.0.1", "--restart=no", "--no-healthcheck",
                          "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                          "--log-driver=none", "--pids-limit=384", "--cpus=2", "--user=" + user,
                          "--memory=" + memory, "--memory-swap=" + memory, *env,
                          *(v for mount in tmpfs for v in ("--tmpfs", mount)),
                          *(v for path, dest in binds for v in ("--mount", _mount(path, dest))),
                          *options, image, *command)
        data = self.inspect(cid, role)
        host = data["HostConfig"]
        expected = {dest for _, dest in binds}
        mounts = data["Mounts"]
        if (host["Privileged"] or not host["ReadonlyRootfs"] or host["PortBindings"] or host["PublishAllPorts"]
                or data["Config"]["User"] != user or set(data["NetworkSettings"]["Networks"]) != {self.network}
                or {m["Destination"] for m in mounts if m["Type"] == "bind" and not m["RW"]} != expected
                or any(m["Type"] != "tmpfs" and not (m["Type"] == "bind" and not m["RW"]) for m in mounts)):
            raise RuntimeError(f"unexpected Frappe {role} mounts, privileges or connectivity")
        self.call("start " + role, "start", cid)
        return cid


def _junit(xml):
    # Check every envelope, but preserve Bench's original evidence for caller policy.
    try:
        junit_documents(xml, limit=_MAX_XML)
    except ValueError as exc:
        raise RuntimeError("invalid Frappe JUnit") from exc
    return xml


def _start(d, tree, binary, reporter, app, executable_path, pin_env, digest, *, restore=None,
           python_baseline=False):
    for image in (ERP_IMAGE, MARIADB_IMAGE, REDIS_IMAGE):
        r = d.call("image inspection", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
        if r.stderr or r.stdout.splitlines() != [b"linux/amd64"]:
            raise RuntimeError("missing or unsupported pinned Frappe service image")
    nid = d.create("network", "--driver", "bridge", "--internal", "--ipv6=false", "--opt",
                   _ISOLATION + "=isolated", d.network)
    net = d.inspect(nid, "network")
    if not (net["Internal"] and not net["EnableIPv6"] and net["Driver"] == "bridge"
            and net["Options"].get(_ISOLATION) == "isolated"):
        raise RuntimeError("Frappe cell requires an isolated internal IPv4 bridge")

    db_password = secrets.token_hex(24)
    db = d.service("db", MARIADB_IMAGE, "999:999", "2g", [
        "/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777",
        "/run/mysqld:rw,noexec,nosuid,nodev,size=16m,mode=0750,uid=999,gid=999",
        "/var/lib/mysql:rw,noexec,nosuid,nodev,size=1536m,mode=0750,uid=999,gid=999",
    ], [], ["--env", "MARIADB_ROOT_PASSWORD=" + db_password], [
        "--character-set-server=utf8mb4", "--collation-server=utf8mb4_unicode_ci",
        "--skip-character-set-client-handshake", "--innodb-snapshot-isolation=OFF",
    ])
    redis = d.service("redis", REDIS_IMAGE, "999:1000", "384m",
                      ["/data:rw,noexec,nosuid,nodev,size=96m,uid=999,gid=1000"], [], [],
                      ["redis-server", "--save", "", "--appendonly", "no"])
    app_root = _BENCH + "/apps/" + app
    mounts = [(tree, app_root), (reporter, "/test-support")]
    # Only the explicit first-upgrade drill can request the unmodified pre-Bend
    # package. Missing or rejected native bytes never select a Python fallback.
    pin = []
    if not python_baseline:
        mounts.append((binary, executable_path))
        pin = ["--env", pin_env + "=" + digest]
    if restore is not None:
        mounts.append((restore, "/checkpoint"))
    bench = d.service("app", ERP_IMAGE, "1000:1000", "4g", [
        "/tmp:rw,noexec,nosuid,nodev,size=512m,mode=1777",
        _BENCH + "/sites:rw,nosuid,nodev,size=1g,uid=1000,gid=1000",
        _BENCH + "/logs:rw,noexec,nosuid,nodev,size=192m,uid=1000,gid=1000",
    ], mounts, [
        "--workdir", _BENCH, "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--env", "PYTHONPATH=/test-support:" + app_root, *pin,
        "--entrypoint=/bin/sleep",
    ], ["3600"])
    ready = min(d.deadline, time.monotonic() + 120)
    while True:
        db_ok = d.call("MariaDB readiness", "exec", db, "healthcheck.sh", "--connect", "--innodb_initialized",
                       until=ready, seconds=12, codes=(0, 1))
        pong = d.call("Redis readiness", "exec", redis, "redis-cli", "ping", until=ready, seconds=12, codes=(0, 1))
        if db_ok.returncode == pong.returncode == 0 and pong.stdout.splitlines() == [b"PONG"]:
            break
        time.sleep(1)

    def bench_cli(step, *args, seconds=600, codes=(0,)):
        return d.call(step, "exec", bench, "bench", *args, seconds=seconds, codes=codes, limit=8 * 1024**2)

    d.call("site configuration", "exec", bench, _PYTHON, "-I", "-S", "-c", _CONFIGURE,
           app, executable_path, pin_env, "python-baseline" if python_baseline else "native")
    auth = ("--admin-password", secrets.token_hex(24), "--db-root-username=root", "--db-root-password", db_password)
    install = ("--install-app", "erpnext", "--install-app", app) if restore is None else ()
    bench_cli("site installation", "new-site", _SITE, "--mariadb-user-host-login-scope=%",
              *auth, *install, seconds=1000)
    site = ("--site", _SITE)
    if restore is not None:
        bench_cli("restore", *site, "restore", "/checkpoint/database.sql.gz", *auth,
                  "--with-public-files", "/checkpoint/public.tar", "--with-private-files", "/checkpoint/private.tar")
    bench_cli("migration", *site, "migrate")
    return bench, bench_cli


def _run(d, tree, binary, reporter, app, executable_path, pin_env, digest, goals):
    bench, bench_cli = _start(d, tree, binary, reporter, app, executable_path, pin_env, digest)
    site = ("--site", _SITE)
    bench_cli("enable tests", *site, "set-config", "allow_tests", "true")
    report = "/tmp/junit-" + uuid.uuid4().hex + ".xml"
    run = bench_cli("run-tests", *site, "run-tests", *goals, "--junit-xml-output", report,
                    seconds=1200, codes=(0, 1))
    result = d.call("JUnit readback", "exec", bench, _PYTHON, "-I", "-S", "-c", _READ_FILE,
                    report, str(_MAX_XML), limit=_MAX_XML)
    if result.stderr:
        raise RuntimeError("unexpected Frappe JUnit readback diagnostics")
    return run.returncode, _junit(result.stdout)


def service_images():
    return {"erpnext": ERP_IMAGE, "mariadb": MARIADB_IMAGE, "redis": REDIS_IMAGE}


def run_site(app_tree: Path, binary: Path, *, app: str, executable_sha256: str, reporter: Path,
             executable_path: str, pin_env: str, checkout_roots: tuple[Path, ...],
             selection: tuple[str, str, str] | None = None) -> tuple[int, bytes]:
    """Run one suite or method against a fresh site and the supplied artifact, including on base.

    The caller must exclusively control the staged, credential-free sources throughout the
    call (app_tree contains the app package; reporter contains xmlrunner). Neither Git nor
    candidate code runs on the host. A trusted local Linux Docker engine with all three
    image digests preloaded is required. JUnit bytes contain one document per nonempty
    test category. Exit 1 with JUnit is evidence, not acceptance.
    Setup, transport, report or teardown failures raise rather than returning test evidence.
    """
    goals = _protocol(app, executable_path, pin_env, executable_sha256, selection)
    tree, binary, reporter = _inputs(app_tree, binary, reporter, executable_sha256)
    with _client(tree, binary, reporter, checkout_roots) as d:
        return _run(d, tree, binary, reporter, app, executable_path, pin_env, executable_sha256, goals)


@contextmanager
def _client(tree, binary, reporter, checkout_roots):
    tmp = Path(tempfile.gettempdir()).resolve(strict=True)
    if not cell._outside_inputs(tmp, tree) or tmp.is_relative_to(reporter) or str(tmp).startswith(("\\\\", "//")):
        raise ValueError("Docker client staging overlaps Frappe mounts")
    if not checkout_roots or any(not isinstance(p, Path) or not p.is_absolute() for p in checkout_roots):
        raise ValueError("original checkout roots required for Frappe client isolation")
    excluded = tuple(p.resolve(strict=True) for p in checkout_roots)
    dirs = (Path(s).resolve() for s in os.get_exec_path() if Path(s).is_absolute())
    folders = [p for p in dirs if cell._outside_inputs(p, tree)
               and not p.is_relative_to(reporter) and not p.is_relative_to(binary.parent)
               and not any(p.is_relative_to(r) for r in excluded)]
    docker = cell._docker_cli(tree, folders)
    if (not docker or any(docker.is_relative_to(r) for r in excluded) or docker.is_relative_to(reporter) or docker.is_relative_to(binary.parent)
            or (os.name == "nt" and docker.suffix.lower() != ".exe")):
        raise RuntimeError("trusted Docker client required for Frappe tests")
    with tempfile.TemporaryDirectory(prefix="ontofactory-frappe-", dir=tmp) as private, ExitStack() as stack:
        env = cell.host_env()
        env.update(PATH=os.pathsep.join(map(str, folders)), DOCKER_CONFIG=private,
                   DOCKER_HOST="npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
        yield _Docker(docker, Path(private), env, stack)
