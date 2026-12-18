"""Cold recovery rehearsal on synthetic Sales Order sites. Not a deployment backend."""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from ...lifecycle.bend_deploy import _sync_dir
from ...pdd.bend_app_snapshot import GitInputs
from ...pdd.bend_app_tests import _program
from . import frappe_bench_cell as bench
from .frappe_gate import _hash, _stage, copy_reporter, runtime_digest, runtime_files

_FILES = ("database.sql.gz", "public.tar", "private.tar")
_LIMIT = 32 * 1024**2

_MOUNTED_PACKAGE = """
import hashlib, json, sys
from pathlib import Path
root = Path("apps", sys.argv[1])
files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in root.rglob("*") if p.is_file()}
print(hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
"""

# Runs only in the disposable ERPNext container. One committed draft, not a
# transactional test fixture. A positive submission is always rolled back.
_PROBE = """
import hashlib, json, os, sys
from pathlib import Path
import frappe
from frappe.utils import add_days, today

site, action, tag, pin = sys.argv[1:]
frappe.init(site)
frappe.connect()
frappe.set_user("Administrator")
files = [Path(site, side, "files", "checkpoint.txt") for side in ("public", "private")]
if action == "seed":
    from frappe.desk.page.setup_wizard.setup_wizard import setup_complete
    year = today()[:4]
    setup_complete(dict(language="English", country="United States", timezone="America/Chicago",
                        currency="USD", company_name="Recovery Test", company_abbr="RCT",
                        chart_of_accounts="Standard", fy_start_date=year+"-01-01", fy_end_date=year+"-12-31"))
    def insert(kind, **values):
        return frappe.get_doc(dict(doctype=kind, **values)).insert()
    customer = insert("Customer", customer_name=tag, customer_type="Company",
                      customer_group=frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
                      territory=frappe.db.get_value("Territory", {"is_group": 0}, "name"))
    item = insert("Item", item_code=tag, item_name=tag, item_group="All Item Groups",
                  stock_uom="Nos", is_stock_item=0, is_sales_item=1)
    prices = insert("Price List", price_list_name=tag, selling=1, currency="USD")
    insert("Item Price", item_code=item.name, price_list=prices.name, price_list_rate=100, selling=1)
    date = add_days(today(), 7)
    insert("Sales Order", company="Recovery Test", customer=customer.name, po_no=tag,
           transaction_date=today(), delivery_date=date, selling_price_list=prices.name,
           currency="USD", ignore_pricing_rule=1, items=[dict(item_code=tag, qty=2, rate=95, delivery_date=date)])
    for i, path in enumerate(files):
        path.write_text(tag + str(i))
    frappe.db.commit()

name, = frappe.get_all("Sales Order", filters={"po_no": tag}, pluck="name")
doc = frappe.get_doc("Sales Order", name)
if action == "interrupt":
    frappe.db.set_value("Sales Order", name, "terms", tag)
    frappe.db.commit()
    for path in files:
        path.write_bytes(b"interrupted")
    os._exit(73)
if action == "interrupted-state" and (doc.terms != tag or any(p.read_bytes() != b"interrupted" for p in files)):
    sys.exit(4)
if action in ("smoke", "wrong-pin"):
    if action == "wrong-pin":
        os.environ[pin] = "0" * 64
    try:
        doc.submit()
    except RuntimeError as exc:
        if action != "wrong-pin" or not str(exc).endswith("does not match the host pin"):
            raise
    else:
        if action != "smoke" or frappe.db.get_value("Sales Order", name, "docstatus") != 1:
            sys.exit(2)
    frappe.db.rollback()
    doc.reload()
if doc.docstatus != 0 or len(doc.items) != 1 or doc.items[0].rate != 95:
    sys.exit(3)
def digest(data):
    return hashlib.sha256(data).hexdigest()
order = frappe.db.sql("select * from `tabSales Order` where name=%s", name, as_dict=True)
items = frappe.db.sql("select * from `tabSales Order Item` where parent=%s order by idx", name, as_dict=True)
state = [digest(json.dumps([order, items], sort_keys=True, default=str).encode())]
state.extend(digest(p.read_bytes()) for p in files)
frappe.destroy()
print("checkpoint:" + ":".join(state))
"""


