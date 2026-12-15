"""Disposable operator profiles and synthetic IO. No enrollment, Bench, or live compilation."""
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from ontofactory.pdd import bend_build
from ontofactory.adapters.frappe.frappe_profile import load_profile
from test_bend_build import ENTRY, IO, case, elf
from test_bend_manifest import ITEM, SUBJECT, snapshot
from test_pdd_bend import git


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def operator(tmp_path_factory):
    # Keep operator files outside the candidate repository on both platforms. Windows Temp may have shared ACLs.
    with tempfile.TemporaryDirectory(dir=Path.home() if os.name == "nt" else tmp_path_factory.getbasetemp()) as directory:
        state = Path(directory)
        reporter = state / "reporter"
        reporter.mkdir(mode=0o700)
        yield state / "profile.json", reporter


def fields(repo, reporter):
    return dict(version=1, checkout=str(repo), item=ITEM, app="sample_app", subject=SUBJECT,
                entrypoint="approval", entry=ENTRY, io_sha256=sha(IO), reporter=str(reporter),
                reporter_sha256=sha(b"reporter"), witness="sample_app/tests/test_widget.py::WidgetCase::test_state",
                runtime_tests="tests/test_adapter.py", base_commit="a" * 40,
                head_runtime_sha256=sha(b"head"), base_runtime_sha256=sha(b"base"))


def write(path, data):
    path.write_bytes(json.dumps(data).encode() if isinstance(data, dict) else data)
    path.chmod(0o600)
    return path


@pytest.fixture
def inputs(tmp_path, operator):
    repo = tmp_path / "checkout"
    repo.mkdir()
    git(repo, "init", "-q")
    path, reporter = operator
    return path, repo, fields(repo, reporter)


def test_loads_exact_profile_bytes_and_derived_values(inputs):
    path, repo, data = inputs
    raw = json.dumps(data, indent=2).encode() + b"\r\n"
    profile = load_profile(write(path, raw), repo)
    assert profile.sha256 == sha(raw)
    assert profile.checkout == repo and profile.reporter == Path(data["reporter"])
    for key in data.keys() - {"version", "checkout", "reporter"}:
        assert getattr(profile, key) == data[key]
    assert (profile.executable_path, profile.pin_env) == ("/opt/sample_app/discount", "SAMPLE_APP_BEND_SHA256")
    with pytest.raises(FrozenInstanceError):
        profile.entry = "replacement.bend"
    assert load_profile(write(path, data), repo).sha256 != profile.sha256


@pytest.mark.parametrize(("key", "value"), [
    ("version", True), ("version", 2), ("command", "anything"), ("pin_env", "PATH"),
    ("executable_path", "/opt/other/tool"), ("checkout", "relative"), ("reporter", "relative"),
    ("item", "a/b"), ("app", "sample-app"), ("app", "sample.app"), ("app", "con"),
    ("app", "xmlrunner"), ("app", "frappe"), ("app", "class"),
    ("subject", "src/../policy.bend"), ("entry", "src\\main.bend"), ("entry", "Policy/discount.bend"),
    ("entry", "boot.py"), ("entrypoint", "select()"), ("io_sha256", "E" * 64), ("reporter_sha256", None),
    ("base_commit", "HEAD"), ("base_commit", "1" * 39), ("head_runtime_sha256", 1), ("base_runtime_sha256", ""),
    ("runtime_tests", ["tests/test_adapter.py"]), ("runtime_tests", "tests/test_*.py"),
    ("runtime_tests", "tests/test_adapter.py::test_state"), ("runtime_tests", "../tests/test_adapter.py"),
    ("runtime_tests", "sample_app/tests/test_widget.py"),
    ("witness", "other/tests/test_widget.py::WidgetCase::test_state"),
    ("witness", "sample_app/bad.name/test_widget.py::WidgetCase::test_state"),
    ("witness", "sample_app/../test_widget.py::WidgetCase::test_state"),
    ("witness", "sample_app/test_widget.py::WidgetCase"), ("witness", "sample_app/test_widget.py::test_state"),
    ("witness", "sample_app/test_widget.py::WidgetCase::setUp"), ("witness", "sample_app/test_widget.py::C::test_*"),
    ("witness", "sample_app/test_widget.py::C::test_state[0]"), ("witness", "sample_app/test_widget.py::C::test_a;id"),
])
def test_fixed_schema_accepts_only_literal_selectors_and_pins(inputs, key, value):
    path, repo, data = inputs
    with pytest.raises(ValueError):
        load_profile(write(path, {**data, key: value}), repo)


