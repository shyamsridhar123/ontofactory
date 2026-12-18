"""Disposable operator homes only. Never read or provision a real release policy."""
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from ontofactory import config


@pytest.fixture
def paths(monkeypatch, tmp_path):
    # Windows Temp can grant other users write access. Exercise the real ACL checks
    # under a fresh directory in the operator profile, not a mock of those checks.
    with tempfile.TemporaryDirectory(dir=Path.home() if os.name == "nt" else tmp_path) as tmp:
        root = Path(tmp)
        repo, dest = root / "checkout", root / "release"
        repo.mkdir()
        (repo / ".git").mkdir()
        dest.mkdir(mode=0o700)
        policy = root / "home/.ontofactory/bend-release.json"
        monkeypatch.setattr(config, "BEND_RELEASE_POLICY", policy, raising=False)
        yield repo, dest, policy


def write(paths, **changes):
    repo, dest, policy = paths
    data = {"checkout": str(repo), "repository": "Acme/project", "base_branch": "release/main",
            "reviewers": [101, 202], "app_id": 88, "destination": str(dest), **changes}
    policy.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    policy.write_bytes(json.dumps(data).encode())
    policy.chmod(0o600)
    return policy


def test_missing_policy_does_not_consult_checkout_or_create_anything(paths, monkeypatch):
    repo, _, policy = paths
    local = repo / ".ontofactory"
    local.mkdir()
    forged = write((repo, repo, local / "bend-release.json"))
    (local / "config.toml").write_text('[approval]\napprover = "simulated"\n')
    monkeypatch.setenv("BEND_RELEASE_POLICY", str(forged))
    assert config.bend_release_policy(repo) is None
    assert not policy.parent.parent.exists()


def test_immutable_policy_uses_exact_checkout_and_pins_the_file_bytes(paths):
    repo, dest, _ = paths
    path = write(paths)
    p = config.bend_release_policy(repo)
    assert (p.repository, p.base_branch, tuple(sorted(p.reviewers)), p.app_id, p.destination) == (
        "Acme/project", "release/main", (101, 202), 88, dest)
    assert p.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(FrozenInstanceError):
        p.repository = "other/project"
    assert isinstance(p.reviewers, (tuple, frozenset))
    other = repo.with_name("another")
    other.mkdir()
    (other / ".git").mkdir()
    assert config.bend_release_policy(other) is None
    path.write_bytes(path.read_bytes() + b"\n")
    assert config.bend_release_policy(repo).sha256 != p.sha256


def test_only_a_bound_operator_policy_can_select_a_private_pilot(paths, monkeypatch):
    repo, _, _ = paths
    monkeypatch.setenv("ONTOFACTORY_PRIVATE_PILOT_REPOSITORY_ID", "321")
    write(paths)
    strict = config.bend_release_policy(repo)
    assert strict.private_pilot_repository_id is None
    write(paths, private_pilot_repository_id=321)
    pilot = config.bend_release_policy(repo)
    assert pilot.private_pilot_repository_id == 321 and pilot.sha256 != strict.sha256
    assert (pilot.app_id, pilot.reviewers, pilot.destination) == (strict.app_id, strict.reviewers, strict.destination)
    with pytest.raises(config.ConfigError):
        config.from_dict({"project": {"private_pilot_repository_id": 321}})


def test_cold_site_requires_explicit_private_pilot_and_exact_baseline(paths):
    repo = paths[0]
    write(paths, private_pilot_repository_id=321)
    old = config.bend_release_policy(repo)
    assert old.site_baseline_sha256 is None
    for invalid in (None, True, "", "x"*64, "1"*63):
        write(paths, private_pilot_repository_id=321, site_baseline_sha256=invalid)
        with pytest.raises(config.ConfigError):
            config.bend_release_policy(repo)
    write(paths, site_baseline_sha256="1"*64)
    with pytest.raises(config.ConfigError):
        config.bend_release_policy(repo)
    write(paths, private_pilot_repository_id=321, site_baseline_sha256="1"*64)
    policy = config.bend_release_policy(repo)
    assert policy.site_baseline_sha256 == "1"*64 and policy.sha256 != old.sha256