def _probe(d, cid, tag, pin, action):
    code = 73 if action == "interrupt" else 0
    result = d.call("Sales Order " + action, "exec", "--workdir", bench._BENCH + "/sites", cid,
                    bench._PYTHON, "-c", _PROBE, bench._SITE, action, tag, pin, codes=(code,), seconds=300)
    if action == "interrupt":
        return
    matches = re.findall(rb"^checkpoint:([0-9a-f]{64}(?::[0-9a-f]{64}){2})\r?$", result.stdout, re.M)
    if len(matches) != 1:
        raise RuntimeError("missing or ambiguous Sales Order observation")
    return matches[0].decode().split(":")


def _idle(d, cid):
    # No web server, scheduler or worker is started. Refuse even a leftover child.
    result = d.call("write exclusion", "top", cid, "-eo", "pid,comm")
    if result.stderr or not re.fullmatch(rb"PID\s+COMMAND\s+\d+\s+sleep\s*", result.stdout):
        raise RuntimeError("cannot checkpoint a site with possible writers")


def _backup(d, cid, cli, folder):
    _idle(d, cid)
    cli("checkpoint", "--site", bench._SITE, "backup", "--with-files", "--ignore-backup-conf",
        "--backup-path-db", "/tmp/database.sql.gz", "--backup-path-files", "/tmp/public.tar",
        "--backup-path-private-files", "/tmp/private.tar", "--backup-path-conf", "/tmp/config.json")
    _idle(d, cid)
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    hashes = {}
    for name in _FILES:
        # Opaque bytes only. Never copy site configuration or unpack cell files on the host.
        r = d.call("checkpoint readback", "exec", cid, bench._PYTHON, "-I", "-S", "-c",
                   bench._READ_FILE, "/tmp/" + name, str(_LIMIT), limit=_LIMIT)
        if not r.stdout or r.stderr:
            raise RuntimeError("incomplete site backup")
        with (folder / name).open("xb") as f:
            f.write(r.stdout)
            f.flush()
            os.fsync(f.fileno())
        (folder / name).chmod(0o644)
        hashes[name] = _hash(r.stdout)
    _sync_dir(folder)
    return hashes


def _verify_backup(folder, hashes):
    if bench._linked(folder.lstat()) or set(p.name for p in folder.iterdir()) != set(_FILES):
        raise ValueError("unexpected site checkpoint contents")
    for name in _FILES:
        path = folder / name
        if (bench._linked(path.lstat()) or not path.is_file() or path.stat().st_nlink != 1
                or not 0 < path.stat().st_size <= _LIMIT or _hash(path.read_bytes()) != hashes[name]):
            raise ValueError("changed site checkpoint")


def _publish(work, snapshot):
    """Switch the last-good pointer only after smoke, backup, witness recheck and teardown."""
    data = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
    pending = work / "pending.json"
    with pending.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(work / "last-good.json")
    _sync_dir(work)
    return _hash(data)


def _last_good(work, pin):
    path = work / "last-good.json"
    if (bench._linked(path.lstat()) or not path.is_file() or path.stat().st_nlink != 1
            or path.stat().st_size > 65536):
        raise ValueError("invalid recovery pointer")
    data = path.read_bytes()
    if _hash(data) != pin:
        raise ValueError("changed recovery pointer")
    return json.loads(data)