def test_missing_duplicate_and_oversize_profiles_fail_closed(inputs):
    path, repo, data = inputs
    raw = json.dumps(data).encode()
    del data["base_runtime_sha256"]
    for invalid in (data, b'{"version":1,' + raw[1:], raw + b" " * 65536):
        with pytest.raises(ValueError):
            load_profile(write(path, invalid), repo)


def test_candidate_config_or_another_checkout_is_not_authority(inputs, monkeypatch):
    path, repo, data = inputs
    local = repo / ".ontofactory"
    local.mkdir(mode=0o700)
    forged = write(local / "profile.json", data)
    monkeypatch.setenv("FRAPPE_PROFILE", str(forged))
    with pytest.raises(FileNotFoundError):
        load_profile(path, repo)
    with pytest.raises(ValueError):
        load_profile(forged, repo)
    other = repo.with_name("second")
    other.mkdir()
    git(other, "init", "-q")
    with pytest.raises(ValueError):
        load_profile(write(path, data), other)
    subdir = repo / "subdir"
    subdir.mkdir()
    with pytest.raises((ValueError, FileNotFoundError)):
        load_profile(write(path, {**data, "checkout": str(subdir)}), subdir)


@pytest.mark.parametrize("bare", [False, True])
@pytest.mark.parametrize("component", ["profile", "reporter"])
def test_policy_and_reporter_stay_outside_every_git_tree(inputs, bare, component):
    path, repo, data = inputs
    folder = Path(data["reporter"]) if component == "reporter" else path.parent
    if bare:
        git(folder, "init", "--bare", "-q")
    else:
        (folder / ".git").write_text("gitdir: elsewhere")
    with pytest.raises(ValueError):
        load_profile(write(path, data), repo)


def test_reporter_cannot_expose_the_profile(inputs):
    path, repo, data = inputs
    with pytest.raises(ValueError):
        load_profile(write(path, {**data, "reporter": str(path.parent)}), repo)


def test_checkout_with_redirected_worktree_is_not_the_root(inputs):
    path, repo, data = inputs
    other = repo.with_name("redirected")
    other.mkdir()
    git(repo, "config", "core.worktree", str(other))
    with pytest.raises(ValueError, match="root of the selected Git checkout"):
        load_profile(write(path, data), repo)


@pytest.mark.parametrize("component", ["profile", "reporter", "parent", "checkout", "marker"])
def test_links_are_not_policy_authority(inputs, component):
    path, repo, data = inputs
    write(path, data)
    target = {"profile": path, "reporter": Path(data["reporter"]), "checkout": repo, "marker": repo / ".git",
              "parent": path.parent}[component]
    # Don't rename the TemporaryDirectory itself: leave its setup/teardown anchor in place.
    if component == "parent":
        target = path.parent / "config"
        target.mkdir(mode=0o700)
        path = write(target / "profile.json", data)
    actual = target.with_name(target.name + ".original")
    target.rename(actual)
    try:
        target.symlink_to(actual, target_is_directory=actual.is_dir())
    except OSError as exc:
        pytest.skip(f"OS did not permit a fixture symlink: {exc}")
    with pytest.raises(ValueError):
        load_profile(path, repo)


def test_hardlinked_profile_is_rejected(inputs):
    path, repo, data = inputs
    write(path, data)
    os.link(path, path.with_name("alias"))
    with pytest.raises(ValueError):
        load_profile(path, repo)