@pytest.mark.parametrize("changes", [
    {"repository": "../bad"}, {"repository": "org/.."}, {"repository": "org/name?other"},
    {"base_branch": "--help"}, {"base_branch": "refs/heads/main"}, {"base_branch": "a..b"},
    {"reviewers": []}, {"reviewers": [101, True]}, {"reviewers": [101, 101]}, {"reviewers": ["101"]},
    {"app_id": False}, {"app_id": -1}, {"checkout": "relative"}, {"destination": "relative"},
    {"approver": "simulated"},
    {"private_pilot_repository_id": None}, {"private_pilot_repository_id": "321"},
    {"private_pilot_repository_id": 0}, {"private_pilot_repository_id": -1},
    {"private_pilot_repository_id": True}, {"private_pilot_repository_id": 3.5},
    {"require_branch_protection": False},
])
def test_invalid_operator_policy_fails_closed(paths, changes):
    write(paths, **changes)
    with pytest.raises(ValueError):
        config.bend_release_policy(paths[0])


def test_duplicate_json_key_and_missing_destination_are_not_grants(paths):
    repo, dest, _ = paths
    path = write(paths)
    path.write_bytes(path.read_bytes().replace(b'"app_id":', b'"app_id": 999, "app_id":'))
    with pytest.raises(ValueError):
        config.bend_release_policy(repo)
    missing = dest / "not-provisioned"
    write(paths, destination=str(missing))
    with pytest.raises((ValueError, FileNotFoundError)):
        config.bend_release_policy(repo)
    assert not missing.exists()


@pytest.mark.parametrize("which", ["policy", "destination"])
@pytest.mark.parametrize("tree", ["worktree", "bare"])
def test_neither_policy_nor_destination_can_be_under_another_git_tree(paths, which, tree):
    repo, dest, policy = paths
    write(paths)
    parent = policy.parent.parent if which == "policy" else dest
    if tree == "worktree":
        (parent / ".git").write_text("gitdir: elsewhere")
    else:
        (parent / "HEAD").write_text("ref: refs/heads/main\n")
        for name in ("objects", "refs"):
            (parent / name).mkdir()
    with pytest.raises(ValueError):
        config.bend_release_policy(repo)


def test_cannot_read_a_hardlinked_policy(paths):
    repo, _, policy = paths
    write(paths)
    os.link(policy, repo / "also-policy")
    with pytest.raises(ValueError):
        config.bend_release_policy(repo)


def test_policy_cannot_bind_a_checkout_with_a_linked_git_marker(paths):
    repo, _, _ = paths
    write(paths)
    marker = repo / ".git"
    marker.rmdir()  # empty fixture marker
    actual = repo.with_name("another-git-dir")
    actual.mkdir()
    try:
        marker.symlink_to(actual, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"OS did not permit a fixture symlink: {exc}")
    with pytest.raises(ValueError):
        config.bend_release_policy(repo)


@pytest.mark.parametrize("which", ["file", "ancestor", "destination", "checkout"])
def test_cannot_follow_links_even_to_otherwise_valid_paths(paths, which):
    repo, dest, policy = paths
    write(paths)
    target = {"file": policy, "ancestor": policy.parent, "destination": dest, "checkout": repo}[which]
    original = target.with_name(target.name + "-original")
    target.rename(original)
    try:
        target.symlink_to(original, target_is_directory=original.is_dir())
    except OSError as exc:
        pytest.skip(f"OS did not permit a fixture symlink: {exc}")
    with pytest.raises(ValueError):
        config.bend_release_policy(repo)


@pytest.mark.parametrize("which", ["file", "directory", "destination"])
def test_shared_permissions_refused(paths, which):
    repo, dest, policy = paths
    write(paths)
    target = {"file": policy, "directory": policy.parent, "destination": dest}[which]
    if os.name == "nt":
        acl = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
        subprocess.run([acl, str(target), "/grant", "*S-1-1-0:R"], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        target.chmod(target.stat().st_mode | 0o044)
    with pytest.raises(ValueError):
        config.bend_release_policy(repo)
