"""Synthetic project fixtures for the Frappe qualification gate."""

import hashlib
import os
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ontofactory.adapters.frappe import frappe_gate as gate
from ontofactory.pdd.bend_app_snapshot import GitInputs
from test_pdd_bend import git


class Tree:
    def __init__(self, data):
        self.data = data

    def blob(self, tree, path):
        return self.data[path]


def contents(paths):
    obj = Tree(paths)
    return obj, {
        name: (b"100644", b"blob", hashlib.sha1(data).hexdigest(), str(len(data)).encode())
        for name, data in paths.items()
    }


def sample():
    return {
        "orders/__init__.py": b"",
        "pyproject.toml": b"[project]\nname='orders'\n",
        "orders/test_order.py": b"class TestOrder:\n    def test_submit(self): assert True\n",
        "orders/helpers/.frappe": b"",
        "pilot/test_adapter.py": b"def test_checked(): assert True\n",
    }


def test_runtime_scope_uses_only_regular_application_data_and_the_adapter_test():
    files = sample() | {".git/config": b"do not stage", "docs/example.json": b"not an app input"}
    git, tree = contents(files)
    selected = gate.runtime_files(git, tree, "orders", "pilot/test_adapter.py")
    assert set(selected) == set(sample())
    assert gate.inventory(git, selected, "orders", "pilot/test_adapter.py") == (
        {"orders.test_order.TestOrder.test_submit"},
        {"pilot/test_adapter.py::test_checked"},
    )
    pin = gate.runtime_digest(git, selected)
    changed, second = contents(sample() | {"orders/__init__.py": b"# changed"})
    assert gate.runtime_digest(changed, second) != pin


@pytest.mark.parametrize(
    "path",
    [
        "orders/.env",
        "orders/keys/server.pem",
        "orders/__pycache__/x.pyc",
        "orders/.git/config",
        "orders/site_config.json",
        "other/test_missed.py",
        "conftest.py",
    ],
)
def test_unsupported_runtime_input_fails_instead_of_skipping_a_check_or_staging_a_secret(path):
    git, tree = contents(sample() | {path: b"content"})
    with pytest.raises(ValueError):
        gate.runtime_files(git, tree, "orders", "pilot/test_adapter.py")


def test_hidden_markers_must_be_empty_and_links_or_case_aliases_refused():
    for path, meta in [
        ("orders/helpers/.frappe", (b"120000", b"blob", "a" * 40, b"0")),
        ("orders/TEST_ORDER.py", (b"100644", b"blob", "a" * 40, b"0")),
    ]:
        git, tree = contents(sample())
        tree[path] = meta
        with pytest.raises(ValueError):
            gate.runtime_files(git, tree, "orders", "pilot/test_adapter.py")
    git, tree = contents(sample() | {"orders/helpers/.frappe": b"nonempty"})
    with pytest.raises(ValueError):
        gate.runtime_files(git, tree, "orders", "pilot/test_adapter.py")


@pytest.mark.skipif(os.name == "nt", reason="POSIX staging modes")
def test_staging_normalizes_nested_marker_only_directories_without_changing_checkout(tmp_path):
    repo, staged = tmp_path / "source", tmp_path / "staged"
    files = sample() | {"orders/helpers/empty/nested/.gitkeep": b""}
    executable_marker = "orders/helpers/.frappe"
    old_mask = os.umask(0o077)
    try:
        for path, data in files.items():
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "update-index", "--chmod=+x", executable_marker)
        inputs = GitInputs(repo, tmp_path, time.monotonic() + 60)
        tree = inputs.tree(git(repo, "write-tree").decode().strip())
        gate._stage(inputs, gate.runtime_files(inputs, tree, "orders", "pilot/test_adapter.py"), staged)
    finally:
        os.umask(old_mask)

    for path in staged.rglob("*"):
        relative = path.relative_to(staged)
        executable = path.is_dir() or relative.as_posix() == executable_marker
        assert path.stat().st_mode & 0o777 == (0o755 if executable else 0o644)
        assert (repo / relative).stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)
    for path, data in files.items():
        assert (staged / path).read_bytes() == (repo / path).read_bytes() == data


def test_shared_mapping_does_not_double_count_tests_and_unknown_selector_is_rejected():
    w = "orders/test_order.py::TestOrder::test_submit"
    a = "pilot/test_adapter.py::test_checked"
    p = SimpleNamespace(app="orders", runtime_tests="pilot/test_adapter.py", witness=w)
    m = SimpleNamespace(boundary_tests=[("R1", [a, w]), ("R2", [w])])
    git, tree = contents(sample())
    assert gate.required(m, p, *gate.inventory(git, tree, p.app, p.runtime_tests)) == tuple(sorted((a, w)))
    m.boundary_tests.append(("R3", ["orders/test_order.py::TestOrder::test_imaginary"]))
    with pytest.raises(ValueError):
        gate.required(m, p, *gate.inventory(git, tree, p.app, p.runtime_tests))