@pytest.mark.parametrize("component", ["profile", "parent", "reporter"])
def test_shared_operator_state_is_rejected(inputs, component):
    path, repo, data = inputs
    write(path, data)
    target = {"profile": path, "parent": path.parent, "reporter": Path(data["reporter"])}[component]
    if os.name == "nt":
        subprocess.run([Path(os.environ["SystemRoot"]) / "System32/icacls.exe", target, "/grant", "*S-1-1-0:R"],
                       capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        target.chmod(target.stat().st_mode | 0o044)
    with pytest.raises(ValueError):
        load_profile(path, repo)


def test_only_independently_reviewed_committed_io_is_built(case, operator, monkeypatch):
    repo, manifest, args = case
    path, reporter = operator
    data = fields(repo, reporter)
    previous = load_profile(write(path, data), repo)
    changed = IO + b"\n"  # Same delegation, different bytes. Fresh kernel evidence still isn't an IO review.
    (repo / ENTRY).write_bytes(changed)
    git(repo, "add", ENTRY)
    git(repo, "commit", "-qm", "Synthetic IO variation")
    args["revision"] = git(repo, "rev-parse", "HEAD").decode().strip()
    record = json.loads(args["evidence"])
    record["identity"]["snapshot_sha256"] = manifest.candidate_digest(repo)
    args["evidence"] = json.dumps(record).encode()
    args["host_record_sha256"] = sha(args["evidence"])
    (repo / ENTRY).write_bytes(IO)  # Build binds the staged Git blob, not these working bytes.
    monkeypatch.setattr(bend_build, "_compile", lambda *_: pytest.fail("unreviewed build"))
    with pytest.raises(ValueError):
        bend_build.build_bend(repo, manifest, **args)
    for unapproved in (previous, {"io_sha256": sha(changed)}):
        with pytest.raises(ValueError):
            bend_build.build_bend(repo, manifest, **args, reviewed_profile=unapproved)
    exact = load_profile(write(path, {**data, "io_sha256": sha(changed)}), repo)

    def compile(_repo, stage, _image, entry, _timeout):
        assert entry == exact.entry and (stage / entry).read_bytes() == changed
        return elf()

    monkeypatch.setattr(bend_build, "_compile", compile)
    built = bend_build.build_bend(repo, manifest, **args, reviewed_profile=exact)
    assert built.binding.entry == ENTRY and built.binding.binary_sha256 == sha(elf())


@pytest.mark.parametrize(("key", "value"), [("checkout", None), ("item", "ANOTHER"), ("entry", "policy/other.bend"),
                                           ("subject", "policy/other.bend"), ("entrypoint", "other")])
def test_mismatched_review_does_not_fall_back_to_reference_io(case, operator, monkeypatch, key, value):
    repo, manifest, args = case
    path, reporter = operator
    bound = repo
    if key == "checkout":
        bound = path.parent / "another"
        bound.mkdir()
        git(bound, "init", "-q")
        value = str(bound)
    profile = load_profile(write(path, {**fields(repo, reporter), key: value}), bound)
    monkeypatch.setattr(bend_build, "_compile", lambda *_: pytest.fail("scope mismatch reached compiler"))
    with pytest.raises(ValueError):
        bend_build.build_bend(repo, manifest, **args, reviewed_profile=profile)


def test_review_does_not_replace_independent_host_approval_or_evidence(case, operator, monkeypatch):
    repo, manifest, args = case
    path, reporter = operator
    profile = load_profile(write(path, fields(repo, reporter)), repo)
    monkeypatch.setattr(bend_build, "_compile", lambda *_: pytest.fail("no independent approval/evidence"))
    for field in ("expected_approval", "host_record_sha256"):
        with pytest.raises(ValueError):
            bend_build.build_bend(repo, manifest, **{**args, field: "0" * 64}, reviewed_profile=profile)


def test_build_rechecks_the_reviewed_git_root(case, operator, monkeypatch):
    repo, manifest, args = case
    path, reporter = operator
    profile = load_profile(write(path, fields(repo, reporter)), repo)
    git(repo, "config", "core.worktree", str(reporter))
    monkeypatch.setattr(bend_build, "_copy_blobs", lambda *_: pytest.fail("staging from a redirected checkout"))
    with pytest.raises(ValueError):
        bend_build.build_bend(repo, manifest, **args, reviewed_profile=profile)
