"""Synthetic CI packages and a simulated Bench transport, not ERPNext release acceptance."""
import json
import os
import time
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from ontofactory.adapters.frappe.frappe_bench_cell import service_images
import pytest

from ontofactory.lifecycle import bend_release as release
from ontofactory.adapters.frappe import frappe_bench_cell, frappe_gate
from ontofactory.pdd.bend_app_snapshot import GitInputs
from ontofactory.adapters.frappe.frappe_profile import FrappeProfile
from test_bend_build import elf
from test_bend_manifest import ITEM, M, SUBJECT, TEST, snapshot
from test_pdd_bend import git


HOOK = "store/hooks.py"
WITNESS = "store/test_widget.py::WidgetCase::test_submit"
XML = (b'<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0">'
       b'<testcase classname="store.test_widget.WidgetCase" name="test_submit"/></testsuite></testsuites>')


@pytest.fixture
def ci(snapshot, tmp_path_factory, monkeypatch):
    repo, manifest = snapshot
    scratch = tmp_path_factory.mktemp("qualification")
    manifest["boundary_tests"]["R2"].append(WITNESS)
    manifest["glue"].append(HOOK)
    (repo / M).write_bytes(json.dumps(manifest).encode())
    for path, data in {
        "pyproject.toml": b"[project]\nname = 'store'\n", "store/__init__.py": b"",
        HOOK: b"app_name = 'store'\n", "store/template.html": b"<b>Widget</b>\n",
        "store/test_widget.py": (b"class WidgetCase:\n    def test_submit(self): pass\n"
                                 b"class OtherWidgetCase:\n    def test_submit(self): pass\n"),
        "unused.txt": b"not part of the CI application",
    }.items():
        (repo / path).write_bytes(data)
    git(repo, "init", "-qb", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Synthetic app")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "checkout", "-qb", "factory/" + ITEM)
    (repo / "store/discount.py").write_bytes(b"# reviewed adapter bytes\n")
    git(repo, "commit", "-qam", "Synthetic candidate")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    clean = scratch / "remote"
    git(scratch, "clone", "-q", "--no-hardlinks", str(repo), str(clean))
    inputs = GitInputs(clean, scratch, time.monotonic() + 60)
    runtime = frappe_gate.runtime_files(inputs, inputs.tree(head), "store", TEST)
    reporter = scratch / "reporter"
    (reporter / "xmlrunner").mkdir(parents=True)
    (reporter / "xmlrunner/__init__.py").write_bytes(b"# fixture\n")
    reporter_pin = release._sha(release._wire({"xmlrunner/__init__.py": release._sha(b"# fixture\n")}))
    profile = FrappeProfile(release._sha(b"synthetic profile"), repo, ITEM, "store", SUBJECT, "approval",
                            "policy/io.bend", "1"*64, reporter, reporter_pin, WITNESS, TEST,
                            base, frappe_gate.runtime_digest(inputs, runtime), "2"*64)
    d = release.Delivery.__new__(release.Delivery)
    d.repo, d.base, d.head, d.branch = repo, base, head, "factory/" + ITEM
    d.pin, d.context, d.i = "3"*64, {"head": head}, SimpleNamespace(id=ITEM, metrics={})
    d.p = SimpleNamespace(app_id=57, repository="fixture/store", base_branch="main")
    d.r = SimpleNamespace(config=SimpleNamespace(pdd=SimpleNamespace(specs_dir="custom/specs")), _log=Mock())
    d.gate = dict(version=2, application_backend="frappe-bench-v1", application_profile_sha256=profile.sha256,
                  service_images=service_images(), epoch="one", binary_sha256=release._sha(elf()), suite="3 passed", fail_to_pass=WITNESS,
                  base=base, revision=base, kernel_sha256="4"*64, content_sha256="5"*64)
    d.receipt = {"gate": d.gate}
    d.journal = {"context": d.context, "pr": 42}
    d.gh = Mock()
    d.gh.bend_branch_protected.return_value = True
    d.gh.start_bend_check.return_value = 81
    d.gh.branch_head.return_value = base
    d.gh.release_pr.return_value = dict(number=42, head_repo=d.p.repository, base_repo=d.p.repository,
        head_ref=d.branch, base_ref="main", head_sha=head, base_sha=base, merged=False, state="open")
    d.lease = Mock()
    d.lease.approval.return_value = SimpleNamespace(epoch="one", native_sha256="6"*64)
    d.enrollment, d.checked = Mock(), Mock()
    encoded = {"receipt.md": b"synthetic receipt\n", "receipt.json": b'{"fixture":true}\n'}
    for path, data in encoded.items():
        (clean / "custom/specs" / ITEM / path).write_bytes(data)
    monkeypatch.setattr(release.receipts, "_encoded", lambda _: encoded)
    monkeypatch.setattr(release.state, "contract_pins", lambda *_: ())
    monkeypatch.setattr(release.gates, "content_digest", lambda *_: d.gate["content_sha256"])
    monkeypatch.setattr(release.bend_transport, "remote_checkout", lambda *_: nullcontext(clean))
    monkeypatch.setattr(release.gates, "application_profile", lambda root, cfg, item:
                        profile if (root, cfg, item) == (repo, d.r.config, ITEM) else pytest.fail("profile rebound"))
    evidence = SimpleNamespace(outcome=release.BendOutcome.KERNEL_ACCEPTED, diagnostics_sha256=release._sha(b"[]"),
                               to_bytes=lambda: b"fixture verdict")
    monkeypatch.setattr(release, "check_bend", lambda *a, **k: SimpleNamespace(evidence=evidence, diagnostics=b"[]"))

    def application(root, config, m, approval, old, revision, kernel, pin, image, *, profile):
        assert root == clean != profile.checkout and (old, revision) == (base, head)
        assert config is d.r.config and profile is original
        return {**d.gate, "revision": head, "kernel_sha256": pin}, SimpleNamespace(binary=elf())

    original = profile
    monkeypatch.setattr(release.gates, "application_check", application)
    return d, clean, profile


def test_ci_retains_and_exercises_exact_remote_package_not_working_copy(ci, monkeypatch):
    d, clean, profile = ci
    (d.repo / HOOK).write_bytes(b"not the tested bytes")
    observed = []

    def bench(tree, program, **options):
        assert tree != clean and not (tree / ".git").exists() and not (tree / "unused.txt").exists()
        assert (tree / HOOK).read_bytes() == (clean / HOOK).read_bytes()
        assert program.read_bytes() == elf() and options["executable_sha256"] == d.gate["binary_sha256"]
        assert (options["reporter"] / "xmlrunner/__init__.py").read_bytes() == b"# fixture\n"
        assert options["reporter"] != profile.reporter
        assert (options["app"], options["executable_path"], options["pin_env"], options["selection"]) == (
            "store", "/opt/store/discount", "STORE_BEND_SHA256", ("store.test_widget", "WidgetCase", "test_submit"))
        observed.append(tree)
        return 0, XML

    monkeypatch.setattr(frappe_bench_cell, "run_site", bench)
    store = clean.parent / "ledger"
    with release.state.item_lease(d.repo, ITEM, state_dir=store) as writer:
        d.lease.save_delivery.side_effect = writer.save_delivery
        assert d.ci()[0] == "passed"
    assert len(observed) == 1 and not observed[0].exists()
    with release.state.item_lease(d.repo, ITEM, state_dir=store) as reader:
        journal = reader.delivery_checkpoint()
        record = json.loads(reader.release_blob("ci-gate", journal["ci"]))
        index = record["frappe_runtime"]
        assert release._sha(release._wire(index)) == profile.head_runtime_sha256
        assert set(index) == {"pyproject.toml", "store/__init__.py", HOOK, "store/discount.py", "store/test_widget.py",
                              "store/template.html", TEST}
        for path, (mode, pin) in index.items():
            assert mode == "100644" and reader.release_blob("release-file", pin) == (clean / path).read_bytes()
        assert record["glue"] == {p: index[p][1] for p in (HOOK, "store/discount.py")}
        assert reader.release_blob("release-file", d.gate["binary_sha256"]) == elf()
        assert not {"activation", "release", "smoked"}.intersection(journal)


@pytest.mark.parametrize("damage", ["profile-absent", "profile-changed", "withdrawn", "client-path", "receipt",
                                    "runtime", "reporter", "wrong-method", "wrong-class", "exit"])
def test_ci_never_issues_check_for_unpinned_inputs_or_unobserved_witness(ci, monkeypatch, damage):
    d, clean, profile = ci
    if damage.startswith("profile"):
        monkeypatch.setattr(release.gates, "application_profile", lambda *_:
                            None if damage == "profile-absent" else replace(profile, sha256="0"*64))
        monkeypatch.setattr(release, "check_bend", lambda *a, **k: pytest.fail("unchecked profile"))
    if damage == "withdrawn":
        monkeypatch.setattr(release.gates, "application_profile", Mock(side_effect=[profile, None]))
    if damage == "client-path":
        monkeypatch.setenv("PATH", str(d.repo) + os.pathsep + os.environ["PATH"])
        monkeypatch.setattr(release, "check_bend", lambda *a, **k: pytest.fail("unsafe host PATH"))
    if damage == "receipt":
        (clean / "custom/specs" / ITEM / "receipt.md").write_bytes(b"other receipt\n")
        monkeypatch.setattr(release, "check_bend", lambda *a, **k: pytest.fail("unchecked receipt"))
    if damage == "runtime":
        # A rebuilt index must still match the locally reviewed package pin.
        select = frappe_gate.runtime_files
        monkeypatch.setattr(frappe_gate, "runtime_files", lambda *a:
                            {p: m for p, m in select(*a).items() if p != "store/template.html"})
    if damage == "reporter":
        (profile.reporter / "xmlrunner/__init__.py").write_bytes(b"changed")
    if damage in {"wrong-method", "wrong-class", "exit"}:
        result = {"wrong-method": (0, XML.replace(b"test_submit", b"test_other")),
                  "wrong-class": (0, XML.replace(b"WidgetCase", b"OtherWidgetCase")), "exit": (1, XML)}[damage]
        monkeypatch.setattr(frappe_bench_cell, "run_site", lambda *a, **k: result)
    else:
        monkeypatch.setattr(frappe_bench_cell, "run_site", lambda *a, **k: pytest.fail("launched with stale inputs"))
    with pytest.raises(ValueError):
        d.ci()
    assert not d.journal.get("ci") and not d.journal.get("check")
    assert not any(call.args[-1] is not None for call in d.gh.finish_bend_check.call_args_list)


@pytest.mark.parametrize("pr", ["absent", "wrong-head", "wrong-pr", "exact", "private-pilot"])
def test_frappe_pr_is_read_only_and_must_already_match(ci, monkeypatch, pr):
    d, _, _ = ci
    if pr == "private-pilot":
        d.p.private_pilot_repository_id = 321
        d.gh.bend_private_pilot.return_value = True
    d.journal.update(publication_from=d.base, revoking=None)
    before = dict(d.journal)
    monkeypatch.setattr(release.bend_transport, "push_head", lambda *_: pytest.fail("published a Frappe app"))
    d.gh.find_release_pr.return_value = None if pr == "absent" else 42
    if pr in {"wrong-head", "wrong-pr"}:
        if pr == "wrong-head":
            d.gh.release_pr.return_value["head_sha"] = d.base
        else:
            d.gh.find_release_pr.return_value = 43
        with pytest.raises(ValueError, match="head|PR identity"):
            d.pr()
        assert d.lease.save_delivery.call_count == 0
        assert d.journal["publication_from"] == d.base
    else:
        assert d.pr()[0] == ("waiting" if pr == "absent" else "passed")
        if pr in ("exact", "private-pilot"):
            assert d.i.pr_url.endswith("/pull/42")
            assert d.journal["publication_from"] is None
        else:
            assert d.journal == before
    d.gh.pr_create.assert_not_called()
    d.gh.pr_edit.assert_not_called()
    if pr == "private-pilot":
        d.gh.bend_branch_protected.assert_not_called()
        d.gh.bend_private_pilot.assert_called_with(d.p.base_branch, 321)


@pytest.mark.parametrize("stage", ["approve", "merge", "deploy", "smoke"])
def test_qualification_cannot_use_legacy_release_or_resume_a_discount_smoke(stage):
    d = release.Delivery.__new__(release.Delivery)
    d.gate = {"version": 2, "application_backend": "frappe-bench-v1", "application_profile_sha256": "1"*64}
    d.journal = {"release": "a"*64, "smoked": "a"*64}
    with pytest.raises(ValueError, match="qualification.*release"):
        getattr(d, stage)()