@pytest.mark.parametrize("green_witness", [True, False], ids=["full-suite", "isolated-head-failed"])
def test_exercise_sites_isolates_the_selected_class_before_the_full_suite(monkeypatch, green_witness):
    from ontofactory.adapters.frappe import frappe_bench_cell as bench
    from test_frappe_observations import CLASS, METHOD, SELECTED, report, xml

    module, class_name = CLASS.rsplit(".", 1)
    selected = (module, class_name, METHOD)
    sibling = module + ".OtherWidgets"
    expected = {SELECTED, f"{sibling}.{METHOD}"}
    logs = []

    def run(tree, binary, *, selection):
        logs.append((tree, selection))
        if selection is None:
            return 0, xml(report((CLASS, [METHOD]), (sibling, [METHOD])))
        assert selection == selected
        red = tree == "base" or not green_witness
        return int(red), xml(report(red=red))

    monkeypatch.setattr(bench, "run_site", run)
    if green_witness:
        gate._exercise_sites("base", "head", "bin", SELECTED, expected, {})
        assert logs == [("base", selected), ("head", selected), ("head", None)]
    else:
        with pytest.raises(ValueError, match="exit code"):
            gate._exercise_sites("base", "head", "bin", SELECTED, expected, {})
        assert logs == [("base", selected), ("head", selected)]


def test_staged_witness_uses_base_then_candidate_package_with_one_candidate_executable(tmp_path, monkeypatch):
    from ontofactory.adapters.frappe import frappe_bench_cell
    from test_bend_app_tests import report as pytest_report
    from test_frappe_dispatch import host_profile
    from test_frappe_observations import METHOD, report, xml

    witness_file, caller, adapter = "sample_app/setup/test_widgets.py", "sample_app/__init__.py", "tests/test_adapter.py"
    witness = f"{witness_file}::TestWidgets::{METHOD}"
    base = {caller: b"version = 1\n", witness_file: b"class TestWidgets:\n    def test_count(self): pass\n",
            adapter: b"def test_policy(): pass\n", "pyproject.toml": b"[project]\nname = 'sample_app'\n"}
    head = {**base, caller: b"version = 2\n",
            witness_file: b"from sample_app import version\nclass TestWidgets:\n    def test_count(self): assert version == 2\n"}
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")

    def commit(files):
        for path, data in files.items():
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Synthetic app")
        return git(repo, "rev-parse", "HEAD").decode().strip()

    old, rev = commit(base), commit(head)
    profile = replace(host_profile(repo, old), app="sample_app", witness=witness, runtime_tests=adapter,
                      head_runtime_sha256=gate.runtime_digest(*contents(head)),
                      base_runtime_sha256=gate.runtime_digest(*contents(base)))
    goals = (witness, adapter + "::test_policy")
    manifest = SimpleNamespace(item=profile.item, boundary_tests=[("R1", goals)])
    binary = b"inert candidate executable"
    pin = hashlib.sha256(binary).hexdigest()
    artifact = SimpleNamespace(binary=binary, binding=SimpleNamespace(binary_sha256=pin))
    monkeypatch.setattr(gate.checks, "_declared", lambda *_: {"glue": [caller]})
    monkeypatch.setattr(gate, "copy_reporter", lambda *_: None)
    sites = []

    def observe(tree, elf, **opts):
        red = not sites
        sites.append({p.relative_to(tree).as_posix(): p.read_bytes() for p in tree.rglob("*") if p.is_file()})
        assert elf.read_bytes() == binary and opts["executable_sha256"] == pin
        return int(red), xml(report(red=red))

    monkeypatch.setattr(frappe_bench_cell, "run_site", observe)
    monkeypatch.setattr(gate.checks, "_run_pytest", lambda *a, **k: pytest_report([goals[1]]))
    result = gate.run_frappe_tests(repo, manifest, revision=rev, base=old, artifact=artifact,
                                   profile=profile, python_image=gate.checks.PYTHON_IMAGE)
    assert result.fail_to_pass == witness
    assert sites == [base | {witness_file: head[witness_file]}, head, head]


def test_reporter_copy_not_dependent_on_operator_umask(tmp_path):
    import json

    source = tmp_path / "source"
    dest = tmp_path / "staged"
    (source / "xmlrunner").mkdir(parents=True)
    (source / "xmlrunner/__init__.py").write_bytes(b"")
    raw = json.dumps(
        {"xmlrunner/__init__.py": hashlib.sha256(b"").hexdigest()}, sort_keys=True, separators=(",", ":")
    ).encode()
    mask = os.umask(0o077)
    try:
        gate.copy_reporter(source, dest, hashlib.sha256(raw).hexdigest())
    finally:
        os.umask(mask)
    assert (dest / "xmlrunner/__init__.py").read_bytes() == b""
    if os.name != "nt":
        assert (dest.stat().st_mode & 0o777) == 0o755 and (
            (dest / "xmlrunner").stat().st_mode & 0o777
        ) == 0o755
        assert ((dest / "xmlrunner/__init__.py").stat().st_mode & 0o777) == 0o644