def _package(git, revision, profile, work, *, legacy):
    sources = git.tree(revision)
    if legacy and (profile.subject in sources or profile.entry in sources):
        raise ValueError("first upgrade requires a pre-Bend Python baseline")
    runtime = runtime_files(git, sources, profile.app, profile.runtime_tests)
    pin = profile.base_runtime_sha256 if legacy else profile.head_runtime_sha256
    if runtime_digest(git, runtime) != pin:
        raise ValueError("wrong recovery baseline" if legacy else "wrong recovery package")
    tree = work / ("base" if legacy else "app")
    _stage(git, runtime, tree)
    files = {n: _hash(git.blob(runtime, n)) for n in runtime}
    content = _hash(json.dumps(files, sort_keys=True, separators=(",", ":")).encode())
    return tree, runtime, content


def _mounted(d, cid, app, content):
    check = d.call("mounted package", "exec", cid, bench._PYTHON, "-I", "-S", "-c",
                   _MOUNTED_PACKAGE, app)
    if check.stderr or check.stdout.splitlines() != [content.encode()]:
        raise RuntimeError("mounted package does not match the reviewed files")
    _idle(d, cid)


def rehearse(repo, revision, profile, artifact, *, python_upgrade=False, store=None, baseline_only=False):
    """Restore only this invocation's checkpoint. No external site, backup path or target commands."""
    if baseline_only and (not python_upgrade or store is None):
        raise ValueError("preparing a Python baseline requires a separate private journal")
    digest = artifact.binding.binary_sha256
    bench._protocol(profile.app, profile.executable_path, profile.pin_env, digest, None)
    if artifact.binding.revision != revision or _hash(artifact.binary) != digest:
        raise ValueError("wrong recovery artifact")
    with tempfile.TemporaryDirectory(prefix="frappe-recovery-") as tmp:
        work = Path(tmp).resolve()
        if work.is_relative_to(repo) or work.is_relative_to(profile.reporter):
            raise ValueError("recovery staging overlaps inputs")
        git = GitInputs(repo, work, time.monotonic() + 5400)
        git.head(revision)
        candidate = _package(git, revision, profile, work, legacy=False)
        if python_upgrade:
            if profile.base_commit == revision or profile.base_runtime_sha256 == profile.head_runtime_sha256:
                raise ValueError("first upgrade needs a distinct Python baseline")
            baseline = _package(git, profile.base_commit, profile, work, legacy=True)
            phases = ("seed",) if baseline_only else ("seed", "wrong-pin", "rollback", "activate", "interrupt", "recovered")
        else:
            phases = ("seed", "wrong-pin", "interrupt", "recovered")
        reporter = work / "reporter"
        copy_reporter(profile.reporter, reporter, profile.reporter_sha256)
        binary = _program(work, "program", artifact.binary)
        tag = "REC-" + secrets.token_hex(10)
        last_good, expected = None, None
        observations = []
        for action in phases:
            legacy = python_upgrade and action in ("seed", "rollback")
            tree, runtime, content = baseline if legacy else candidate
            identity = dict(revision=profile.base_commit if legacy else revision,
                            runtime_sha256=profile.base_runtime_sha256 if legacy else profile.head_runtime_sha256,
                            binary_sha256=None if legacy else digest)
            bench._inputs(tree, binary, reporter, digest)
            if ({p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()} != runtime.keys()
                    or any((tree / n).read_bytes() != git.blob(runtime, n) for n in runtime)):
                raise ValueError("changed staged recovery package")
            restore = None
            if last_good is not None:
                saved = _last_good(work, last_good)
                if (saved["profile"] != profile.sha256 or saved["images"] != bench.service_images()
                        or saved["witnesses"] != expected or saved["tag"] != tag):
                    raise ValueError("checkpoint does not belong to this rehearsal")
                if action in ("rollback", "recovered") and saved["package"] != identity:
                    raise ValueError("rollback does not match the last-good package")
                restore = work / saved["package"]["runtime_sha256"]
                _verify_backup(restore, saved["archives"])
            # Each switch waits for the preceding stack, including its database, to be removed.
            with bench._client(tree, binary, reporter, (repo,)) as d:
                if store is not None:
                    store.begin(d)
                cid, cli = bench._start(d, tree, binary, reporter, profile.app, profile.executable_path,
                                        profile.pin_env, digest, restore=restore, python_baseline=legacy)
                _mounted(d, cid, profile.app, content)

                def probe(what):
                    return _probe(d, cid, tag, profile.pin_env, what)

                if action == "seed":
                    expected = probe("seed")
                    if expected[1:] != [_hash((tag + str(i)).encode()) for i in range(2)]:
                        raise RuntimeError("unexpected site file witnesses")
                smoke = probe("smoke")
                if smoke != expected:
                    raise RuntimeError("Sales Order or files did not survive recovery")
                row = {"step": action, "smoke": smoke, "restored_from": last_good, **identity}
                if action in ("seed", "activate"):
                    backup = work / identity["runtime_sha256"]
                    hashes = _backup(d, cid, cli, backup)
                    if probe("read") != expected:
                        raise RuntimeError("site changed during checkpoint")
                elif action == "wrong-pin":
                    row["after_refusal"] = probe(action)
                    if row["after_refusal"] != expected:
                        raise RuntimeError("failed smoke changed site state")
                elif action == "interrupt":
                    probe(action)
                    row["after_interruption"] = probe("interrupted-state")
                    if any(a == b for a, b in zip(row["after_interruption"], expected, strict=True)):
                        raise RuntimeError("interruption did not exercise database and file recovery")
                _idle(d, cid)
            if action in ("seed", "activate"):
                # Source smoke cannot prove that Bench can restore the archive it just wrote.
                if store is not None:
                    store.finish(d.owner)
                _verify_backup(backup, hashes)
                bench._inputs(tree, binary, reporter, digest)
                with bench._client(tree, binary, reporter, (repo,)) as verifier:
                    if store is not None:
                        store.begin(verifier)
                    restored, _ = bench._start(verifier, tree, binary, reporter, profile.app,
                                               profile.executable_path, profile.pin_env, digest,
                                               restore=backup, python_baseline=legacy)
                    _mounted(verifier, restored, profile.app, content)
                    row["backup_smoke"] = _probe(verifier, restored, tag, profile.pin_env, "smoke")
                    if row["backup_smoke"] != expected:
                        raise RuntimeError("Sales Order or files did not survive backup validation")
                    _idle(verifier, restored)
                _verify_backup(backup, hashes)
                snapshot = dict(package=identity, archives=hashes, witnesses=expected, tag=tag,
                                profile=profile.sha256, images=bench.service_images())
                if baseline_only:
                    snapshot["purpose"] = "python-site-baseline/v1"
                last_good = _publish(work, snapshot)
                row["published"] = last_good
                row["checkpoint"] = hashes
                if store is not None:
                    files = {n: git.blob(runtime, n) for n in runtime}
                    row["durable_sha256"] = store.publish(verifier.owner, snapshot, files, artifact.binary, backup)
            elif store is not None:
                store.finish(d.owner)
            observations.append(row)
        git.head(revision)
        if baseline_only:
            return dict(scope="verified synthetic Python baseline only; not release authorization",
                        site_baseline_sha256=observations[0]["durable_sha256"], observations=observations)
        scope = "Python base to qualified native package" if python_upgrade else "same qualified package"
        return dict(scope=f"local synthetic cold restore, {scope}; not deployment",
                    runtime_sha256=profile.head_runtime_sha256, binary_sha256=digest, images=bench.service_images(),
                    checkpoint=hashes, order_sha256=expected[0], public_sha256=expected[1], private_sha256=expected[2],
                    wrong_pin="submission refused", interrupted_writer_exit=73, observations=observations,
                    restores=len(observations) - 1 + sum("backup_smoke" in row for row in observations),
                    final_smoke="passed")
