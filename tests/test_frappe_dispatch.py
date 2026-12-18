"""Opt-in dispatch and gate freshness must stay fail closed without a reviewed host profile."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ontofactory.lifecycle import bend_gate as gates
from ontofactory.adapters.frappe.frappe_profile import FrappeProfile


def host_profile(checkout, base="a" * 40):
    return FrappeProfile(
        "a" * 64,
        checkout,
        "ORDERS",
        "orders",
        "app/policy.bend",
        "permit",
        "app/io.bend",
        "1" * 64,
        checkout / "reporter",
        "2" * 64,
        "orders/test_orders.py::Case::test_submit",
        "tests/test_adapter.py",
        base,
        "3" * 64,
        "4" * 64,
    )


def config():
    return SimpleNamespace(
        tests=SimpleNamespace(command="unsafe host command", trusted_command="", reset_command=""),
        project=SimpleNamespace(app_package="orders"),
    )


def test_checkout_cannot_turn_on_network_via_config(monkeypatch, tmp_path):
    monkeypatch.delenv("ONTOFACTORY_FRAPPE_PROFILE", raising=False)
    with pytest.raises(ValueError, match="checkout-configured"):
        gates.application_profile(tmp_path, config(), "ORDERS")
    c = config()
    c.tests.command = ""
    assert gates.application_profile(tmp_path, c, "ORDERS") is None


def test_explicit_profile_must_match_item_and_app(tmp_path, monkeypatch):
    from ontofactory.adapters.frappe import frappe_profile

    monkeypatch.setenv("ONTOFACTORY_FRAPPE_PROFILE", str(tmp_path / "op.json"))
    monkeypatch.setattr(
        frappe_profile, "load_profile", lambda *_: SimpleNamespace(item="OTHER", app="orders")
    )
    with pytest.raises(ValueError, match="profile"):
        gates.application_profile(tmp_path, config(), "ORDERS")
    monkeypatch.setattr(
        frappe_profile, "load_profile", lambda *_: SimpleNamespace(item="ORDERS", app="another")
    )
    with pytest.raises(ValueError, match="profile"):
        gates.application_profile(tmp_path, config(), "ORDERS")


def test_freshness_requires_the_same_backend_and_exact_profile_pin(tmp_path):
    p = host_profile(tmp_path)
    from ontofactory.adapters.frappe.frappe_bench_cell import service_images

    v2 = {
        "version": 2,
        "service_images": service_images(),
        "application_backend": "frappe-bench-v1",
        "application_profile_sha256": p.sha256,
    }
    assert gates.matches_profile(v2, p) and gates.matches_profile({"version": 1}, None)
    assert not gates.matches_profile(v2, None) and not gates.matches_profile({"version": 1}, p)
    assert not gates.matches_profile(dict(v2, application_profile_sha256="b" * 64), p)
    for key in v2["service_images"]:
        assert not gates.matches_profile(dict(v2, service_images={**service_images(), key: "another"}), p)


@pytest.fixture
def qualification_command(tmp_path, monkeypatch):
    from ontofactory import cli
    from ontofactory.lifecycle import bend_state, checkout_lease
    from ontofactory.pdd import bend_manifest
    from ontofactory.adapters.frappe import frappe_profile
    from contextlib import nullcontext

    profile = host_profile(tmp_path)
    m = SimpleNamespace(spec="specs/ORDERS", subject=profile.subject,
                        candidate_files=(profile.subject, "app/helper.bend", profile.entry))
    monkeypatch.setattr(frappe_profile, "load_profile", lambda *_: profile)
    monkeypatch.setattr(checkout_lease, "checkout_lease", lambda *_: nullcontext())
    monkeypatch.setattr(bend_manifest, "load_manifest", lambda *_: m)
    monkeypatch.setattr(gates, "require_clean", lambda *_: None)
    monkeypatch.setattr(bend_state, "contract_pins", lambda *_: ("a" * 64, "b" * 64))
    args = cli.parser().parse_args(
        [
            "qualify-frappe",
            "ORDERS",
            "--repo",
            str(tmp_path),
            "--profile",
            str(tmp_path / "p"),
            "--native-sha256",
            "a" * 64,
            "--spec-sha256",
            "b" * 64,
        ]
    )
    c = config()
    c.pdd = SimpleNamespace(specs_dir="specs")
    return args, c, profile


def test_qualification_requires_both_hashes_before_native_execution(tmp_path, monkeypatch, qualification_command):
    from ontofactory.pdd import bend

    args, c, _ = qualification_command
    args.spec_sha256 = "0" * 64
    monkeypatch.setattr(bend, "check_bend", lambda *a, **kw: pytest.fail("must not launch kernel"))
    with pytest.raises(ValueError, match="both independently reviewed"):
        args.func(args, tmp_path, c)


def test_checkpoint_directory_needs_an_explicit_rehearsal(tmp_path, monkeypatch, qualification_command):
    from ontofactory.pdd import bend

    args, c, _ = qualification_command
    args.checkpoint_dir = tmp_path / "store"
    monkeypatch.setattr(bend, "check_bend", lambda *a, **k: pytest.fail("unexpected kernel"))
    with pytest.raises(ValueError, match="requires a recovery rehearsal"):
        args.func(args, tmp_path, c)
    assert not args.checkpoint_dir.exists()


@pytest.mark.parametrize("failure", ["none", "kernel", "changed-after"])
def test_restore_is_not_a_build_or_qualification(tmp_path, monkeypatch, qualification_command, capsys, failure):
    from contextlib import nullcontext
    from ontofactory import cli
    from ontofactory.adapters.frappe import frappe_checkpoint, frappe_gate
    from ontofactory.pdd import bend, bend_build

    _, config, profile = qualification_command
    args = cli.parser().parse_args([
        "restore-frappe", "ORDERS", "--profile", str(tmp_path / "profile"), "--repo", str(tmp_path),
        "--checkpoint-dir", str(tmp_path / "store"), "--binary-sha256", "c"*64,
        "--native-sha256", "a"*64, "--spec-sha256", "b"*64,
    ])
    rev = "d"*40
    monkeypatch.setattr(gates, "head_commit", Mock(side_effect=[rev, "e"*40 if failure == "changed-after" else rev]))
    monkeypatch.setattr(gates, "base_commit", lambda *_: profile.base_commit)
    outcome = SimpleNamespace(value="rejected") if failure == "kernel" else gates.BendOutcome.KERNEL_ACCEPTED
    kernel = Mock(return_value=SimpleNamespace(evidence=SimpleNamespace(outcome=outcome)))
    monkeypatch.setattr(bend, "check_bend", kernel)
    monkeypatch.setattr(bend_build, "build_bend", lambda *a, **k: pytest.fail("rebuilt on restore"))
    monkeypatch.setattr(frappe_gate, "run_frappe_tests", lambda *a, **k: pytest.fail("unexpected qualification"))
    journal = Mock(return_value=nullcontext("store"))
    restore = Mock(return_value={"scope": "restore only"})
    monkeypatch.setattr(frappe_checkpoint, "journal", journal)
    monkeypatch.setattr(frappe_checkpoint, "restore", restore)
    if failure == "none":
        assert args.func(args, tmp_path, config) == 0
        assert json.loads(capsys.readouterr().out) == restore.return_value
        journal.assert_called_once_with(args.checkpoint_dir, profile, rev, ("a"*64, "b"*64), "c"*64, create=False)
        restore.assert_called_once_with("store", profile)
    else:
        with pytest.raises(ValueError, match="kernel did not accept|inputs changed"):
            args.func(args, tmp_path, config)
        assert not capsys.readouterr().out
        if failure == "kernel":
            journal.assert_not_called()
    kernel.assert_called_once()


@pytest.mark.parametrize("recovery", [None, "rehearse_recovery", "rehearse_python_upgrade"])
def test_qualification_builds_the_reviewed_entry_among_multiple_sources(tmp_path, monkeypatch, qualification_command,
                                                                       capsys, recovery):
    from ontofactory.adapters.frappe import frappe_gate, frappe_recovery
    from ontofactory.pdd import bend, bend_build
    from ontofactory.pdd.bend_app_tests import AppResults

    args, c, profile = qualification_command
    assert args.rehearse_recovery is args.rehearse_python_upgrade is False
    if recovery:
        setattr(args, recovery, True)
    drill = Mock(return_value={"scope": "local recovery only"})
    monkeypatch.setattr(frappe_recovery, "rehearse", drill)
    monkeypatch.setattr(gates, "head_commit", lambda *_: "b" * 40)
    monkeypatch.setattr(gates, "base_commit", lambda *_: profile.base_commit)
    evidence = SimpleNamespace(outcome=gates.BendOutcome.KERNEL_ACCEPTED, accepted_laws=(), to_bytes=lambda: b"kernel")
    monkeypatch.setattr(bend, "check_bend", lambda *a, **kw: SimpleNamespace(evidence=evidence))
    build = Mock(return_value=SimpleNamespace(binding=SimpleNamespace(binary_sha256="3" * 64)))
    monkeypatch.setattr(bend_build, "build_bend", build)
    result = AppResults((profile.witness,), "1 passed", profile.witness)
    monkeypatch.setattr(frappe_gate, "run_frappe_tests", lambda *a, **kw: result)
    assert args.func(args, tmp_path, c) == 0
    assert build.call_args.kwargs["entry"] == profile.entry
    assert build.call_args.kwargs["reviewed_profile"] is profile
    report = json.loads(capsys.readouterr().out)
    if recovery:
        drill.assert_called_once_with(tmp_path, "b" * 40, profile, build.return_value,
                                      python_upgrade=recovery == "rehearse_python_upgrade", store=None,
                                      baseline_only=False)
        assert report["recovery"] == drill.return_value
    else:
        drill.assert_not_called()
        assert "recovery" not in report
    assert report["base"] == profile.base_commit and report["fail_to_pass"] == profile.witness
    assert report["binary_sha256"] == build.return_value.binding.binary_sha256
    for fact in ("base app package", "frozen candidate witness file", "candidate executable",
                 "candidate app package", "same executable", "No base executable was tested"):
        assert fact in report["fail_to_pass_scope"]


def test_original_gate_unchanged_and_frappe_gate_records_profile_provenance(tmp_path, monkeypatch):
    from ontofactory.adapters.frappe import frappe_gate, frappe_bench_cell
    from ontofactory.pdd.bend_app_tests import AppResults

    base, head = "a" * 40, "b" * 40
    p = host_profile(tmp_path, base)
    m = SimpleNamespace(
        item="ORDERS",
        spec="specs/ORDERS",
        candidate_files=("app/policy.bend", "app/main.bend", p.entry),
        subject="app/policy.bend",
    )
    approval = SimpleNamespace(native_sha256="1" * 64, spec_sha256="2" * 64, epoch="review-epoch")
    result = AppResults(
        ("orders/test_orders.py::Case::test_submit",), "3 passed", "orders/test_orders.py::Case::test_submit"
    )
    monkeypatch.setattr(gates, "head_commit", lambda *_: head)
    monkeypatch.setattr(gates, "require_clean", lambda *_: None)
    monkeypatch.setattr(gates, "content_digest", lambda *_: "0" * 64)
    monkeypatch.setattr(gates, "_policy", lambda *_: {})
    options = []

    def build(*args, **kw):
        options.append(kw)
        binding = SimpleNamespace(entry=kw["entry"], snapshot_sha256="4" * 64, binary_sha256="3" * 64)
        return SimpleNamespace(binding=binding)

    monkeypatch.setattr(gates, "build_bend", build)
    calls = []
    monkeypatch.setattr(
        frappe_gate, "run_frappe_tests", lambda *a, **kw: (calls.append(("frappe", kw)), result)[1]
    )
    monkeypatch.setattr(
        gates, "run_application_tests", lambda *a, **kw: (calls.append(("reference", kw)), result)[1]
    )
    args = (tmp_path, config(), m, approval, base, head, b"kernel", "8" * 64, "sha256:" + "5" * 64)
    v2, _ = gates.application_check(*args, profile=p)
    assert options[-1]["reviewed_profile"] is p and calls[-1][1]["profile"] is p
    assert calls[-1][0] == "frappe" and calls[-1][1]["original_checkout"] == tmp_path
    assert v2["service_images"] == frappe_bench_cell.service_images() and gates.matches_profile(v2, p)
    assert v2["entry"] == p.entry
    v1, _ = gates.application_check(*args)
    assert v1["entry"] == "app/main.bend"
    assert (
        "reviewed_profile" not in options[-1]
        and calls[-1][0] == "reference"
        and gates.matches_profile(v1, None)
    )
    assert "service_images" not in v1 and "application_profile_sha256" not in v1


def test_backend_lookup_rejects_unknown_or_ambiguous_authority(tmp_path, monkeypatch):
    from ontofactory import adapters
    from ontofactory.adapters.frappe import qualification

    profile = host_profile(tmp_path)
    assert (
        adapters.backend_for_profile(profile) is adapters.backend_for_id("frappe-bench-v1") is qualification
    )
    with pytest.raises(ValueError):
        adapters.backend_for_id("uninstalled.module")
    with pytest.raises(ValueError):
        adapters.backend_for_profile(
            SimpleNamespace(**{key: getattr(profile, key) for key in profile.__slots__})
        )
    monkeypatch.setattr(adapters, "qualification_backends", lambda: (qualification, qualification))
    with pytest.raises(ValueError):
        adapters.backend_for_profile(profile)
    with pytest.raises(ValueError):
        adapters.backend_for_id("frappe-bench-v1")


def test_qualification_usage_errors_are_caught_when_cli_runs_as_main(tmp_path, monkeypatch, capsys):
    import runpy
    import sys
    from ontofactory import config as factory_config
    from ontofactory.adapters.frappe import frappe_profile

    monkeypatch.setattr(factory_config, "load_operator_env", lambda: [])
    monkeypatch.setattr(factory_config, "load_config", lambda _: config())
    monkeypatch.setattr(
        frappe_profile, "load_profile", lambda *_: SimpleNamespace(item="OTHER", app="orders")
    )
    # Exercise a fresh module entry point rather than calling an already imported CLI handler.
    monkeypatch.delitem(sys.modules, "ontofactory.cli", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ontofactory.cli",
            "qualify-frappe",
            "ORDERS",
            "--repo",
            str(tmp_path),
            "--profile",
            str(tmp_path / "p"),
            "--native-sha256",
            "a" * 64,
            "--spec-sha256",
            "b" * 64,
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("ontofactory.cli", run_name="__main__", alter_sys=True)
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert "ontofactory qualify-frappe: profile does not match" in error and "Traceback" not in error
